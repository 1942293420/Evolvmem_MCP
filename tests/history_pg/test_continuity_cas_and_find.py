"""Tests for Step 3: PgContinuityStore CAS version checks, begin idempotency, and keyword find."""
from __future__ import annotations

from contextlib import contextmanager
import os
from pathlib import Path
import uuid

import psycopg
import pytest

from evolvmem.history_pg.continuity_store import PgContinuityStore
from evolvmem.lan_sharing import LanError


def _stage5_pg_base_dsn(dbname: str = "postgres") -> str | None:
    pw = os.environ.get("EVOLVMEM_TEST_PG_PASSWORD")
    if not pw:
        pw_file = Path("/tmp/evolvmem-pg-stage5.pw")
        if pw_file.is_file():
            pw = pw_file.read_text(encoding="utf-8").strip()
    if not pw:
        return None
    return f"host=127.0.0.1 port=55434 dbname={dbname} user=postgres password={pw}"


class _TempConfig:
    @staticmethod
    def resolve_user_history_db(user_id: str) -> str:
        return f"hist_{user_id}"


class _TempPool:
    def __init__(self, dsn: str) -> None:
        self._dsn = dsn

    @contextmanager
    def connection(self, dbname: str, *, role_kind: str = "reader", statement_timeout_ms: int | None = None):
        with psycopg.connect(self._dsn) as conn:
            yield conn


@pytest.fixture
def pg_continuity():
    admin_dsn = _stage5_pg_base_dsn("postgres")
    if not admin_dsn:
        pytest.skip("Stage 5 PG test container password unavailable")
    tmp_db = f"test_cont_{uuid.uuid4().hex[:10]}"
    sql_dir = Path("/home/jiangli/.worktrees/evolvmem-evolution/evolvmem/history_pg/sql")
    with psycopg.connect(admin_dsn, autocommit=True) as admin:
        admin.execute(f'CREATE DATABASE "{tmp_db}"')
    try:
        db_dsn = _stage5_pg_base_dsn(tmp_db)
        assert db_dsn is not None
        with psycopg.connect(db_dsn, autocommit=True) as conn:
            conn.execute("CREATE EXTENSION IF NOT EXISTS vector WITH SCHEMA public")
            for sql_name in ("001_organized_history_schema.sql", "002_runtime_capture_and_continuity.sql"):
                conn.execute((sql_dir / sql_name).read_text(encoding="utf-8"))
        yield PgContinuityStore(_TempConfig(), pool=_TempPool(db_dsn)), db_dsn
    finally:
        with psycopg.connect(admin_dsn, autocommit=True) as admin:
            admin.execute(
                "SELECT pg_terminate_backend(pid) FROM pg_stat_activity WHERE datname = %s AND pid <> pg_backend_pid()",
                (tmp_db,),
            )
            admin.execute(f'DROP DATABASE IF EXISTS "{tmp_db}"')


def test_continuity_checkpoint_cas_and_parallel_isolation(pg_continuity) -> None:
    store, _ = pg_continuity
    ws = "/tmp/ws-alpha"
    dev = "dev-a"

    beg1 = store.dispatch("jiangli", "continuity_begin", {
        "project": "ozon-sync",
        "alias": "欧松同步",
        "workspace_path": ws,
        "device_id": dev,
        "summary": "Initial ozon sync task",
        "request_id": f"beg1-{uuid.uuid4().hex}",
    })
    assert beg1["created"] is True
    assert beg1["checkpoint_revision"] == 1
    ws_id_1 = beg1["workstream_id"]

    # Replay continuity_begin on same workspace MUST NOT overwrite progress or bump revision
    beg2 = store.dispatch("jiangli", "continuity_begin", {
        "project": "ozon-sync",
        "workspace_path": ws,
        "device_id": dev,
        "summary": "Attempted overwrite via begin",
        "request_id": f"beg2-{uuid.uuid4().hex}",
    })
    assert beg2["created"] is False
    assert beg2["workstream_id"] == ws_id_1
    assert beg2["checkpoint_revision"] == 1

    # Valid CAS save advances revision 1 -> 2
    cp1 = store.dispatch("jiangli", "continuity_checkpoint", {
        "workstream_id": ws_id_1,
        "project": "ozon-sync",
        "workspace_path": ws,
        "device_id": dev,
        "summary": "Step 1 verified",
        "next_step": "Run Ozon API test",
        "expected_checkpoint_revision": 1,
        "adopted_experiences": ["exp-123"],
        "request_id": f"cp1-{uuid.uuid4().hex}",
    })
    assert cp1["checkpoint_revision"] == 2
    assert cp1["state_version"] == 2

    # Stale CAS save (expected_revision=1 when DB is 2) MUST reject with revision_conflict and preserve Step 1
    with pytest.raises(LanError, match="revision_conflict"):
        store.dispatch("jiangli", "continuity_checkpoint", {
            "workstream_id": ws_id_1,
            "project": "ozon-sync",
            "workspace_path": ws,
            "device_id": dev,
            "summary": "Stale parallel overwrite",
            "expected_revision": 1,
            "request_id": f"cp-stale-{uuid.uuid4().hex}",
        })

    resumed = store.continuity_resume("jiangli", {"project": "ozon-sync", "workspace_path": ws, "device_id": dev})
    assert resumed["checkpoint_revision"] == 2
    assert "Step 1 verified" in resumed["checkpoint"]["l1"]
    assert "exp-123" in resumed["checkpoint"]["l2"]


def test_continuity_find_keyword_alias_and_readonly(pg_continuity) -> None:
    store, db_dsn = pg_continuity
    store.dispatch("jiangli", "continuity_begin", {
        "project": "ozon-sync",
        "alias": "欧松日发货",
        "workspace_path": "/tmp/ws-ozon",
        "device_id": "dev-1",
        "summary": "Align Ozon FBO shipment deduction and ad fee formula",
        "next_step": "Verify settlement CSV columns",
        "request_id": f"f1-{uuid.uuid4().hex}",
    })
    store.dispatch("jiangli", "continuity_begin", {
        "project": "erpnext-ops",
        "alias": "ERP运维",
        "workspace_path": "/tmp/ws-erp",
        "device_id": "dev-1",
        "summary": "Check MariaDB slow query log and backup cron",
        "request_id": f"f2-{uuid.uuid4().hex}",
    })

    with psycopg.connect(db_dsn) as conn:
        focus_before = conn.execute("SELECT project, workstream_id, revision FROM em_runtime.continuity_focus ORDER BY project").fetchall()

    # 1. Search by Chinese alias
    res_alias = store.dispatch("jiangli", "continuity_find", {"query": "欧松日发货"})
    assert res_alias["found"] is True
    assert res_alias["read_only"] is True
    assert res_alias["count"] == 1
    assert res_alias["candidates"][0]["project"] == "ozon-sync"
    assert "checkpoint" in res_alias["candidates"][0]

    # 2. Search by checkpoint keyword
    res_kw = store.dispatch("jiangli", "continuity_find", {"query": "MariaDB backup"})
    assert res_kw["found"] is True
    assert res_kw["candidates"][0]["project"] == "erpnext-ops"
    assert "checkpoint" in res_kw["candidates"][0]["match_fields"]

    # 3. Ensure continuity_find never touches continuity_focus
    with psycopg.connect(db_dsn) as conn:
        focus_after = conn.execute("SELECT project, workstream_id, revision FROM em_runtime.continuity_focus ORDER BY project").fetchall()
    assert focus_after == focus_before
