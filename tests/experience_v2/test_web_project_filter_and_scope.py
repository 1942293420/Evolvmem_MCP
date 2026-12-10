"""Verify Web Console v2 experience project filtering & manual scope updates."""
from __future__ import annotations

from contextlib import contextmanager
import shutil
import sys
import pytest

from tests.experience_v2.test_hybrid_search import db, seed, vec
from evolvmem.experience_v2.hybrid_search import _where
from evolvmem.experience_v2.pg_experience_store import load_pg_experience_settings
from evolvmem.experience_v2.writer import ExperienceWriter, Op, TicketIssuer
from evolvmem.web_v2 import api_experiences as api
from evolvmem.web_v2 import experience_search as exp_search
from evolvmem.web_v2.common import V2ApiError

_REQUIRES_LINUX_STAGE5_PG = pytest.mark.skipif(
    sys.platform == "win32" or shutil.which("docker") is None,
    reason="Real pgvector integration tests require Linux Stage 5 Docker PG (55434)",
)


def test_hybrid_search_where_project_exact_vs_ai_recall_compatibility():
    # Default AI recall path (project_exact=None) keeps unscoped + project match intact
    sql_ai, params_ai = _where(["alice"], "evolvmem", {}, "active", None, None, None)
    assert "IN ('',lower(btrim(%s)))" in sql_ai
    assert "evolvmem" in params_ai

    # Exact project filter matches only the exact project (no global fallback)
    sql_ex, params_ex = _where(
        ["alice"], "", {}, "active", None, None, None,
        project_exact="EvolvMem", enforce_domain_isolation=False,
    )
    assert "IN ('',lower(btrim(%s)))" not in sql_ex
    assert "= lower(btrim(%s))" in sql_ex
    assert "EvolvMem" in params_ex

    # __empty__ matches only unscoped notes
    sql_empty, params_empty = _where(
        ["alice"], "", {}, "active", None, None, None,
        project_exact="__empty__", enforce_domain_isolation=False,
    )
    assert "COALESCE(NULLIF(btrim(n.scope->>'project'),''), NULLIF(btrim(n.scope->>'repo'),''), '') = ''" in sql_empty
    assert "__empty__" not in params_empty

    with pytest.raises(ValueError, match="invalid_recall_options"):
        _where(["alice"], "", {}, "active", None, None, None, project_exact=["bad"])  # type: ignore[arg-type]


def test_writer_payload_sha_distinguishes_update_scope_flag():
    writer = ExperienceWriter("test-secret-0123456789")
    op_keep = Op(
        action="update",
        owner_id="alice",
        actor_id="alice",
        request_id="req-1",
        note_id="note-1",
        expected_revision=1,
        category="前端经验",
        problem="p",
        solution="s",
        reusable_experience="r",
        scope={},
        update_scope=False,
    )
    op_upd = Op(
        action="update",
        owner_id="alice",
        actor_id="alice",
        request_id="req-1",
        note_id="note-1",
        expected_revision=1,
        category="前端经验",
        problem="p",
        solution="s",
        reusable_experience="r",
        scope={},
        update_scope=True,
    )
    assert writer._payload_sha(op_keep) != writer._payload_sha(op_upd)


def test_note_project_counts_folds_case_and_tracks_unscoped():
    class _FakeRes:
        def __init__(self, rows):
            self._rows = rows

        def fetchall(self):
            return self._rows

    class _FakeConn:
        def __init__(self):
            self.last_sql = ""

        def execute(self, sql, params):
            self.last_sql = sql
            return _FakeRes([
                ("", 12),
                ("evolvmem", 50),
                ("EvolvMem", 4),
                ("automation_control", 17),
            ])

    conn = _FakeConn()
    projects, unscoped = api._note_project_counts(conn, "alice", is_owner=True)
    assert unscoped == 12
    assert projects == [
        {"project": "evolvmem", "count": 54},
        {"project": "automation_control", "count": 17},
    ]
    assert "deleted_at IS NULL" in conn.last_sql


def test_write_experience_validates_and_sanitizes_scope_without_pg(monkeypatch):
    captured: list[Op] = []

    class _Settings:
        ticket_secret = "unit-test-secret-abcdef"

    @contextmanager
    def _fake_open_exp_pg(**kwargs):
        yield _Settings(), object()

    def _fake_apply(self, conn, ticket, op):
        captured.append(op)
        return {"ok": True, "note": {"id": op.note_id or "n-new", "revision": 2, "scope": op.scope}}

    monkeypatch.setattr(api, "open_exp_pg", _fake_open_exp_pg)
    monkeypatch.setattr(ExperienceWriter, "apply", _fake_apply)

    # Create strips error_signature and empty values
    api.write_experience(
        _Console(),
        "alice",
        {
            "action": "create",
            "request_id": "req-c1",
            "category": "前端经验",
            "problem": "p",
            "solution": "s",
            "reusable_experience": "r",
            "scope": {"project": "  evolvmem  ", "error_signature": "forged", "empty": "   ", "os": "Windows"},
        },
    )
    assert captured[-1].update_scope is False
    assert captured[-1].scope == {"project": "evolvmem", "os": "Windows"}

    # Update without scope keeps update_scope=False
    api.write_experience(
        _Console(),
        "alice",
        {
            "action": "update",
            "id": "n-1",
            "expected_revision": 1,
            "request_id": "req-u1",
            "category": "前端经验",
            "problem": "p",
            "solution": "s",
            "reusable_experience": "r",
        },
    )
    assert captured[-1].update_scope is False

    # Update with scope sets update_scope=True and sanitizes
    api.write_experience(
        _Console(),
        "alice",
        {
            "action": "update",
            "id": "n-1",
            "expected_revision": 2,
            "request_id": "req-u2",
            "category": "前端经验",
            "problem": "p",
            "solution": "s",
            "reusable_experience": "r",
            "scope": {"project": "automation_control", "error_signature": "bad"},
        },
    )
    assert captured[-1].update_scope is True
    assert captured[-1].scope == {"project": "automation_control"}

    # Invalid scope shapes / lengths raise 400
    for bad_scope in ("not-a-dict", {"project": "x" * 201}, {f"k{i}": "v" for i in range(21)}):
        with pytest.raises(V2ApiError, match="invalid_experience_scope"):
            api.write_experience(
                _Console(),
                "alice",
                {
                    "action": "update",
                    "id": "n-1",
                    "expected_revision": 2,
                    "request_id": "req-bad",
                    "category": "前端经验",
                    "problem": "p",
                    "solution": "s",
                    "reusable_experience": "r",
                    "scope": bad_scope,
                },
            )


def test_experience_search_validates_project_and_passes_project_exact(monkeypatch):
    calls: list[dict] = []

    def _fake_hybrid_search(conn, **kwargs):
        calls.append(kwargs)
        return {"items": [], "total": 0, "diagnostics": {"mode": "keywords_only"}}

    class _Client:
        retrieval_contract_id = "test"

        def encode_query(self, text, *, deadline):
            raise RuntimeError("embedding_unavailable")

    monkeypatch.setattr(exp_search, "hybrid_search", _fake_hybrid_search)
    from evolvmem.experience_v2.embedding_client import EmbeddingClient
    monkeypatch.setattr(EmbeddingClient, "from_environment", classmethod(lambda cls: _Client()))

    exp_search.search_notes(
        object(), owner_id="alice", params={"q": "dropdown", "project": "evolvmem"},
        status="active", category="", origin="", kind="", limit=20, offset=0,
    )
    assert calls[-1]["project_exact"] == "evolvmem"
    assert calls[-1]["enforce_domain_isolation"] is False

    exp_search.search_notes(
        object(), owner_id="alice", params={"q": "dropdown", "project": "all"},
        status="active", category="", origin="", kind="", limit=20, offset=0,
    )
    assert calls[-1]["project_exact"] is None
    assert calls[-1]["enforce_domain_isolation"] is True

    with pytest.raises(V2ApiError, match="invalid_recall_options"):
        exp_search.search_notes(
            object(), owner_id="alice", params={"q": "dropdown", "project": []},
            status="active", category="", origin="", kind="", limit=20, offset=0,
        )


class _Console:
    def dispatch(self, method, path, params, session):
        return 200, {}, {
            "current_user": {"id": session},
            "libraries": [
                {"id": session, "can_read_experience": True, "can_read_history": True},
                {"id": "alice", "can_read_experience": session == "reader", "can_read_history": False},
            ],
        }


@pytest.fixture
def web(db, monkeypatch):
    class _FakeSettings:
        ticket_secret = b"stage5-unit-ticket-secret-0123456789"

    @contextmanager
    def opened(**kwargs):
        yield _FakeSettings(), db

    monkeypatch.setattr(api, "open_exp_pg", opened)
    from evolvmem.experience_v2.embedding_client import EmbeddingClient

    class _Client:
        retrieval_contract_id = "test1024"

        def encode_query(self, text, *, deadline):
            return vec()

    monkeypatch.setattr(EmbeddingClient, "from_environment", classmethod(lambda cls: _Client()))
    return db


@_REQUIRES_LINUX_STAGE5_PG
def test_list_experiences_filters_exact_project_and_unscoped_in_browse_and_search(web):
    seed(web, "n-ev", problem="EvolvMem dropdown search", scope={"project": "evolvmem"}, similarity=0.92)
    seed(web, "n-ac", problem="Automation dropdown search", scope={"project": "automation_control"}, similarity=0.92)
    seed(web, "n-global", problem="Global dropdown search", scope={}, similarity=0.92)

    all_browse = api.list_experiences(_Console(), "alice", {})
    assert all_browse["total"] == 3
    assert all_browse["unscoped_count"] == 1
    proj_map = {r["project"]: r["count"] for r in all_browse["projects"]}
    assert proj_map == {"automation_control": 1, "evolvmem": 1}

    only_ev = api.list_experiences(_Console(), "alice", {"project": "EvolvMem"})
    assert [n["id"] for n in only_ev["items"]] == ["n-ev"]
    assert only_ev["total"] == 1

    only_global = api.list_experiences(_Console(), "alice", {"project": "__empty__"})
    assert [n["id"] for n in only_global["items"]] == ["n-global"]
    assert only_global["total"] == 1

    search_ev = api.list_experiences(_Console(), "alice", {"q": "dropdown search", "project": "evolvmem"})
    assert [n["id"] for n in search_ev["items"]] == ["n-ev"]
    assert search_ev["total"] == 1

    search_global = api.list_experiences(_Console(), "alice", {"q": "dropdown search", "project": "__empty__"})
    assert [n["id"] for n in search_global["items"]] == ["n-global"]
    assert search_global["total"] == 1


@_REQUIRES_LINUX_STAGE5_PG
def test_write_experience_update_scope_preserves_or_updates_safely(web):
    created = api.write_experience(
        _Console(),
        "alice",
        {
            "action": "create",
            "request_id": "scope-test-create-1",
            "category": "前端经验",
            "problem": "下拉框缺少搜索",
            "solution": "改为可搜索组合框",
            "reusable_experience": "多项目下拉框必须支持搜索",
            "scope": {"project": "evolvmem", "os": "Windows"},
        },
    )
    assert created["ok"]
    nid = created["note"]["id"]
    assert created["note"]["scope"] == {"os": "Windows", "project": "evolvmem"}

    # Update without scope preserves existing scope
    u1 = api.write_experience(
        _Console(),
        "alice",
        {
            "action": "update",
            "id": nid,
            "expected_revision": 1,
            "request_id": "scope-test-upd-1",
            "category": "前端经验",
            "problem": "下拉框缺少搜索（修订）",
            "solution": "改为可搜索组合框",
            "reusable_experience": "多项目下拉框必须支持搜索",
        },
    )
    assert u1["ok"] and u1["note"]["revision"] == 2
    assert u1["note"]["scope"] == {"os": "Windows", "project": "evolvmem"}

    # Update with explicit scope changes project and strips injected error_signature
    u2 = api.write_experience(
        _Console(),
        "alice",
        {
            "action": "update",
            "id": nid,
            "expected_revision": 2,
            "request_id": "scope-test-upd-2",
            "category": "前端经验",
            "problem": "下拉框缺少搜索（修订）",
            "solution": "改为可搜索组合框",
            "reusable_experience": "多项目下拉框必须支持搜索",
            "scope": {"project": "automation_control", "os": "Windows", "error_signature": "forged"},
        },
    )
    assert u2["ok"] and u2["note"]["revision"] == 3
    assert u2["note"]["scope"] == {"os": "Windows", "project": "automation_control"}

    # Clear project back to global
    u3 = api.write_experience(
        _Console(),
        "alice",
        {
            "action": "update",
            "id": nid,
            "expected_revision": 3,
            "request_id": "scope-test-upd-3",
            "category": "前端经验",
            "problem": "下拉框缺少搜索（修订）",
            "solution": "改为可搜索组合框",
            "reusable_experience": "多项目下拉框必须支持搜索",
            "scope": {"os": "Windows"},
        },
    )
    assert u3["ok"] and u3["note"]["revision"] == 4
    assert u3["note"]["scope"] == {"os": "Windows"}

    with pytest.raises(V2ApiError, match="invalid_experience_scope"):
        api.write_experience(
            _Console(),
            "alice",
            {
                "action": "update",
                "id": nid,
                "expected_revision": 4,
                "request_id": "scope-test-upd-bad",
                "category": "前端经验",
                "problem": "p",
                "solution": "s",
                "reusable_experience": "r",
                "scope": "not-a-dict",
            },
        )
