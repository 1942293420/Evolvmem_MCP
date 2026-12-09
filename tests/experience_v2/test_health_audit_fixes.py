"""Regression tests for 2026-12-10 full health audit fixes."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace

import pytest

from evolvmem.experience_v2 import hybrid_search as hs
from evolvmem.experience_v2.pipeline import live_worker as lw


def test_min_matches_required_matches_legacy_keyword_gate() -> None:
    """_min_matches_required must produce exact same pass/fail boundary as _keyword()."""
    cases = [
        (1, 0.45, 2),
        (1, 0.55, 3),
        (3, 0.45, 2),
        (4, 0.55, 3),
        (5, 0.55, 3),
        (9, 0.45, 2),
        (10, 0.45, 2),
        (10, 0.58, 3),
        (16, 0.45, 2),
        (24, 0.58, 3),
        (40, 0.55, 3),
        (64, 0.58, 3),
    ]
    for n, min_score, min_matches in cases:
        need = hs._min_matches_required(n, min_score, min_matches)
        if n >= 5 and min_matches >= 3:
            req = min(min_matches, n)
        else:
            req = min(min(2, min_matches) if min_matches < 2 else 2, n)
        for m in range(0, n + 1):
            std_ok = (m >= req) and (m / n >= min_score)
            if n >= 10:
                long_req = max(5, min_matches + 3)
                long_ratio = max(0.25, min_score - 0.15)
                long_ok = (m >= long_req) and (m / n >= long_ratio)
                expected = std_ok or long_ok
            else:
                expected = std_ok
            assert (m >= need) is expected, (n, min_score, min_matches, m, need)


def test_live_worker_advances_watermark_without_crashing_when_large_present_and_incomplete_empty(monkeypatch) -> None:
    """When large>0 (deferred_size) and all waiting sources complete, min(incomplete_dts) must not crash."""
    t0 = datetime(2026, 12, 9, 10, 0, tzinfo=timezone.utc)
    t1 = t0 + timedelta(minutes=5)
    src_ok = SimpleNamespace(
        summary=SimpleNamespace(source_ref='archive:101', source_bytes=2048, session_id='s-1', library='personal', history_owner_id='xuan'),
        created=t1, family='fam-1', version='v1', immutable=True, native_upload=False,
    )
    saved: list[tuple[str, datetime, int]] = []

    class _FakeCursor:
        def __init__(self, row=(0, 0)):
            self._row = row

        def fetchone(self):
            return self._row

        def fetchall(self):
            return []

    class _FakeConn:
        def execute(self, sql, params=()):
            if 'SELECT COUNT(*)::int' in sql:
                return _FakeCursor((0, 0))
            if 'SELECT COALESCE(MAX(id), 0)' in sql:
                return _FakeCursor((0,))
            return _FakeCursor((1,))

    monkeypatch.setattr(lw, 'resolve_owner_id', lambda conn, owner_id: 'xuan')
    monkeypatch.setattr(lw, '_effective_scan_since', lambda conn, owner, since_dt, full_rescan=False: (t0, 'incremental'))
    monkeypatch.setattr(lw, '_unresolved_source_refs', lambda conn, owner, version, drain_deferred=True: [])
    monkeypatch.setattr(lw, '_scan_since_cutover', lambda *a, **kw: ([(src_ok.summary, t1)], 2, 0))
    monkeypatch.setattr(lw.live_sources, 'worklist', lambda *a, **kw: ([(src_ok, [])], 0, 1))  # large = 1
    monkeypatch.setattr(lw, '_advance_source', lambda *a, **kw: {'status': 'completed', 'proposals': 0})
    monkeypatch.setattr(lw, '_save_watermark', lambda conn, owner, dt, aid: saved.append((owner, dt, aid)))

    policy = SimpleNamespace(valid=True, experience_pipeline_enabled=True, experience_gate_mode='review')
    out = lw.run_live_pipeline_tick(
        _FakeConn(),
        history_reader=SimpleNamespace(requires_known_archive_size=False),
        since='2026-11-14T12:39:04Z',
        owner_id='xuan',
        policy=policy,
        flash_transport=lambda *a, **kw: {},
        strong_transport=lambda *a, **kw: {},
        judge_transport=lambda *a, **kw: {},
        embedder=SimpleNamespace(close=lambda: None),
        completed_habit_scan={'scanned': 0, 'errors': 0},
    )
    assert out['status'] == 'completed'
    assert out['deferred_size'] == 1
    assert saved == [('xuan', t1, 101)]


def test_cutover_lock_imports_cleanly_without_fcntl() -> None:
    import evolvmem.cutover_lock as cl

    assert hasattr(cl, 'CutoverLock')
    assert hasattr(cl, 'CutoverLockTimeout')


def test_migration_025_present_and_grants_reader_role() -> None:
    mig = Path('evolvmem/experience_v2/migrations/025_reader_gate_control_and_variant_cleanup.sql')
    text = mig.read_text(encoding='utf-8')
    assert 'GRANT SELECT ON experience_owner_gate_control TO evolvmem_experience_reader' in text
    assert 'DELETE FROM experience_query_variants' in text


def test_live_sources_worklist_closes_superseded_attempted_checkpoint() -> None:
    """Older attempted checkpoint must be marked completed and skipped when a newer source_order is terminal."""
    from evolvmem.experience_v2.pipeline import live_sources as ls

    t0 = datetime(2026, 11, 20, 5, 0, tzinfo=timezone.utc)
    dig = 'a' * 64
    fam_hex = 'b' * 64
    summ = SimpleNamespace(
        source_ref='archive:33599',
        session_id='s-33599',
        external_session_id=f'{fam_hex}:{dig}',
        logical_session_id='logical-1',
        source_digest=dig,
        source_bytes=1024,
        source_order=100,
        adapter='codex',
        project='proj',
        library='personal',
        history_owner_id='jiangli',
    )
    src = ls.identify(summ, t0)
    updates: list[tuple[str, tuple]] = []

    class _FakeCur:
        def __init__(self, rows):
            self._rows = rows

        def fetchall(self):
            return self._rows

    class _FakeConn:
        def execute(self, sql, params=()):
            if 'SELECT family,source_version,status' in sql:
                return _FakeCur([
                    (src.family, dig, 'attempted', t0, None, None, None, 100),
                    (src.family, 'c' * 64, 'completed', t0 + timedelta(minutes=10), 'c' * 64, 2048, 10, 200),
                ])
            if 'UPDATE pipeline_live_source_checkpoints' in sql:
                updates.append((sql, params))
            return _FakeCur([])

    waiting, skipped, oversized = ls.worklist(_FakeConn(), 'jiangli', 'exp-v2-live-1', [(summ, t0)])
    assert waiting == []
    assert skipped == 1
    assert oversized == 0
    assert len(updates) == 1
    assert updates[0][1] == ('jiangli', 'exp-v2-live-1', src.family, dig)


def test_live_worker_does_not_starve_large_source_after_already_processed(monkeypatch) -> None:
    """An already_processed no-op item before a large source must not starve the large source."""
    t0 = datetime(2026, 11, 26, 17, 0, tzinfo=timezone.utc)
    t1 = t0 + timedelta(minutes=1)
    t2 = t0 + timedelta(minutes=2)
    src_noop = SimpleNamespace(
        summary=SimpleNamespace(source_ref='archive:1', source_bytes=1024, session_id='s-1', library='personal', history_owner_id='jiangli'),
        created=t1, family='fam-1', version='v1', immutable=True, native_upload=False,
    )
    src_large = SimpleNamespace(
        summary=SimpleNamespace(source_ref='archive:2', source_bytes=50 * 1024 * 1024, session_id='s-2', library='personal', history_owner_id='jiangli'),
        created=t2, family='fam-2', version='v2', immutable=True, native_upload=False,
    )
    processed_refs: list[str] = []

    class _FakeCursor:
        def __init__(self, row=(0, 0)):
            self._row = row

        def fetchone(self):
            return self._row

        def fetchall(self):
            return []

    class _FakeConn:
        def execute(self, sql, params=()):
            if 'SELECT COUNT(*)::int' in sql:
                return _FakeCursor((0, 0))
            if 'SELECT COALESCE(MAX(id), 0)' in sql:
                return _FakeCursor((0,))
            return _FakeCursor((1,))

    def _fake_advance(conn, scheduler, reader, owner, version, source, preds, now):
        processed_refs.append(source.summary.source_ref)
        if source.summary.source_ref == 'archive:1':
            return {'status': 'already_processed', 'proposals': 0}
        return {'status': 'completed', 'proposals': 0}

    saved: list[tuple[str, datetime, int]] = []
    monkeypatch.setattr(lw, 'resolve_owner_id', lambda conn, owner_id: 'jiangli')
    monkeypatch.setattr(lw, '_effective_scan_since', lambda conn, owner, since_dt, full_rescan=False: (t0, 'incremental'))
    monkeypatch.setattr(lw, '_unresolved_source_refs', lambda conn, owner, version, drain_deferred=True: [])
    monkeypatch.setattr(lw, '_scan_since_cutover', lambda *a, **kw: ([(src_noop.summary, t1), (src_large.summary, t2)], 2, 0))
    monkeypatch.setattr(lw.live_sources, 'worklist', lambda *a, **kw: ([(src_noop, []), (src_large, [])], 0, 0))
    monkeypatch.setattr(lw, '_advance_source', _fake_advance)
    monkeypatch.setattr(lw, '_save_watermark', lambda conn, owner, dt, aid: saved.append((owner, dt, aid)))

    policy = SimpleNamespace(valid=True, experience_pipeline_enabled=True, experience_gate_mode='review')
    out = lw.run_live_pipeline_tick(
        _FakeConn(),
        history_reader=SimpleNamespace(requires_known_archive_size=False),
        since='2026-11-14T12:39:04Z',
        owner_id='jiangli',
        policy=policy,
        flash_transport=lambda *a, **kw: {},
        strong_transport=lambda *a, **kw: {},
        judge_transport=lambda *a, **kw: {},
        embedder=SimpleNamespace(close=lambda: None),
        completed_habit_scan={'scanned': 0, 'errors': 0},
    )
    assert processed_refs == ['archive:1', 'archive:2']
    assert out['completed'] == 1
    assert saved == [('jiangli', t2, 2)]


def test_l0_and_clean_line_stop_false_truncation_rejects_on_ascii_heavy_rules() -> None:
    """Fix 1: 130-190 char Chinese+ASCII rules must pass cleanly without forced ellipsis or dangling semicolon."""
    from evolvmem.experience_v2.gate.rules import L0_LIMITS, evaluate_l0_fields
    from evolvmem.experience_v2.pipeline.extract import _clean_line

    assert L0_LIMITS['problem'] >= 180
    assert L0_LIMITS['solution'] >= 400
    assert L0_LIMITS['reusable_experience'] >= 220

    # Real JR18 & XR09 samples previously false-rejected by L0 at 120 chars
    jr18_reus = (
        '时间字段解析必须捕获 ValueError/TypeError/InvalidOperation/OverflowError/OSError，'
        '失败时记 invalid_<字段> 警告并返回 None+invalid 精度，禁止静默当 0 计费。'
    )
    xr09_reus = (
        'Windows 本地连 127.0.0.1 端口报 10013/0x271D 时，先运行 '
        'netsh int ipv4 show excludedportrange protocol=tcp 查该端口是否被 Hyper-V/WinNAT 保留，再换端口或重置排除段。'
    )
    for reus in (jr18_reus, xr09_reus):
        cleaned = _clean_line(reus, L0_LIMITS['reusable_experience'], preserve_truncation_marker=True)
        assert cleaned == reus
        assert not cleaned.endswith('…')
        verdict, rc, _ = evaluate_l0_fields({
            'category': '数据经验',
            'kind': 'procedure',
            'problem': '脚本解析时间字段或连接本地端口失败需要定位根因',
            'solution': '按实测捕获对应异常或排查系统保留端口段并记录告警后恢复正常运行。',
            'reusable_experience': cleaned,
        }, require_evidence=False)
        assert (verdict, rc) == ('pass', None)

    # Semicolon boundary snapping must close with '。' instead of leaving a dangling trailing '；'
    semi_overlong = ('美客多FULL走官方库存API，蓝鲸BI用本地Playwright补查，亚马逊走领星库存API；' + '补充长尾说明' * 40)
    snapped = _clean_line(semi_overlong, 80, preserve_truncation_marker=True)
    assert len(snapped) <= 80
    assert snapped.endswith('。')
    assert not snapped.endswith('；')

    # Truly runaway unpunctuated overflow still emits ellipsis so L0 rejects genuine truncation
    runaway = '缺少任何句末标点的超长碎片' * 25
    forced = _clean_line(runaway, L0_LIMITS['reusable_experience'], preserve_truncation_marker=True)
    assert len(forced) <= L0_LIMITS['reusable_experience']
    assert forced.endswith('…')


def test_l2_prompts_within_budget_and_harden_against_wrapped_ops_trivia() -> None:
    """Fix 2: Prompts remain <=600 tokens while explicitly blocking path/command-wrapped generic ops trivia."""
    from evolvmem.experience_v2.gate.value import L2_JUDGE_SYSTEM_PROMPT, L2_PREDICT_SYSTEM_PROMPT
    from evolvmem.experience_v2.llm_meter import estimate_tokens
    from evolvmem.experience_v2.pipeline.extract import EXTRACT_SYSTEM_PROMPT

    assert estimate_tokens(EXTRACT_SYSTEM_PROMPT) <= 600
    assert estimate_tokens(L2_PREDICT_SYSTEM_PROMPT) <= 600
    assert estimate_tokens(L2_JUDGE_SYSTEM_PROMPT) <= 600
    assert '对比参考答案' in L2_JUDGE_SYSTEM_PROMPT
    for kw in ('PATH', 'venv', 'information_schema', 'Select-String', 'ssh-keygen', '严格一致'):
        assert kw in L2_JUDGE_SYSTEM_PROMPT


def test_l2_contradiction_guard_escalates_l2a_and_reconciles_l2b() -> None:
    """Fix 3: Self-contradictory L2a reject (XR12 pattern) escalates to L2b; weak_evidence rejects remain intact."""
    import json
    from evolvmem.experience_v2.gate.value import _detect_judge_contradiction, assess_value_cascade

    # Exact XR12 production contradiction: verdict=reject(common_knowledge) while detail states business rule + blind miss/conflict
    xr12_detail = '参考根因是证明片段混入非规格文本被校验判无效，属业务口径；盲测猜成数值精度/哈希不匹配并改校验逻辑，与参考口径冲突且未命中具体机制'
    assert _detect_judge_contradiction(True, 'common_knowledge', xr12_detail) == 'detail_contradicts_reject'

    # Genuine weak_evidence reject that also notes blind miss (JR03 pattern) must NOT be treated as contradiction
    jr03_detail = '参考仅称根因在portal-search.js搜索逻辑，未暴露具体缺陷机制，属根因未暴露；且盲测泛化为PowerShell平台差异，未命中具体机制。'
    assert _detect_judge_contradiction(True, 'weak_evidence', jr03_detail) is None

    # Genuine common_knowledge reject must NOT be treated as contradiction
    ck_detail = '盲测已独立命中参考核心机制：Windows默认编码非UTF-8，属通用跨平台常识。'
    assert _detect_judge_contradiction(True, 'common_knowledge', ck_detail) is None

    # Contradictory pass where detail says blind hit + generic trivia
    assert _detect_judge_contradiction(False, 'common_knowledge', '盲测已独立命中，属通用运维常识，应拦截。') == 'detail_contradicts_pass'

    # End-to-end assess_value_cascade: L2a self-contradictory reject escalates to L2b instead of killing proposal
    calls: list[tuple[str, str]] = []

    class _NoopConn:
        def execute(self, *a, **kw):
            return SimpleNamespace(fetchone=lambda: (0,), fetchall=lambda: [])

    def flash_tr(model, messages, max_tokens):
        is_judge = '对比参考答案' in messages[0]['content']
        calls.append(('flash', 'judge' if is_judge else 'predict'))
        if not is_judge:
            return {'text': '猜成数值精度或哈希校验失败，修改校验逻辑', 'input_tokens': 30, 'output_tokens': 20}
        return {
            'text': json.dumps({
                'verdict': 'reject',
                'reason_code': 'common_knowledge',
                'confidence': 0.85,
                'detail': xr12_detail,
            }, ensure_ascii=False),
            'input_tokens': 50, 'output_tokens': 40,
        }

    def strong_tr(model, messages, max_tokens):
        is_judge = '对比参考答案' in messages[0]['content']
        calls.append(('strong', 'judge' if is_judge else 'predict'))
        if not is_judge:
            return {'text': '排查哈希签名和行号映射', 'input_tokens': 30, 'output_tokens': 20}
        return {
            'text': json.dumps({
                'verdict': 'pass',
                'reason_code': 'common_knowledge',
                'confidence': 0.9,
                'detail': '属明确业务口径，盲测未命中剔除非规格文本规则，故放行。',
            }, ensure_ascii=False),
            'input_tokens': 50, 'output_tokens': 30,
        }

    out = assess_value_cascade(
        _NoopConn(),
        problem='知识问答脚本对含退货退款金额的证明片段报 bad proof 2504:1',
        solution='证明片段混入退货退款等非规格文本，剔除后重跑通过。',
        reusable_experience='知识库证明片段只保留规格与出处，遇 bad proof 剔除退货退款等非规格文本后重跑，勿改校验逻辑。',
        scope={'project': 'eva'},
        flash_model='flash-test',
        strong_model='strong-test',
        flash_transport=flash_tr,
        strong_transport=strong_tr,
        category='业务经验',
        kind='pitfall',
    )
    assert calls == [('flash', 'predict'), ('flash', 'judge'), ('strong', 'predict'), ('strong', 'judge')]
    assert out.verdict == 'pass'
    assert out.layer == 'L2b'
    assert out.decisions[0]['meta'].get('contradiction_reconciled') == 'l2a_reject_escalated_to_l2b'

    # End-to-end L2b contradiction reconciliation: L2b pass whose detail says generic trivia + blind hit -> reject
    def strong_tr_bad_pass(model, messages, max_tokens):
        if '对比参考答案' not in messages[0]['content']:
            return {'text': '查常见安装目录把 go.exe 加入 PATH', 'input_tokens': 20, 'output_tokens': 15}
        return {
            'text': json.dumps({
                'verdict': 'pass',
                'reason_code': 'common_knowledge',
                'confidence': 0.8,
                'detail': '盲测已独立命中加PATH核心机制，属通用运维常识，应驳回。',
            }, ensure_ascii=False),
            'input_tokens': 40, 'output_tokens': 25,
        }

    out2 = assess_value_cascade(
        _NoopConn(),
        problem='Windows 执行 go version 报命令未识别',
        solution='找到 C:\\Program Files\\Go\\bin\\go.exe 加入 PATH。',
        reusable_experience='找不到 go 命令时探测常见安装目录并加入 PATH。',
        scope={'os': 'windows'},
        flash_model='flash-test',
        strong_model='strong-test',
        flash_transport=flash_tr,
        strong_transport=strong_tr_bad_pass,
        category='系统环境经验',
        kind='env_fact',
    )
    assert out2.verdict == 'reject'
    assert out2.reason_code == 'common_knowledge'
    assert out2.decisions[1]['meta'].get('contradiction_reconciled') == 'l2b_detail_contradicts_pass'
