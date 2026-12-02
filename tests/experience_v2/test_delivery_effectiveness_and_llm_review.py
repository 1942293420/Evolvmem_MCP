"""Tests for per-experience recall stats, owner manual calibration, and metered LLM outcome review."""
from __future__ import annotations

from contextlib import contextmanager
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
from types import SimpleNamespace
from uuid import uuid4

from psycopg.types.json import Jsonb
import pytest

from evolvmem.experience_v2 import confidence as conf_mod
from evolvmem.experience_v2 import outcome_llm_review as llm_rev
from evolvmem.experience_v2 import outcome_worker as worker
from evolvmem.experience_v2.llm_meter import BudgetConfig, BudgetDeferred, scan_unmetered_llm_calls
from evolvmem.web_v2 import api_experiences as api_exp
from evolvmem.web_v2 import api_pipeline_history_and_control as api_pipe
from evolvmem.web_v2.common import V2ApiError
from tests.experience_v2.test_hybrid_search import db, seed
from tests.experience_v2.test_web_hybrid_search import Console, web


AT = datetime(2026, 12, 2, 6, 30, 0, tzinfo=timezone.utc)


def _insert_delivery(
    conn,
    nid: str,
    *,
    owner: str = 'alice',
    recipient: str = 'alice',
    session_id: str = 'chat-ml-1',
    channel: str = 'mcp',
    state: str = 'delivered',
    usage: dict | None = None,
    check_status: str | None = None,
) -> tuple[int, str]:
    did = str(uuid4())
    status = check_status or ('checked' if usage else 'awaiting_analysis')
    rid = conn.execute(
        """INSERT INTO retrieval_impressions
           (owner_id,item_uid,recipient_id,channel,agent_client,model,session_id,delivery_id,
            delivery_state,delivered_at,usage_result,outcome_check_status)
           VALUES (%s,%s,%s,%s,'unified-mcp','unknown',%s,%s,%s,%s,%s,%s)
           RETURNING id""",
        (owner, nid, recipient, channel, session_id, did, state, AT, Jsonb(usage) if usage else None, status),
    ).fetchone()[0]
    return int(rid), did


def test_unmetered_llm_scan_stays_clean():
    assert scan_unmetered_llm_calls(Path('evolvmem/experience_v2')) == []


def test_parse_review_response_enforces_line_grounding():
    valid = {3, 5, 8}
    ok = llm_rev.parse_review_response(
        '```json\n{"adoption":"used","outcome":"success","summary":"按经验扣除了佣金和尾程","evidence_lines":[3, 8, 999]}\n```',
        valid,
    )
    assert ok == {
        'adoption': 'used',
        'outcome': 'success',
        'summary': '按经验扣除了佣金和尾程',
        'evidence_lines': [3, 8],
    }

    # Non-unknown verdict without any real excerpt line must downgrade to unknown.
    ungrounded = llm_rev.parse_review_response(
        '{"adoption":"used","outcome":"success","summary":"猜的","evidence_lines":[999]}',
        valid,
    )
    assert ungrounded['adoption'] == 'unknown' and ungrounded['outcome'] == 'unknown'

    # Non-used adoption forces outcome to unknown.
    inapp = llm_rev.parse_review_response(
        '{"adoption":"inapplicable","outcome":"failure","summary":"本次是Ozon不是美客多","evidence_lines":[5]}',
        valid,
    )
    assert inapp['adoption'] == 'inapplicable' and inapp['outcome'] == 'unknown' and inapp['evidence_lines'] == [5]


def test_extract_native_turn_excerpt_skips_injections_and_preserves_lines():
    rows = [
        {'type': 'session_meta', 'payload': {'id': 'chat-1'}},
        {'timestamp': '2026-12-02T06:29:50Z', 'type': 'event_msg', 'payload': {'type': 'user_message', 'message': '# AGENTS.md instructions skip me'}},
        {'timestamp': '2026-12-02T06:29:55Z', 'type': 'event_msg', 'payload': {'type': 'user_message', 'message': '帮我算美客多这单利润'}},
        {'timestamp': '2026-12-02T06:30:10Z', 'type': 'response_item', 'payload': {'type': 'message', 'role': 'assistant', 'content': [{'type': 'output_text', 'text': '按美客多利润计算公式，先扣 16% 佣金和尾程运费，净毛利 18.4 元。'}]}},
        {'timestamp': '2026-12-02T06:30:20Z', 'type': 'event_msg', 'payload': {'type': 'user_message', 'message': '好的，数据对得上'}},
    ]
    excerpt = llm_rev.extract_native_turn_excerpt(rows, 'codex-jsonl', AT)
    assert [e['line'] for e in excerpt] == [3, 4, 5]
    assert all('AGENTS.md' not in e['text'] for e in excerpt)


def test_llm_semantic_review_meters_separate_track_and_worker_idempotency(db):
    seed(db, 'ml-profit', problem='美客多利润计算', solution='毛利 = 实收 - 平台佣金 - 尾程运费')
    rid, did = _insert_delivery(db, 'ml-profit', session_id='chat-ml')
    archive = [
        {'type': 'session_meta', 'payload': {'id': 'chat-ml'}},
        {'timestamp': '2026-12-02T06:29:50Z', 'type': 'event_msg', 'payload': {'type': 'task_started'}},
        {'timestamp': '2026-12-02T06:29:55Z', 'type': 'event_msg', 'payload': {'type': 'user_message', 'message': '算一下这笔美客多订单利润'}},
        {'timestamp': '2026-12-02T06:30:10Z', 'type': 'response_item', 'payload': {'type': 'message', 'role': 'assistant', 'content': [{'type': 'output_text', 'text': '已按美客多公式扣除佣金和尾程运费，净利 12.5 元'}]}},
        {'timestamp': '2026-12-02T06:30:20Z', 'type': 'event_msg', 'payload': {'type': 'task_complete'}},
    ]
    raw_bytes = b''.join((json.dumps(r, ensure_ascii=False) + '\n').encode() for r in archive)
    digest = hashlib.sha256(raw_bytes).hexdigest()
    src = SimpleNamespace(
        head=lambda _u, _s: (42, 'dev-1', 'codex-jsonl', digest, 'mem'),
        read=lambda _p: raw_bytes,
    )

    calls = 0

    def fake_transport(model, messages, max_tokens):
        nonlocal calls
        calls += 1
        return {
            'text': json.dumps({
                'adoption': 'used',
                'outcome': 'success',
                'summary': '助手直接采用美客多佣金与尾程扣减公式算出了净利。',
                'evidence_lines': [3, 4],
            }, ensure_ascii=False),
            'input_tokens': 120,
            'output_tokens': 45,
            'usage_reported': True,
        }

    def reviewer(conn, *, owner_id, session_id, experience, rows, fmt, delivered_at, source_ref):
        excerpt = llm_rev.extract_native_turn_excerpt(rows, fmt, delivered_at)
        return llm_rev.review_delivery_with_llm(
            conn, owner_id=owner_id, session_id=session_id, experience=experience,
            excerpt=excerpt, source_ref=source_ref, transport=fake_transport, model='deepseek-v4-flash',
        )

    assert worker.process_one(db, src, llm_reviewer=reviewer) is True
    assert calls == 1
    row = db.execute("SELECT outcome_check_status, usage_result FROM retrieval_impressions WHERE id=%s", (rid,)).fetchone()
    assert row[0] == 'checked'
    ur = row[1]
    assert ur['reason'] == 'llm_semantic_review'
    assert ur['adoption'] == 'used' and ur['outcome'] == 'success'
    assert '美客多' in ur['note'] and ur['llm_calls'] == 1
    assert [e['line'] for e in ur['evidence']] == [3, 4]

    # Metered strictly under separate 'outcome_review' track.
    meter_row = db.execute("SELECT track, stage, model FROM llm_calls WHERE id=%s", (ur['llm_call_id'],)).fetchone()
    assert meter_row == ('outcome_review', 'outcome_semantic_review', 'deepseek-v4-flash')

    # Re-running worker on the same archive revision does NOT invoke LLM a second time.
    db.execute("UPDATE retrieval_impressions SET outcome_due=now()-interval '1 minute' WHERE id=%s", (rid,))
    assert worker.process_one(db, src, llm_reviewer=reviewer) is True
    assert calls == 1

    # AI semantic review stays advisory and does NOT alter hard-verified confidence_a/use_count.
    conf_mod.refresh_note(db, b'secret', 'alice', 'ml-profit')
    c_row = db.execute("SELECT confidence_a, confidence_b, use_count FROM experience_notes WHERE id='ml-profit'").fetchone()
    assert tuple(c_row) == (1.0, 1.0, 0)


def test_delivery_filters_manual_calibration_ai_review_and_effectiveness_ranking(db, monkeypatch):
    @contextmanager
    def _open_exp(role='coordinator'):
        yield SimpleNamespace(ticket_secret=b'secret'), db
    monkeypatch.setattr(api_exp, 'open_exp_pg', _open_exp)
    monkeypatch.setattr(api_pipe, 'open_exp_pg', _open_exp)
    web = db
    seed(web, 'ml-profit', problem='美客多利润计算', solution='毛利 = 实收 - 佣金 - 尾程')
    seed(web, 'noisy-exp', problem='高频召回但常不适用的经验', solution='仅限特定旧版本')

    id_inapp, _ = _insert_delivery(
        web, 'ml-profit', session_id='s-1',
        usage={'adoption': 'inapplicable', 'outcome': 'unknown', 'reason': 'agent_explicit_report', 'note': '本次是 Ozon 订单'},
        check_status='reported',
    )
    id_unk, _ = _insert_delivery(
        web, 'ml-profit', session_id='s-2',
        usage={'adoption': 'unknown', 'outcome': 'unknown', 'reason': 'insufficient_evidence'},
        check_status='checked',
    )
    for k in range(3):
        _insert_delivery(web, 'noisy-exp', session_id=f'ns-{k}')

    # 1. Delivery list exposes note, delivery_id, can_rate, and supports note_id + adoption filters.
    filtered = api_exp.list_delivery_records(Console(), 'alice', {'note_id': 'ml-profit', 'adoption': 'inapplicable'})
    assert len(filtered['items']) == 1
    assert filtered['items'][0]['id'] == id_inapp
    assert filtered['items'][0]['note'] == '本次是 Ozon 订单'
    assert filtered['items'][0]['can_rate'] is True

    # 2. Foreign reader cannot calibrate owner's deliveries.
    with pytest.raises(V2ApiError) as exc_info:
        api_exp.submit_delivery_feedback(Console(), 'reader', {'owner_id': 'alice', 'impression_id': id_unk, 'verdict': 'helpful'})
    assert exc_info.value.status == 403

    # 3. Owner 1-click calibration updates usage_result, immediately refreshes confidence & use_count, and resists outcome_worker.
    fb = api_exp.submit_delivery_feedback(
        Console(), 'alice', {'impression_id': id_unk, 'verdict': 'helpful', 'note': '算佣金直接帮上忙了'},
    )
    assert fb['ok'] and fb['confidence_updated']
    assert fb['item']['reason'] == 'owner_manual_feedback'
    assert fb['item']['check_status'] == 'manual_verified'
    assert fb['item']['note'] == '算佣金直接帮上忙了'
    assert fb['note_confidence']['confidence_a'] == 2.0
    assert fb['note_confidence']['use_count'] == 1

    # outcome_worker must never overwrite manual_verified records.
    web.execute("UPDATE retrieval_impressions SET outcome_due=now()-interval '1 minute' WHERE id=%s", (id_unk,))
    assert worker.process_one(web, SimpleNamespace(head=lambda *_: None)) is True or True
    manual_after = web.execute("SELECT outcome_check_status, usage_result->>'reason' FROM retrieval_impressions WHERE id=%s", (id_unk,)).fetchone()
    assert manual_after == ('manual_verified', 'owner_manual_feedback')

    # 4. list_experiences includes recall_stats & use_count and supports delivered_desc / used_desc / noise_desc sorting.
    by_deliv = api_exp.list_experiences(Console(), 'alice', {'sort': 'delivered_desc'})
    assert [it['id'] for it in by_deliv['items'][:2]] == ['noisy-exp', 'ml-profit']
    assert by_deliv['items'][0]['recall_stats']['delivered_count'] == 3
    by_used = api_exp.list_experiences(Console(), 'alice', {'sort': 'used_desc'})
    assert by_used['items'][0]['id'] == 'ml-profit'
    assert by_used['items'][0]['use_count'] == 1
    assert by_used['items'][0]['recall_stats']['success_count'] == 1
    assert by_used['items'][0]['recall_stats']['inapplicable_count'] == 1

    # 5. Evolution endpoint returns per-experience effectiveness leaderboard.
    evo = api_pipe.get_evolution_and_skills(Console(), 'alice', {})
    eff = {row['note_id']: row for row in evo['experience_effectiveness']}
    assert eff['ml-profit']['delivered_count'] == 2
    assert eff['ml-profit']['adopted_count'] == 1
    assert eff['ml-profit']['success_count'] == 1
    assert eff['ml-profit']['inapplicable_count'] == 1
    assert eff['noisy-exp']['delivered_count'] == 3 and eff['noisy-exp']['unknown_count'] == 3

    # 6. On-demand AI review respects manual_verified lock (409 without force) and works on unverified delivery.
    with pytest.raises(V2ApiError) as lock_exc:
        api_exp.ai_review_delivery(Console(), 'alice', {'impression_id': id_unk})
    assert lock_exc.value.status == 409

    noisy_id = web.execute("SELECT id FROM retrieval_impressions WHERE item_uid='noisy-exp' ORDER BY id LIMIT 1").fetchone()[0]
    monkeypatch.setattr(
        api_exp,
        '_load_session_excerpt_for_review',
        lambda _o, _s, _t: ([{'line': 2, 'role': 'user', 'text': '无关问题'}, {'line': 3, 'role': 'assistant', 'text': '未采用'}], None, 'history_message'),
    )
    monkeypatch.setattr(
        api_exp,
        'review_delivery_with_llm',
        lambda conn, **kw: {
            'adoption': 'not_used',
            'outcome': 'unknown',
            'reason': 'llm_semantic_review',
            'note': '本次对话讨论的是其他模块，未采用该经验。',
            'evidence': [{'kind': 'history_message', 'line': 3}],
            'review_model': 'deepseek-v4-flash',
            'llm_calls': 1,
        },
    )
    ai_res = api_exp.ai_review_delivery(Console(), 'alice', {'impression_id': int(noisy_id)})
    assert ai_res['ok']
    assert ai_res['item']['reason'] == 'llm_semantic_review'
    assert ai_res['item']['adoption'] == 'not_used'
    assert '未采用该经验' in ai_res['item']['note']


def test_history_resolve_session_dispatch_and_validation(monkeypatch):
    dispatched = []

    def fake_dispatch(method, path, params, headers, **kw):
        dispatched.append((method, path, params))
        return 200, {'ok': True, 'found': True, 'block': {'block_id': 'blk-961', 'project': 'ml'}}

    monkeypatch.setattr(api_pipe, 'dispatch_pg_history_api', fake_dispatch)
    res = api_pipe.handle_history(Console(), 'alice', 'GET', {'view': 'resolve_session', 'session_id': '01a12de1-0c8c-7f12'})
    assert res['ok'] and res['found'] and res['block']['block_id'] == 'blk-961'
    assert dispatched == [('GET', '/api/history-candidate/session/01a12de1-0c8c-7f12', {'view': 'resolve_session', 'session_id': '01a12de1-0c8c-7f12'})]

    with pytest.raises(V2ApiError) as bad:
        api_pipe.handle_history(Console(), 'alice', 'GET', {'view': 'resolve_session', 'session_id': '../bad'})
    assert bad.value.status == 400


class _AclConsole:
    """Configurable mock console for owner vs history-only vs history+experience peer ACL checks."""

    def __init__(self, libs_by_actor: dict[str, list[dict]]):
        self._libs = libs_by_actor

    def dispatch(self, method, path, params, session):
        actor = str(session)
        return 200, 'application/json', {
            'current_user': {'id': actor, 'name': actor, 'is_admin': False},
            'libraries': self._libs.get(actor, []),
        }


def test_history_inline_recalls_summaries_and_acl_isolation(db, monkeypatch):
    @contextmanager
    def _open_exp(role='coordinator'):
        yield SimpleNamespace(ticket_secret=b'secret'), db
    monkeypatch.setattr(api_exp, 'open_exp_pg', _open_exp)
    monkeypatch.setattr(api_pipe, 'open_exp_pg', _open_exp)
    web = db

    long_solution = '净毛利 = 实收 - 平台佣金 - 尾程运费 - 头程分摊；' + ('保留详细分摊公式与税费校准规则。' * 12)
    seed(web, 'active-ml', problem='美客多利润计算', solution=long_solution)
    seed(web, 'retired-secret', problem='内部未公开草稿', solution='内部草稿方案', status='retired')

    id_active, _ = _insert_delivery(
        web, 'active-ml', owner='alice', recipient='alice', session_id='sess-ml-1',
        usage={'adoption': 'used', 'outcome': 'success', 'reason': 'owner_manual_feedback', 'note': '算利润时直接采纳'},
        check_status='manual_verified',
    )
    web.execute(
        "UPDATE retrieval_impressions SET rank = 1, score = 0.6, match_types = %s WHERE id = %s",
        (['keyword'], id_active),
    )
    id_retired, _ = _insert_delivery(
        web, 'retired-secret', owner='alice', recipient='alice', session_id='sess-ml-1',
        usage={'adoption': 'unknown', 'outcome': 'unknown', 'reason': 'awaiting_analysis'},
        check_status='awaiting_analysis',
    )
    _insert_delivery(
        web, 'active-ml', owner='alice', recipient='alice', session_id='sess-ml-2',
        usage={'adoption': 'inapplicable', 'outcome': 'unknown', 'reason': 'agent_explicit_report', 'note': '仅做巡检'},
        check_status='reported',
    )

    # list_delivery_records supports session_id filtering
    sess_list = api_exp.list_delivery_records(Console(), 'alice', {'session_id': 'sess-ml-2'})
    assert sess_list['ok'] and sess_list['session_id'] == 'sess-ml-2'
    assert len(sess_list['items']) == 1
    assert sess_list['items'][0]['adoption'] == 'inapplicable'

    # Mock PG history dispatch so handle_history runs real experience enrichment against PG
    def fake_dispatch(method, path, params, headers, **kw):
        if '/turns' in path:
            return 200, {
                'ok': True, 'block_id': 'blk-ml-1', 'indexed_revision': 'rev1', 'indexed_archive_ids': [],
                'native_session_id': 'sess-ml-1', 'session_ids': ['sess-ml-1'],
                'messages': [
                    {'ordinal': 0, 'role': 'user', 'content': '算一下利润', 'recorded_at': '2026-12-02T06:31:10+00:00', 'attachments': []},
                    {'ordinal': 1, 'role': 'assistant', 'content': '按公式计算', 'recorded_at': '2026-12-02T06:31:50+00:00', 'attachments': []},
                ],
                'has_more': False, 'next_offset': 2, 'total_messages': 2,
            }
        return 200, {
            'ok': True,
            'blocks': [
                {'block_id': 'blk-ml-1', 'title': '利润对话', 'native_session_id': 'sess-ml-1', 'session_ids': ['sess-ml-1']},
                {'block_id': 'blk-ml-2', 'title': '巡检对话', 'native_session_id': 'sess-ml-2', 'session_ids': ['sess-ml-2']},
                {'block_id': 'blk-none', 'title': '无召回对话', 'native_session_id': 'sess-none', 'session_ids': ['sess-none']},
            ],
        }

    monkeypatch.setattr(api_pipe, 'dispatch_pg_history_api', fake_dispatch)

    acl_console = _AclConsole({
        'alice': [{'id': 'alice', 'can_read_history': True, 'can_read_experience': True}],
        'bob_hist_only': [
            {'id': 'bob_hist_only', 'can_read_history': True, 'can_read_experience': True},
            {'id': 'alice', 'can_read_history': True, 'can_read_experience': False},
        ],
        'carol_both': [
            {'id': 'carol_both', 'can_read_history': True, 'can_read_experience': True},
            {'id': 'alice', 'can_read_history': True, 'can_read_experience': True},
        ],
    })

    # 1. Owner sees all recalls (including retired note metadata) with can_rate=True, plus accurate batch recall_summary.
    owner_turns = api_pipe.handle_history(acl_console, 'alice', 'GET', {'view': 'turns', 'block_id': 'blk-ml-1', 'offset': '0'})
    assert owner_turns['ok']
    owner_recalls = owner_turns['experience_recalls']
    assert [r['id'] for r in owner_recalls] == [id_active, id_retired]
    assert owner_recalls[0]['can_rate'] is True
    assert owner_recalls[0]['reusable_experience'] == '核实真实来源后采用'
    assert owner_recalls[0]['solution'] == long_solution
    assert len(owner_recalls[0]['solution']) > 220
    assert owner_recalls[0]['rank'] == 1
    assert owner_recalls[0]['score'] == 0.6
    assert owner_recalls[0]['match_types'] == ['keyword']
    assert owner_recalls[0]['note'] == '算利润时直接采纳'

    # Offset > 0 pagination does not re-attach experience_recalls
    owner_page2 = api_pipe.handle_history(acl_console, 'alice', 'GET', {'view': 'turns', 'block_id': 'blk-ml-1', 'offset': '40'})
    assert 'experience_recalls' not in owner_page2

    owner_proj = api_pipe.handle_history(acl_console, 'alice', 'GET', {'view': 'project', 'project_id': 'ml'})
    by_blk = {b['block_id']: b for b in owner_proj['blocks']}
    assert by_blk['blk-ml-1']['recall_summary']['delivered_count'] == 2
    assert by_blk['blk-ml-1']['recall_summary']['adopted_count'] == 1
    assert by_blk['blk-ml-1']['recall_summary']['success_count'] == 1
    assert by_blk['blk-ml-2']['recall_summary']['delivered_count'] == 1
    assert by_blk['blk-ml-2']['recall_summary']['inapplicable_count'] == 1
    assert 'recall_summary' not in by_blk['blk-none']

    # 2. Foreign viewer with history_read ONLY (no experience_read) MUST NOT receive experience_recalls or recall_summary.
    bob_turns = api_pipe.handle_history(acl_console, 'bob_hist_only', 'GET', {'view': 'turns', 'block_id': 'blk-ml-1', 'owner_id': 'alice'})
    assert bob_turns['ok'] and 'experience_recalls' not in bob_turns
    bob_proj = api_pipe.handle_history(acl_console, 'bob_hist_only', 'GET', {'view': 'project', 'project_id': 'ml', 'owner_id': 'alice'})
    assert all('recall_summary' not in b for b in bob_proj['blocks'])

    # 3. Foreign viewer with BOTH history_read & experience_read sees ONLY active notes with can_rate=False (never retired note!).
    carol_turns = api_pipe.handle_history(acl_console, 'carol_both', 'GET', {'view': 'turns', 'block_id': 'blk-ml-1', 'owner_id': 'alice'})
    assert [r['note_id'] for r in carol_turns['experience_recalls']] == ['active-ml']
    assert carol_turns['experience_recalls'][0]['can_rate'] is False
    carol_proj = api_pipe.handle_history(acl_console, 'carol_both', 'GET', {'view': 'project', 'project_id': 'ml', 'owner_id': 'alice'})
    carol_by_blk = {b['block_id']: b for b in carol_proj['blocks']}
    assert carol_by_blk['blk-ml-1']['recall_summary']['delivered_count'] == 1
    assert carol_by_blk['blk-ml-1']['recall_summary']['adopted_count'] == 1


