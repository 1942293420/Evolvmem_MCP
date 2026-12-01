from __future__ import annotations

from datetime import datetime, timezone

from evolvmem.experience_v2.pipeline.live_worker import run_live_pipeline_tick
from evolvmem.experience_v2.pipeline.history_reader import HistorySessionSummary, InMemoryHistoryReader
from evolvmem.experience_v2.pipeline.scheduler import DEFAULT_PIPELINE_VERSION
from evolvmem.product_policy import ProductPolicy
from tests.stage3.test_task39_live_worker import _DummyEmbedder, _live_fake_transports, _make_live_session


class _WindowCheckingReader(InMemoryHistoryReader):
    def __init__(self, sessions):
        super().__init__(sessions)
        self.since_calls: list[str] = []
        self.ref_calls: list[list[str]] = []

    def list_live_sessions(self, *, since: str, limit: int, offset: int):
        self.since_calls.append(since)
        rows = super().list_sessions(limit=limit, offset=offset, dedupe_logical_sessions=True)
        return [r for r in rows if r.created_at >= since]

    def list_sessions_by_refs(self, source_refs):
        refs = list(source_refs)
        self.ref_calls.append(refs)
        out: list[HistorySessionSummary] = []
        for r in refs:
            sess = self.get_session(r)
            if sess is not None:
                out.append(sess.summary)
        return out


def test_incremental_watermark_advances_uses_overlap_and_supports_full_rescan(pg_s3_migrated):
    conn, *_ = pg_s3_migrated
    _, flash, strong, judge = _live_fake_transports()
    pol = ProductPolicy(experience_pipeline_enabled=True, experience_gate_mode="review")
    sessions = [
        _make_live_session("archive:7001", created_at="2026-11-14T10:00:00+00:00"),
        _make_live_session("archive:7002", created_at="2026-11-26T12:00:00+00:00"),
    ]
    reader = _WindowCheckingReader(sessions)

    r1 = run_live_pipeline_tick(
        conn, history_reader=reader, since="2026-11-14T00:00:00Z", owner_id="wm-owner",
        policy=pol, limit=10, now=datetime(2026, 11, 26, 12, 5, tzinfo=timezone.utc),
        flash_transport=flash, strong_transport=strong, judge_transport=judge,
        embedder=_DummyEmbedder(),
    )
    assert r1["scan_mode"] == "full"
    assert r1["completed"] == 2
    wm = conn.execute("SELECT last_archive_id FROM pipeline_live_scan_watermarks WHERE owner_id='wm-owner'").fetchone()
    assert wm == (7002,)

    # Second tick uses incremental window (12:00 - 15m = 11:45), skipping archive:7001 cleanly.
    r2 = run_live_pipeline_tick(
        conn, history_reader=reader, since="2026-11-14T00:00:00Z", owner_id="wm-owner",
        policy=pol, limit=10, now=datetime(2026, 11, 26, 12, 10, tzinfo=timezone.utc),
        flash_transport=flash, strong_transport=strong, judge_transport=judge,
        embedder=_DummyEmbedder(),
    )
    assert r2["scan_mode"] == "incremental"
    assert reader.since_calls[-1].startswith("2026-11-26T11:45:00")
    assert r2["scanned"] == 1 and r2["already_processed"] == 1

    # Inject a deferred segment run referencing archive:7001 (< 11:45) and confirm unresolved ref union recovers it.
    conn.execute(
        """INSERT INTO pipeline_segment_runs
               (owner_id,track,session_id,segment_hash,pipeline_version,status)
           VALUES ('wm-owner','live','archive:7001','seg-retry',%s,'deferred')""",
        (DEFAULT_PIPELINE_VERSION,),
    )
    r3 = run_live_pipeline_tick(
        conn, history_reader=reader, since="2026-11-14T00:00:00Z", owner_id="wm-owner",
        policy=pol, limit=10, now=datetime(2026, 11, 26, 12, 15, tzinfo=timezone.utc),
        flash_transport=flash, strong_transport=strong, judge_transport=judge,
        embedder=_DummyEmbedder(),
    )
    assert "archive:7001" in (reader.ref_calls[-1] if reader.ref_calls else [])

    # --full-rescan bypasses watermark.
    r4 = run_live_pipeline_tick(
        conn, history_reader=reader, since="2026-11-14T00:00:00Z", owner_id="wm-owner",
        policy=pol, limit=10, now=datetime(2026, 11, 26, 12, 20, tzinfo=timezone.utc),
        flash_transport=flash, strong_transport=strong, judge_transport=judge,
        embedder=_DummyEmbedder(), full_rescan=True,
    )
    assert r4["scan_mode"] == "full" and r4["scanned"] == 2
