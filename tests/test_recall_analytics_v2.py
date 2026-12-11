"""Synthetic read-only PG port for recall analytics. No production connections."""
from contextlib import nullcontext
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from tests.library_host.support import platform_shim

platform_shim()
from evolvmem.web_v2 import api_recall_analytics as analytics
from evolvmem.web_v2.http_router import _dispatch_api


def library(owner, history=False, experience=True):
    return dict(id=owner, can_read_history=history, can_read_experience=experience)


def console(*libs):
    me = dict(current_user={'id': 'me'}, libraries=[library('me', True), *libs])
    return SimpleNamespace(dispatch=lambda *args: (200, None, me))


def raw(i, *, state='delivered', adoption='used', outcome='success', **updates):
    now = datetime.now(timezone.utc)
    return dict(dict(
        id=i, owner_id='me', recipient_id='me', session_id='s1', project='demo',
        delivery_state=state, created_at=now, delivered_at=now + timedelta(milliseconds=75) if state == 'delivered' else None,
        delivery_id=str(i), delivery_evidence='hook_flush', agent_client='unified-mcp', model='model-1',
        channel='session-start', rank=1, score=.55, match_types=['keyword'], note_id='noteA',
        has_note=True, category='ops', kind='procedure', problem='Cache miss', solution='Reload',
        reusable_experience='Verify cache', check_status='reported',
        usage_result=dict(adoption=adoption, outcome=outcome, reason='agent_explicit_report',
                          evidence=[dict(line=9)])), **updates)


def pg_port(monkeypatch, rows, assert_where=None):
    # Record/verify the predicates and bindings produced for the query. The cursor supplies only
    # its declared result set; authorization tests explicitly check each required SQL predicate.
    cur = MagicMock()
    def execute(sql, args):
        cur.fetchmany.side_effect = [[dict(row) for row in rows], []]
        if assert_where:
            assert_where(' '.join(sql.split()), args)
    cur.execute.side_effect = execute
    conn = SimpleNamespace(cursor=lambda **kwargs: nullcontext(cur))
    monkeypatch.setattr(analytics, 'open_exp_pg', lambda **kw: nullcontext((None, conn)))
    return cur


@pytest.fixture
def history(monkeypatch):
    rows = [('s1', 'antigravity-session-jsonl-v1'), ('s2', 'codex-jsonl'), ('s3', 'dsh-jsonl')]
    execute = MagicMock(return_value=SimpleNamespace(fetchall=lambda: rows))
    cfg = SimpleNamespace(resolve_user_history_db=lambda recipient: recipient,
                          connect=lambda *a, **k: nullcontext(SimpleNamespace(execute=execute)))
    monkeypatch.setattr(analytics, 'load_pg_history_config', lambda: cfg)
    return execute


@pytest.fixture
def sample(monkeypatch, history):
    rows = [
        raw(9, state='legacy_unverified'), raw(8, state='offered'),
        raw(7, adoption='unknown', outcome='unknown', usage_result=None),
        raw(6, adoption='inapplicable', usage_result=dict(adoption='inapplicable', reason='owner_manual_feedback')),
        raw(5, adoption='not_used', session_id='s3', usage_result=dict(adoption='not_used', reason='llm_semantic_review')),
        raw(4, outcome='unknown', session_id='s2'),
        raw(3, outcome='failure', session_id='s2', project='', channel='instant-trigger', category='env', note_id='noteB'),
        raw(2, usage_result=dict(adoption='used', outcome='success', reason='rule_signature_matched_succeeded')),
        raw(1, agent_client='dsh'),
    ]
    pg_port(monkeypatch, rows)
    return console()


def test_funnel_sources_enrichment_and_pagination(sample, history):
    result = analytics.get_recall_analytics(sample, None, dict(limit=2, days=7))
    assert result['scope'] == 'my_agent'
    assert result['funnel'] == dict(
        recalled_total=8, delivered_total=7, evaluated_total=6, adopted_total=4, helpful_total=2,
        failed_total=1, used_unverified_total=1, not_used_total=1, inapplicable_total=1,
        unknown_total=1, offered_only_total=1, legacy_unverified_total=1, distinct_notes=2,
        distinct_sessions=3, delivery_rate=7/8, evaluation_coverage_rate=6/7,
        adoption_rate_delivered=4/7, adoption_rate_evaluated=4/6, helpful_rate_delivered=2/7,
        helpful_rate_adopted=2/4, noise_rate_delivered=2/7,
    )
    assert result['verification_sources'] == dict(owner_manual_feedback=1, agent_explicit_report=3,
        archive_rule=1, llm_semantic_review=1, pending_unknown=1)
    assert len(result['daily_trend']) == 7
    assert sum(row['adopted'] for row in result['daily_trend']) == 4
    assert result['traces']['total_matching'] == 9
    assert result['traces']['next_before_id'] == 8
    assert result['traces']['items'][0]['agent_client'] == 'unified-mcp'
    assert result['traces']['items'][0]['client_inferred']
    assert result['traces']['items'][0]['resolved_client'] == 'antigravity'
    assert all(row['verification_source'] is None for row in result['traces']['items'])
    assert history.call_count == 1
    assert result['filter_options']['clients'] == ['antigravity', 'codex', 'dsh']
    assert result['leaderboards']['top_helpful'][0]['helpful_total'] == 2
    assert result['leaderboards']['high_noise'][0]['not_used_total'] == 1
    page = analytics.get_recall_analytics(sample, None, dict(limit=2, before_id=8))
    assert [r['id'] for r in page['traces']['items']] == [7, 6]
    assert [r['verification_source'] for r in page['traces']['items']] == [
        'pending_unknown', 'owner_manual_feedback',
    ]
    assert page['funnel'] == result['funnel']


@pytest.mark.parametrize(('filters', 'ids'), [
    ({'client': 'codex', 'project': '__empty__', 'category': 'env', 'channel': 'instant-trigger',
      'note_id': 'noteB', 'q': 'CACHE', 'verdict': 'failed'}, [3]),
    ({'project': 'demo', 'verdict': 'helpful'}, [2, 1]), ({'verdict': 'offered_only'}, [8]),
    ({'verdict': 'unknown'}, [7]), ({'verdict': 'inapplicable'}, [6]),
    ({'verdict': 'not_used'}, [5]), ({'verdict': 'adopted'}, [4, 3, 2, 1]),
    ({'verdict': 'recalled'}, [8, 7, 6, 5, 4, 3, 2, 1]),
    ({'verdict': 'delivered'}, [7, 6, 5, 4, 3, 2, 1]),
    ({'verdict': 'evaluated'}, [6, 5, 4, 3, 2, 1]),
    ({'verdict': 'unused'}, [6, 5]),
    ({'verdict': 'legacy_unverified'}, [9]),
    ({'source': 'owner_manual_feedback'}, [6]),
    ({'source': 'agent_explicit_report'}, [4, 3, 1]),
    ({'source': 'archive_rule'}, [2]),
    ({'source': 'llm_semantic_review'}, [5]),
    ({'source': 'pending_unknown'}, [7]),
    ({'source': 'all'}, [9, 8, 7, 6, 5, 4, 3, 2, 1]),
    ({'source': ''}, [9, 8, 7, 6, 5, 4, 3, 2, 1]),
    ({'source': 'agent_explicit_report', 'verdict': 'delivered', 'client': 'codex'}, [4, 3]),
    ({'source': 'agent_explicit_report', 'verdict': 'legacy_unverified'}, []),
    ({'q': 'missing-note'}, []),
])
def test_filters(sample, filters, ids):
    result = analytics.get_recall_analytics(sample, None, {**filters, 'days': '0'})
    assert [r['id'] for r in result['traces']['items']] == ids
    assert result['traces']['total_matching'] == len(ids)
    assert [r['verification_source'] for r in result['traces']['items']] == [
        {9: None, 8: None, 7: 'pending_unknown', 6: 'owner_manual_feedback',
         5: 'llm_semantic_review', 4: 'agent_explicit_report', 3: 'agent_explicit_report',
         2: 'archive_rule', 1: 'agent_explicit_report'}[i] for i in ids
    ]
    if not ids:
        assert result['funnel']['delivery_rate'] is None
        assert result['daily_trend'] == []


def test_source_validation_and_cursor(sample):
    with pytest.raises(analytics.V2ApiError, match='invalid_recall_source'):
        analytics.get_recall_analytics(sample, None, dict(source='invalid'))
    with pytest.raises(analytics.V2ApiError, match='invalid_recall_verdict'):
        analytics.get_recall_analytics(sample, None, dict(verdict='invalid'))
    first = analytics.get_recall_analytics(sample, None, dict(source='agent_explicit_report', limit=2))
    assert [r['id'] for r in first['traces']['items']] == [4, 3]
    page = analytics.get_recall_analytics(sample, None,
        dict(source='agent_explicit_report', limit=2, before_id=first['traces']['next_before_id']))
    assert [r['id'] for r in page['traces']['items']] == [1]
    assert page['traces']['total_matching'] == 3
    assert page['traces']['next_before_id'] is None


def test_legacy_only_breakdown_does_not_change_normal_funnel(sample):
    legacy = analytics.get_recall_analytics(sample, None, dict(verdict='legacy_unverified'))
    assert legacy['traces']['total_matching'] == 1
    assert legacy['funnel']['legacy_unverified_total'] == 1
    assert legacy['funnel']['recalled_total'] == 0
    assert legacy['funnel']['distinct_sessions'] == 0
    assert legacy['by_client'][0]['key'] == 'antigravity'
    assert legacy['by_channel'][0]['key'] == 'session-start'
    assert legacy['by_client'][0]['legacy_unverified_total'] == 1
    assert legacy['by_channel'][0]['legacy_unverified_total'] == 1
    assert legacy['by_category'] == legacy['by_project'] == []
    normal = analytics.get_recall_analytics(sample, None, dict())
    assert normal['funnel']['legacy_unverified_total'] == 1
    assert sum(row['legacy_unverified_total'] for row in normal['by_client']) == 0
    assert sum(row['legacy_unverified_total'] for row in normal['by_channel']) == 0


def test_trace_enrichment_preserves_input_row(monkeypatch):
    row = dict(
        id=1, owner_id='me', recipient_id='me', session_id='s1', project='demo',
        delivery_state='delivered', created_at=datetime.now(timezone.utc).isoformat(),
        resolved_client='codex', channel='session-start', note_id='noteA',
        category='ops', kind='procedure', problem='Cache miss', solution='Reload',
        reusable_experience='Verify cache', has_note=True, adoption='used',
        outcome='success', reason='archive_rule',
    )
    monkeypatch.setattr(analytics, '_impressions', lambda *a, **kw: iter([row]))
    result = analytics.get_recall_analytics(console(), None, dict(days='0'))
    assert result['traces']['items'][0]['verification_source'] == 'archive_rule'
    assert 'verification_source' not in row


def test_my_agent_only_reads_granted_owners(monkeypatch, history):
    def check(sql, args):
        assert "i.recipient_id = %s AND i.owner_id = ANY(%s)" in sql
        assert "(i.owner_id = %s OR (n.status = 'active' AND n.deleted_at IS NULL))" in sql
        assert args[:3] == ['me', ['me', 'shared'], 'me']
        assert args[-1] - args[-2] == timedelta(days=90)
    pg_port(monkeypatch, [], check)
    status, data = _dispatch_api(console(library('shared'), library('revoked', experience=False)), None,
                                 'GET', '/recall-analytics', dict(days='90'), None)
    assert status == 200 and len(data['daily_trend']) == 90


def test_foreign_library_restricts_row_and_dialogue(monkeypatch, history):
    def check(sql, args):
        assert "(i.owner_id = %s AND i.recipient_id = %s AND n.status = 'active' AND n.deleted_at IS NULL)" in sql
        assert ' OR ' not in sql
        assert args[:2] == ['shared', 'me']
    pg_port(monkeypatch, [raw(3, owner_id='shared')], check)
    viewer = console(library('shared'))
    result = analytics.get_recall_analytics(viewer, None, dict(owner_id='shared', scope='my_agent'))
    assert result['scope'] == 'library' and not result['can_inspect_owner_ops']
    assert not result['traces']['items'][0]['client_inferred']
    assert not result['traces']['items'][0]['can_rate']
    loader = MagicMock(side_effect=AssertionError('unauthorized history'))
    monkeypatch.setattr(analytics, '_load_session_excerpt_for_review', loader)
    chain = analytics.get_recall_chain(viewer, None, dict(owner_id='shared', impression_id=3))['chain']
    assert chain['dialogue'] == dict(permitted=False, available=False, messages=[])
    loader.assert_not_called()
    history.assert_not_called()


def test_chain_blocks_unshared_recipient_history_even_for_note_owner(monkeypatch, history):
    pg_port(monkeypatch, [raw(1, recipient_id='other')])
    chain = analytics.get_recall_chain(console(), None, dict(impression_id=1))['chain']
    assert not chain['dialogue']['permitted']
    assert not chain['outcome']['can_rate']
    history.assert_not_called()


def test_chain_turn_and_history_outage(monkeypatch):
    pg_port(monkeypatch, [raw(1)])
    monkeypatch.setattr(analytics, 'load_pg_history_config', MagicMock(side_effect=OSError))
    loader = MagicMock(return_value=([dict(line=9, role='user', text='Question')], {'archive_id': 2}, 'history_message'))
    monkeypatch.setattr(analytics, '_load_session_excerpt_for_review', loader)
    status, data = _dispatch_api(console(), None, 'GET', '/recall-analytics/chain', dict(impression_id='1'), None)
    chain = data['chain']
    assert status == 200
    assert loader.call_args.args[:2] == ('me', 's1')
    assert chain['dialogue']['available'] and chain['dialogue']['messages'][0]['text'] == 'Question'
    assert chain['dialogue']['evidence_lines'] == [9]
    assert chain['impression']['resolved_client'] == 'unified-mcp'
    assert chain['receipt']['latency_ms'] == 75
    assert chain['outcome']['can_rate']
    with pytest.raises(analytics.V2ApiError, match='invalid_impression_id'):
        analytics.get_recall_chain(console(), None, dict(impression_id=0))
    pg_port(monkeypatch, [])
    with pytest.raises(analytics.V2ApiError, match='impression_not_found'):
        analytics.get_recall_chain(console(), None, dict(impression_id=99))


def test_unified_recall_attribution(monkeypatch):
    """Exercise the RPC entrypoint with the normalized X-EvolvMem-Agent/Model hints."""
    import threading
    from types import SimpleNamespace
    from evolvmem.history_pg import unified_mcp_host as module

    host = module.UnifiedMcpHost.__new__(module.UnifiedMcpHost)
    host._lock = threading.Lock()
    host._session_clients = {}
    host.control_store = None  # Default recall tuning in this attribution-only fixture.
    host.request_timeout_seconds = 3
    host.allow_sleep_probe = False
    host._exp_settings = lambda: object()
    host._resolve_user_id = lambda identity, **kwargs: "actor"
    host._experience_owners = lambda user, deadline: ([user], "")
    device = "4c846920-1f56-4b6f-848e-06aaf1e32dc9"
    identity = SimpleNamespace(principal_id="p", device_id=device)
    recorded = []

    def capture(*args, attribution, **kwargs):
        recorded.append((attribution.client, attribution.model, attribution.actor, attribution.device_id))
        return {"results": []}

    monkeypatch.setattr(module.exp_v2_mcp, "call_pg_experience_recall", capture)
    monkeypatch.setattr(module.exp_v2_mcp, "call_experience_v2_tool", capture)
    replies = []

    def rpc(method, params, headers=None, transport="transport"):
        host.serve_rpc(identity, {"id": 1, "method": method, "params": params},
                       publish=replies.append, session_id=transport, client_hint=headers)
        assert not replies[-1]["result"].get("isError")

    rpc("initialize", {"clientInfo": {"name": "codex-cli", "model": "init-model"}})
    recall = {"name": "experience_recall", "arguments": {"query": "example", "session_id": "chat"}}
    rpc("tools/call", recall)
    rpc("tools/call", recall, {"name": "antigravity", "model": "gemini"})
    rpc("tools/call", {"name": "experience_feedback_report", "arguments": {}}, {"model": "turn-model"})
    rpc("tools/call", recall, transport="other")
    assert recorded == [
        ("codex", "init-model", "actor", device), ("antigravity", "gemini", "actor", device),
        ("codex", "turn-model", "actor", device), ("unified-mcp", "unknown", "actor", device),
    ]
    assert host._resolve_attribution("actor", identity, args={"constraints": {"client": "agy"}}).client == "antigravity"
    assert host._resolve_attribution("actor", identity, args={"client": "dsh"}).client == "dsh"
    other = SimpleNamespace(principal_id="foreign", device_id=device)
    assert host._resolve_attribution("other", other, session_id="transport").client == "unified-mcp"

    for index in range(512):
        rpc("initialize", {"clientInfo": {"name": "dsh"}}, {"model": "cached"}, str(index))
    assert len(host._session_clients) == 512
    assert host._resolve_attribution("actor", identity, session_id="transport").client == "unified-mcp"
    assert host._resolve_attribution("actor", identity, session_id="511").model == "cached"
