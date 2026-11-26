"""Tests for Step 2: Backfill dead-letter isolation past poisoned archives."""
from __future__ import annotations

from datetime import datetime, timezone
import os
from pathlib import Path
import uuid

import psycopg
import pytest

from evolvmem.experience_v2.backfill.cursor import execute_scoped_backfill
from evolvmem.experience_v2.backfill.queue import BackfillQueue, MAX_BACKFILL_ATTEMPTS
from evolvmem.experience_v2.backfill.runner import BackfillRunner
from evolvmem.experience_v2.pipeline.history_reader import (
    HistoryRawRecord,
    HistorySession,
    HistorySessionSummary,
    InMemoryHistoryReader,
)
from evolvmem.experience_v2.schema import apply_experience_migrations
from evolvmem.product_policy import ProductPolicy


def _stage5_pg_dsn() -> str | None:
    pw = os.environ.get("EVOLVMEM_TEST_PG_PASSWORD")
    if not pw:
        pw_file = Path("/tmp/evolvmem-pg-stage5.pw")
        if pw_file.is_file():
            pw = pw_file.read_text(encoding="utf-8").strip()
    if not pw:
        return None
    return f"host=127.0.0.1 port=55434 dbname=postgres user=postgres password={pw}"


@pytest.fixture
def pg_backfill_schema():
    dsn = _stage5_pg_dsn()
    if not dsn:
        pytest.skip("Stage 5 PG test container password unavailable")
    schema = f"s4_dl_{uuid.uuid4().hex[:10]}"
    with psycopg.connect(dsn, autocommit=True) as admin:
        admin.execute("CREATE EXTENSION IF NOT EXISTS vector WITH SCHEMA public")
        admin.execute(f'CREATE SCHEMA "{schema}"')
    try:
        with psycopg.connect(dsn, options=f"-c search_path={schema},public") as conn:
            apply_experience_migrations(conn)
            yield conn
    finally:
        with psycopg.connect(dsn, autocommit=True) as admin:
            admin.execute(f'DROP SCHEMA IF EXISTS "{schema}" CASCADE')


def _make_good_session(ref: str, ts: str) -> HistorySession:
    return HistorySession(
        summary=HistorySessionSummary(
            session_id=ref,
            adapter="codex",
            source_format="codex-jsonl",
            project="demo",
            source_ref=ref,
            library="personal",
            external_session_id=ref,
            created_at=ts,
        ),
        records=[
            HistoryRawRecord(event_index=1, role="user", content="hello", raw_event={"recorded_at": ts}),
            HistoryRawRecord(event_index=2, role="assistant", content="done", raw_event={"recorded_at": ts}),
        ],
    )


class _PoisonedReader(InMemoryHistoryReader):
    def __init__(self, good_sessions, poisoned_ref: str):
        super().__init__(good_sessions)
        self._poisoned_ref = poisoned_ref

    def get_session(self, source_ref: str) -> HistorySession | None:
        if source_ref == self._poisoned_ref:
            raise RuntimeError("history_analysis_source_too_large")
        return super().get_session(source_ref)


def test_backfill_dead_letter_skips_poisoned_session_and_advances_cursor(pg_backfill_schema) -> None:
    conn = pg_backfill_schema
    owner = "jiangli"
    poison_ref = "archive:160"
    poison_sess = _make_good_session(poison_ref, "2026-09-17T09:11:54Z")
    older_sess = _make_good_session("archive:159", "2026-09-16T08:00:00Z")
    reader = _PoisonedReader([poison_sess, older_sess], poisoned_ref=poison_ref)

    policy = ProductPolicy(
        experience_pipeline_enabled=True,
        experience_backfill_enabled=True,
        experience_gate_mode="review",
    )
    noop = lambda **kwargs: {"text": '{"skip_reason":"task_log:routine"}', "input_tokens": 1, "output_tokens": 1}
    runner = BackfillRunner(
        history_reader=reader,
        policy=policy,
        owner_id=owner,
        flash_model="deepseek-v4-flash",
        strong_model="deepseek-chat",
        judge_model="deepseek-chat",
        flash_transport=noop,
        strong_transport=noop,
        judge_transport=noop,
        gate_mode="review",
    )
    now_night = datetime(2026, 9, 20, 2, 0, tzinfo=timezone.utc)

    # First two attempts stay retryable ('failed') and block cursor advance past archive:160
    for attempt in range(1, MAX_BACKFILL_ATTEMPTS):
        res = execute_scoped_backfill(
            conn,
            runner=runner,
            month="2026-09",
            max_sessions=2,
            now=now_night,
            enforce_night_window=False,
        )
        assert res["dead_lettered"] == 0
        row = conn.execute(
            "SELECT status, attempt_count, error_code, last_error_detail FROM backfill_jobs WHERE source_ref = %s",
            (poison_ref,),
        ).fetchone()
        assert row == ("failed", attempt, "RuntimeError", "history_analysis_source_too_large")
        assert res["cursor"] is None or res["cursor"]["last_source_ref"] != "archive:159"

    # Attempt 3 transitions archive:160 to dead_letter and allows cursor to complete past it!
    res3 = execute_scoped_backfill(
        conn,
        runner=runner,
        month="2026-09",
        max_sessions=2,
        now=now_night,
        enforce_night_window=False,
    )
    assert res3["dead_lettered"] == 1
    assert res3["dead_letter_refs"] == [poison_ref]
    assert res3["cursor"]["completed"] is True
    assert res3["cursor"]["last_source_ref"] == "archive:159"

    # Subsequent requeue_retryable_jobs MUST NOT requeue dead_letter
    requeued = BackfillQueue(owner_id=owner).requeue_retryable_jobs(
        conn, scope_kind="month", scope_value="2026-09", source_refs=[poison_ref, "archive:159"],
    )
    assert requeued == 0

    dl = BackfillQueue(owner_id=owner).list_dead_letter_jobs(conn)
    assert len(dl) == 1
    assert dl[0]["source_ref"] == poison_ref
    assert dl[0]["attempt_count"] == MAX_BACKFILL_ATTEMPTS
    assert dl[0]["last_error_detail"] == "history_analysis_source_too_large"
