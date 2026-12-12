"""Unit tests for L0/L1/L2 three-layer progressive disclosure and mcp_expand recall analytics."""
from __future__ import annotations

from contextlib import contextmanager, nullcontext
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
import uuid

import pytest

from tests.library_host.support import platform_shim

platform_shim()

from evolvmem.experience_v2 import changes_sync, delivery, mcp_tools
from evolvmem.history_pg import continuity_store
from evolvmem.web_v2 import api_recall_analytics as analytics


class _FakePool:
    def __init__(self, conn):
        self._conn = conn

    @contextmanager
    def connection(self, dbname, role_kind="reader", statement_timeout_ms=None):
        yield self._conn


class _FakeConfig:
    def resolve_user_history_db(self, user_id: str) -> str:
        return f"hist_{user_id}"


def test_context_session_start_l0_returns_single_pointer_without_full_context(monkeypatch):
    executed_sql: list[str] = []
    ws_row = {
        "id": "ws-123",
        "project": "evolvmem",
        "checkpoint_revision": 9,
        "current_context_id": 42,
        "effective_id": 42,
        "checkpoint_source": "formal",
        "focused": True,
        "workspace_fingerprint": "local",
        "title": "完成召回三层披露改造与本地验证\n补充多余行",
    }

    class _Conn:
        row_factory = None

        def execute(self, sql, params=None):
            executed_sql.append(" ".join(sql.split()))
            if "SELECT COALESCE(MAX(id), 0)" in sql:
                return SimpleNamespace(fetchone=lambda: {"rev": 77})
            if "FROM em_runtime.continuity_workstreams w" in sql:
                assert "layer='l2'" not in sql and "AS detail" not in sql
                assert "AS title" in sql
                return SimpleNamespace(fetchall=lambda: [ws_row])
            if "FROM em_runtime.context_layers" in sql:
                raise AssertionError("L0 should use only the short title from the selected pointer")
            if "FROM em_runtime.context_items ci" in sql:
                raise AssertionError("L0 disclosure must not fetch historical context_items rows")
            return SimpleNamespace(fetchone=lambda: None, fetchall=lambda: [])

    store = continuity_store.PgContinuityStore(_FakeConfig(), pool=_FakePool(_Conn()))
    monkeypatch.setattr(store, "_resolve_canonical_project", lambda conn, **kw: ("evolvmem", ["evolvmem"]))

    res = store.context_session_start("jiangli", {
        "project": "evolvmem",
        "workspace_path": "d:/Antigravity/Evolvmem",
        "device_id": "dev-1",
        "disclosure": "l0",
        "max_chars": 600,
    })
    assert res["disclosure"] == "l0"
    assert res["selected_ids"] == [42]
    assert res["workstream_id"] == "ws-123"
    assert res["checkpoint_revision"] == 9
    assert res["block"].startswith("当前断点：ws-123 (rev=9) 完成召回三层披露改造与本地验证")
    assert "continuity_resume" in res["block"]
    assert not any("FROM em_runtime.context_items ci" in s and "continuity_workstreams w" not in s for s in executed_sql)


def test_context_session_start_l0_without_workstream_and_legacy_fallback(monkeypatch):
    executed_sql: list[str] = []
    ctx_rows = [{"id": 100, "project": "evolvmem", "body": "遗留上下文条目"}]

    class _Conn:
        row_factory = None

        def execute(self, sql, params=None):
            executed_sql.append(" ".join(sql.split()))
            if "SELECT COALESCE(MAX(id), 0)" in sql:
                return SimpleNamespace(fetchone=lambda: {"rev": 12})
            if "FROM em_runtime.continuity_workstreams w" in sql:
                return SimpleNamespace(fetchall=lambda: [])
            if "FROM em_runtime.context_items ci" in sql:
                return SimpleNamespace(fetchall=lambda: list(ctx_rows))
            return SimpleNamespace(fetchone=lambda: None, fetchall=lambda: [])

    store = continuity_store.PgContinuityStore(_FakeConfig(), pool=_FakePool(_Conn()))
    monkeypatch.setattr(store, "_resolve_canonical_project", lambda conn, **kw: ("evolvmem", ["evolvmem"]))

    l0_res = store.context_session_start("jiangli", {"project": "evolvmem", "disclosure": "l0"})
    assert l0_res["disclosure"] == "l0"
    assert l0_res["continuation_code"] == "no_active_workstream"
    assert l0_res["block"] == "当前项目：evolvmem（暂无活跃断点；查历史决策请调 context_search 或 history_search）"

    legacy_res = store.context_session_start("jiangli", {"project": "evolvmem"})
    assert "disclosure" not in legacy_res
    assert legacy_res["selected_ids"] == [100]
    assert any("FROM em_runtime.context_items ci" in s for s in executed_sql)


def test_experience_catalog_summary_reads_counts_without_impressions():
    calls: list[tuple[str, tuple]] = []

    class _Conn:
        def execute(self, sql, params=None):
            calls.append((sql, tuple(params or ())))
            if "pinned = TRUE" in sql:
                return SimpleNamespace(fetchall=lambda: [])
            if "retrieval_impressions" in sql:
                raise AssertionError("catalog summary must not touch retrieval_impressions")
            return SimpleNamespace(fetchall=lambda: [
                ("业务经验", 180, 3, 2),
                ("前端经验", 36, 1, 1),
            ])

    out = changes_sync.experience_catalog_summary(_Conn(), owner_ids=["jiangli", "jiangli"], project="evolvmem")
    assert out == {
        "total": 216,
        "by_category": {"业务经验": 180, "前端经验": 36},
        "habit_count": 4,
        "project_count": 3,
        "pinned_rules": [],
    }
    assert calls[0][1] == ("evolvmem", "evolvmem", ["jiangli"])


def test_get_pg_experiences_by_ids_records_mcp_expand_and_preserves_order():
    inserted: list[tuple] = []
    committed = False

    class _FakeCursor:
        description = [
            SimpleNamespace(name=n)
            for n in ("id", "owner_id", "category", "kind", "origin", "problem", "solution",
                      "reusable_experience", "scope", "evidence", "occurrence_count")
        ]

        def fetchall(self):
            return [
                ("exp-2", "team", "业务经验", "procedure", "legacy", "问题2", "解法2", "规则2", {"project": "other"}, [], 2),
                ("exp-1", "jiangli", "前端经验", "habit", "manual", "问题1", "解法1", "规则1", {}, [], 5),
                ("exp-1", "team", "前端经验", "habit", "manual", "问题1-共享", "解法1-共享", "规则1-共享", {}, [], 1),
            ]

    class _Conn:
        def execute(self, sql, params=None):
            if "FROM experience_notes n" in sql:
                return _FakeCursor()
            if "INSERT INTO retrieval_impressions" in sql:
                inserted.append(tuple(params))
            return SimpleNamespace(fetchall=lambda: [])

        def commit(self):
            nonlocal committed
            committed = True

    out = changes_sync.get_pg_experiences_by_ids(
        _Conn(),
        owner_id="jiangli",
        ids=["exp-1", "exp-missing", "exp-2", "exp-1"],
        session_id="sess-expand-1",
        project="evolvmem",
        agent_client="antigravity",
        model="gemini-4",
        authorized_owner_ids=["jiangli", "team"],
    )
    assert committed is True
    assert [r["id"] for r in out["results"]] == ["exp-1", "exp-2"]
    assert out["results"][0]["owner_id"] == "jiangli"  # prefers own copy over shared copy
    assert out["results"][0]["match_reason"] == "按需展开 (L2)"
    assert out["results"][0]["match_types"] == ["expand"]
    assert out["missing_ids"] == ["exp-missing"]
    assert out["channel"] == "mcp_expand"
    assert len(inserted) == 2
    assert inserted[0][3] == "mcp_expand"
    assert inserted[0][4] == 1
    assert inserted[1][3] == "mcp_expand"
    assert inserted[1][4] == 2


def test_experience_get_validation_and_delivery_confirm_up_to_five():
    assert mcp_tools.valid_experience_get_args({"ids": ["exp-1"], "session_id": "s1"}) is True
    assert mcp_tools.valid_experience_get_args({
        "ids": ["a", "b", "c", "d", "e"],
        "session_id": "s1",
        "delivery_ids": [str(uuid.uuid4()) for _ in range(5)],
    }) is True
    assert mcp_tools.valid_experience_get_args({"ids": [], "session_id": "s1"}) is False
    assert mcp_tools.valid_experience_get_args({"ids": ["a", "b", "c", "d", "e", "f"], "session_id": "s1"}) is False
    assert mcp_tools.valid_experience_get_args({"ids": ["a"], "session_id": "s1", "delivery_ids": ["not-uuid"]}) is False
    assert mcp_tools.valid_experience_get_args({"ids": ["a"], "session_id": ""}) is False

    ids_5 = [str(uuid.uuid4()) for _ in range(5)]
    updates: list[tuple] = []

    class _Conn:
        @contextmanager
        def transaction(self):
            yield

        def execute(self, sql, params=None):
            if "SELECT delivery_id FROM retrieval_impressions" in sql:
                assert params[2] == "mcp_expand"
                return SimpleNamespace(fetchall=lambda: [(x,) for x in ids_5])
            if "UPDATE retrieval_impressions" in sql:
                updates.append(tuple(params))
            return SimpleNamespace(fetchall=lambda: [])

    res = delivery.confirm(
        _Conn(),
        "jiangli",
        {
            "session_id": "s1",
            "surface": "mcp_expand",
            "delivery_ids": ids_5,
            "emitted_at": "2026-12-07T02:10:00+08:00",
        },
        transport=True,
    )
    assert res == {"confirmed": 5}
    assert updates[0][1] == "mcp_response_sent"

    with pytest.raises(ValueError, match="invalid_delivery_receipt"):
        delivery.confirm(
            _Conn(),
            "jiangli",
            {
                "session_id": "s1",
                "surface": "prompt-submit",
                "delivery_ids": ids_5[:1],
                "emitted_at": "2026-12-07T02:10:00+08:00",
            },
            transport=True,
        )


def test_recall_analytics_includes_mcp_expand_channel(monkeypatch):
    now = datetime.now(timezone.utc)
    rows = [
        {
            "id": 102, "owner_id": "jiangli", "recipient_id": "jiangli", "session_id": "s-3layer",
            "project": "evolvmem", "delivery_state": "delivered", "created_at": now,
            "delivered_at": now + timedelta(milliseconds=30), "delivery_id": "d-2",
            "delivery_evidence": "mcp_response_sent", "agent_client": "antigravity", "model": "gemini-4",
            "channel": "mcp_expand", "rank": 1, "score": 1.0, "match_types": ["expand"],
            "note_id": "manual-fc12", "has_note": True, "category": "前端经验", "kind": "habit",
            "problem": "高密度明细禁用侧边抽屉", "solution": "改用全宽下钻",
            "reusable_experience": "全宽下钻展示", "check_status": "reported",
            "usage_result": {"adoption": "used", "outcome": "success", "reason": "agent_explicit_report", "evidence": []},
        },
        {
            "id": 101, "owner_id": "jiangli", "recipient_id": "jiangli", "session_id": "s-3layer",
            "project": "evolvmem", "delivery_state": "delivered", "created_at": now,
            "delivered_at": now + timedelta(milliseconds=20), "delivery_id": "d-1",
            "delivery_evidence": "hook_output_written", "agent_client": "antigravity", "model": "gemini-4",
            "channel": "prompt-submit", "rank": 1, "score": 0.85, "match_types": ["vector"],
            "note_id": "manual-fc12", "has_note": True, "category": "前端经验", "kind": "habit",
            "problem": "高密度明细禁用侧边抽屉", "solution": "改用全宽下钻",
            "reusable_experience": "全宽下钻展示", "check_status": "awaiting_analysis",
            "usage_result": None,
        },
    ]

    cur = SimpleNamespace(
        execute=lambda sql, args: None,
        fetchmany=lambda size: [dict(r) for r in rows] if not getattr(cur, "_done", False) and not setattr(cur, "_done", True) else [],
    )

    def _open_exp(**kw):
        cur._done = False
        return nullcontext((None, SimpleNamespace(cursor=lambda **k: nullcontext(cur))))

    monkeypatch.setattr(analytics, "open_exp_pg", _open_exp)
    monkeypatch.setattr(analytics, "load_pg_history_config", lambda: SimpleNamespace(
        resolve_user_history_db=lambda r: r,
        connect=lambda *a, **k: nullcontext(SimpleNamespace(execute=lambda *a, **k: SimpleNamespace(fetchall=lambda: []))),
    ))
    console = SimpleNamespace(dispatch=lambda *a: (
        200, None, {"current_user": {"id": "jiangli"}, "libraries": [{"id": "jiangli", "can_read_history": True, "can_read_experience": True}]}
    ))

    all_res = analytics.get_recall_analytics(console, None, {"days": "7"})
    assert "mcp_expand" in all_res["filter_options"]["channels"]
    by_ch = {r["key"]: r for r in all_res["by_channel"]}
    assert by_ch["mcp_expand"]["delivered_total"] == 1
    assert by_ch["mcp_expand"]["helpful_total"] == 1
    assert by_ch["prompt-submit"]["delivered_total"] == 1

    filtered = analytics.get_recall_analytics(console, None, {"days": "7", "channel": "mcp_expand"})
    assert filtered["funnel"]["delivered_total"] == 1
    assert [t["id"] for t in filtered["traces"]["items"]] == [102]


def test_unified_mcp_host_exposes_experience_get_and_session_catalog(monkeypatch, tmp_path):
    import json
    import threading
    from evolvmem.history_pg import unified_mcp_host as umh
    from evolvmem.library_foundation import RequestIdentity

    host = object.__new__(umh.UnifiedMcpHost)
    host.owner_id = "jiangli"
    host.tokens = {}
    host.request_timeout_seconds = 3.0
    host.allow_sleep_probe = False
    host._lock = threading.Lock()
    host._session_clients = {}
    host._principal_to_user = {}
    host._cred_meta = {}
    host.experience_config_path = ""
    host.control_store = object()
    host.continuity = SimpleNamespace(
        dispatch=lambda uid, name, args, statement_timeout_ms=None: {
            "project": "evolvmem",
            "block": "当前断点：ws-1 (rev=1)",
            "selected_ids": [],
            "used_chars": 16,
            "disclosure": "l0",
        }
    )

    prepared: list[tuple[str, str, list, str]] = []
    sent_paths: list[object] = []

    class _FakeDelivery:
        def prepare(self, recipient, session, items, *, surface="mcp"):
            p = tmp_path / f"{uuid.uuid4().hex}.pending"
            p.write_text("{}", encoding="utf-8")
            prepared.append((recipient, session, items, surface))
            return p

        def sent(self, path):
            sent_paths.append(path)

    host.delivery = _FakeDelivery()
    host._exp_settings = lambda: object()
    host._resolve_user_id = lambda identity, deadline=None: "jiangli"
    host._experience_owners = lambda uid, dl: (["jiangli"], "")
    host._resolve_attribution = lambda uid, identity, **kw: SimpleNamespace(client="antigravity", model="gemini-4")

    spec_names = [s["name"] for s in host._tool_specs()]
    assert "experience_get" in spec_names

    monkeypatch.setattr(
        umh.exp_v2_mcp,
        "call_pg_experience_catalog",
        lambda **kw: {"total": 399, "by_category": {"前端经验": 36}, "habit_count": 4, "project_count": 2},
    )
    monkeypatch.setattr(
        umh.exp_v2_mcp,
        "call_pg_experience_get",
        lambda args, **kw: {
            "results": [{"id": "exp-1", "delivery_id": str(uuid.uuid4()), "solution": "全宽下钻"}],
            "missing_ids": [],
            "used_chars": 60,
            "source": "pg_experience_v2",
            "channel": "mcp_expand",
        },
    )

    ident = RequestIdentity(
        principal_id=str(uuid.uuid4()),
        credential_id=str(uuid.uuid4()),
        device_id=str(uuid.uuid4()),
        credential_epoch=1,
    )

    start_out: list[dict] = []
    host.serve_rpc(
        ident,
        {"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": "context_session_start", "arguments": {"project": "evolvmem", "disclosure": "l0"}}},
        publish=start_out.append,
    )
    start_body = json.loads(start_out[0]["result"]["content"][0]["text"])
    assert start_body["experience_catalog"]["total"] == 399

    get_out: list[dict] = []
    host.serve_rpc(
        ident,
        {"jsonrpc": "2.0", "id": 2, "method": "tools/call", "params": {"name": "experience_get", "arguments": {"ids": ["exp-1"], "session_id": "sess-1"}}},
        publish=get_out.append,
    )
    get_body = json.loads(get_out[0]["result"]["content"][0]["text"])
    assert get_body["count"] == 1
    assert get_body["channel"] == "mcp_expand"
    assert len(prepared) == 1 and prepared[0][3] == "mcp_expand"
    assert len(sent_paths) == 1

