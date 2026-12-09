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
