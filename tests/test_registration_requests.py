"""Tests for self-service registration requests, admin approval, and PG v10 schema."""
from __future__ import annotations

import http.client
import json
import os
from pathlib import Path
import threading
from types import SimpleNamespace
import unittest
from unittest.mock import patch
from http.server import ThreadingHTTPServer

import psycopg
import pytest

from evolvmem.company_sso import CompanyAuth
from evolvmem.experience_v2.control.pg_console_store import PgConsoleStore, PgControlConfig
from evolvmem.knowledge_console import ConsoleError
from evolvmem.product_policy import ProductPolicy
from evolvmem.web_auth import AuthSettings
from evolvmem.web_server import make_handler
from evolvmem.web_v2.api_registration_requests import (
    approve_registration_request,
    list_admin_registration_requests,
    read_applicant_registration_state,
    reject_registration_request,
    submit_applicant_registration_request,
)
from evolvmem.web_v2.common import V2ApiError
from tests.stage1.pg_stage1_harness import (
    TEST_PG_HOST,
    TEST_PG_PORT,
    create_isolated_control_db,
    drop_isolated_db,
    superuser_password,
)
from tests.test_company_sso import CentralHandler, ORIGIN


@pytest.fixture
def pg_v10(tmp_path):
    env = create_isolated_control_db(tmp_path, up_to_version=10)
    try:
        store = PgConsoleStore(PgControlConfig.from_file(env.config_file))
        store.bootstrap("jiangli", "ou_admin", "管理员", str(tmp_path / "owner"), {})
        yield env, store
    finally:
        drop_isolated_db(env.database, (env.owner_role, env.coordinator_role, env.reader_role))


def test_pg_v10_registration_requests_lifecycle_and_rls(pg_v10):
    env, store = pg_v10
    with psycopg.connect(
        host=TEST_PG_HOST,
        port=TEST_PG_PORT,
        dbname=env.database,
        user="postgres",
        password=superuser_password(),
        sslmode="disable",
    ) as conn:
        with conn.cursor() as cur:
            cur.execute("SELECT version FROM em_control.schema_migrations ORDER BY version")
            assert [int(r[0]) for r in cur.fetchall()] == list(range(1, 11))

    # Reader has zero direct table privileges
    with pytest.raises(Exception):
        store.query("SELECT * FROM em_control.registration_requests")

    # Reader cannot mutate registration_requests
    with pytest.raises(Exception):
        store.query(
            "SELECT * FROM em_control.submit_registration_request(%s,%s,%s,%s,%s,%s)",
            ("jiangli", "ou_colleague", "张三", "zhangsan", "test", "数智部"),
        )

    # Already registered owner cannot submit a registration request
    with pytest.raises(ConsoleError) as exc_reg:
        store.submit_registration_request("jiangli", "ou_admin", "管理员", requested_user_id="jiangli")
    assert exc_reg.value.code == "already_registered" and exc_reg.value.status == 409

    # Submit new request
    row = store.submit_registration_request(
        "jiangli",
        "ou_colleague",
        "张三",
        requested_user_id="zhangsan",
        reason="需要查经验",
        department="数智部",
    )
    assert row["status"] == "pending"
    assert row["requested_user_id"] == "zhangsan"
    assert row["department"] == "数智部"

    got = store.get_registration_request("jiangli", "ou_colleague")
    assert got is not None and got["display_name"] == "张三"

    all_rows = store.list_registration_requests("jiangli")
    assert len(all_rows) == 1 and all_rows[0]["open_id"] == "ou_colleague"

    # Reject then resubmit
    rej = store.resolve_registration_request(
        "jiangli", "jiangli", "ou_colleague",
        decision="rejected", approved_user_id="", review_note="换一个ID",
    )
    assert rej["status"] == "rejected" and rej["review_note"] == "换一个ID"

    with pytest.raises(ConsoleError) as exc_dup:
        store.resolve_registration_request(
            "jiangli", "jiangli", "ou_colleague",
            decision="approved", approved_user_id="zhangsan", review_note="",
        )
    assert exc_dup.value.code == "registration_request_already_resolved"

    resub = store.submit_registration_request(
        "jiangli",
        "ou_colleague",
        "张三",
        requested_user_id="zhang_san",
        reason="已换ID",
        department="数智部",
    )
    assert resub["status"] == "pending" and resub["requested_user_id"] == "zhang_san" and resub["review_note"] == ""

    # Approve via official console flow + resolve
    store.observe_login("jiangli", "ou_colleague", "张三")
    store.upsert_user("jiangli", "jiangli", "zhang_san", display_name="张三", open_id="ou_colleague", enabled=True, revision=None, create=True)
    app = store.resolve_registration_request(
        "jiangli", "jiangli", "ou_colleague",
        decision="approved", approved_user_id="zhang_san", review_note="",
    )
    assert app["status"] == "approved" and app["approved_user_id"] == "zhang_san"

    # Direct table query by coordinator must fail (SECURITY DEFINER RPC only)
    with pytest.raises(Exception):
        store.mutate("SELECT * FROM em_control.registration_requests")


def test_registration_service_submit_approve_reject(pg_v10, monkeypatch, tmp_path):
    _env, store = pg_v10

    class FakeConsole:
        _expected_owner_id = "jiangli"

        def __init__(self, pg_store):
            self._pg_store = pg_store

        def observe_login(self, open_id, name):
            return self._pg_store.observe_login("jiangli", open_id, name)

        def dispatch(self, method, path, params, session):
            if method == "GET" and path == "/users":
                return 200, "application/json", {"ok": True, "users": self._pg_store.list_users("jiangli")}
            if method == "POST" and path == "/users":
                cur = self._pg_store.upsert_user(
                    "jiangli",
                    "jiangli",
                    params["id"],
                    display_name=params["display_name"],
                    open_id=params.get("open_id"),
                    enabled=bool(params.get("enabled", True)),
                    revision=None,
                    create=True,
                )
                return 201, "application/json", {"ok": True, "user": cur}
            if method == "GET" and path == "/grants":
                return 200, "application/json", {"ok": True, "grants": self._pg_store.list_grants("jiangli")}
            if method == "POST" and path == "/grants":
                return 200, "application/json", self._pg_store.set_grant(
                    "jiangli",
                    "jiangli",
                    viewer_id=params["viewer_id"],
                    owner_id=params["owner_id"],
                    history_read=bool(params["history_read"]),
                    experience_read=bool(params["experience_read"]),
                    revision=int(params["revision"]),
                )
            raise AssertionError(f"unexpected dispatch {method} {path}")

    console = FakeConsole(store)
    monkeypatch.setenv("EVOLVMEM_DISABLE_REG_NOTIFY", "1")
    monkeypatch.setenv("EVOLVMEM_FEISHU_DIRECTORY_DB", str(tmp_path / "missing-auth.db"))

    state = read_applicant_registration_state(console, "ou_wangwu", "Wang Wu")
    assert state["eligible"] is True
    assert state["suggested_user_id"] == "wang_wu"
    assert state["request"] is None

    # Cannot steal existing ID
    with pytest.raises(V2ApiError) as exc_taken:
        submit_applicant_registration_request(
            console, "ou_wangwu", "Wang Wu", {"requested_user_id": "jiangli"}, notify=False,
        )
    assert exc_taken.value.code == "user_id_already_exists"

    res_sub = submit_applicant_registration_request(
        console, "ou_wangwu", "Wang Wu", {"requested_user_id": "wangwu", "reason": "日常研发"}, notify=False,
    )
    assert res_sub["ok"] is True
    assert "open_id" not in res_sub["registration"]["request"]
    assert res_sub["registration"]["request"]["status"] == "pending"

    listed = list_admin_registration_requests(console)
    assert listed["pending_count"] == 1
    assert listed["items"][0]["open_id"] == "ou_wangwu"

    # Non-admin cannot approve or reject
    with pytest.raises(V2ApiError):
        approve_registration_request(console, {}, {"id": "guest", "is_admin": False}, "jiangli", {"open_id": "ou_wangwu"}, notify=False)
    with pytest.raises(V2ApiError):
        reject_registration_request(console, {"id": "guest", "is_admin": False}, {"open_id": "ou_wangwu"})

    with patch("evolvmem.web_v2.api_registration_requests.ensure_user_history_db", return_value={"ok": True, "user_id": "wangwu", "db_name": "evolvmem_history_wangwu", "created_db": True, "registered_mapping": True}) as mock_db:
        approved = approve_registration_request(
            console,
            {"open_id": "ou_admin"},
            {"id": "jiangli", "is_admin": True},
            "jiangli",
            {"open_id": "ou_wangwu", "user_id": "wangwu", "grant_admin_read": True},
            notify=False,
        )
    mock_db.assert_called_once()
    assert approved["ok"] is True
    assert approved["user"]["id"] == "wangwu"
    assert approved["request"]["status"] == "approved"
    assert approved["admin_grant"]["grant"]["history_read"] is True
    assert store.actor_by_open_id("jiangli", "ou_wangwu")["enabled"] is True


def test_http_handler_registration_roundtrip(tmp_path):
    central = ThreadingHTTPServer(("127.0.0.1", 0), CentralHandler)
    central.daemon_threads = True
    t = threading.Thread(target=central.serve_forever, daemon=True)
    t.start()
    try:
        central.state = dict(status=200, identity="ou_pending_emp", role="viewer", calls=[])
        (tmp_path / "web_auth.json").write_text(json.dumps(dict(
            app_id="cli_aaa39bd67b7c9ceb", app_secret="test-only",
            owner_open_id="ou_owner", redirect_uri=ORIGIN + "/auth/feishu/callback",
        )))

        class _Store:
            def __init__(self):
                self.users = {}
                self.reqs = {}

            def registry_ready(self, *_):
                return True

            def actor_by_open_id(self, _, oid):
                return self.users.get(oid)

            def get_registration_request(self, _, oid):
                return self.reqs.get(oid)

            def list_users(self, _):
                return [{"id": "jiangli", "open_id": "ou_owner"}]

            def submit_registration_request(self, _, oid, name, *, requested_user_id="", reason="", department=""):
                row = {
                    "open_id": oid, "display_name": name, "requested_user_id": requested_user_id,
                    "reason": reason, "department": department, "status": "pending",
                    "approved_user_id": "", "reviewed_by": "", "review_note": "",
                    "created_at": "2026-12-03T09:00:00+00:00", "updated_at": "2026-12-03T09:00:00+00:00",
                    "reviewed_at": "",
                }
                self.reqs[oid] = row
                return row

        pg_store = _Store()
        console = SimpleNamespace(
            pg_mode=True,
            _expected_owner_id="jiangli",
            _pg_store=pg_store,
            registry_ready=lambda: True,
            login_allowed=lambda *_: True,
        )
        sess_store = SimpleNamespace(initialize=lambda: None, prune=lambda: None, get=lambda *_: None)

        with (
            patch.dict(os.environ, {"EVOLVMEM_COMPANY_SSO": "1", "EVOLVMEM_COMPANY_SSO_PUBLIC_ORIGIN": "http://192.168.1.135:9600", "EVOLVMEM_CONTROL_BACKEND": "postgres", "EVOLVMEM_DISABLE_REG_NOTIFY": "1", "EVOLVMEM_FEISHU_DIRECTORY_DB": str(tmp_path / "missing-auth.db")}),
            patch("evolvmem.product_policy.load_policy", return_value=ProductPolicy(console_enabled=True, legacy_web_enabled=False, ai_processing_enabled=False)),
            patch("evolvmem.console_access.configured_console", return_value=console),
            patch("evolvmem.console_access.configured_session_store", return_value=sess_store),
            patch("evolvmem.manual_experience_search.configured_search", return_value=None),
            patch("evolvmem.company_sso._CENTRAL_ORIGIN", f"http://127.0.0.1:{central.server_port}"),
        ):
            service = SimpleNamespace(config=SimpleNamespace(data_dir=tmp_path), store=object(), legacy_facade=lambda: object())
            srv = ThreadingHTTPServer(("127.0.0.1", 0), make_handler(service))
            srv.daemon_threads = True
            wt = threading.Thread(target=srv.serve_forever, daemon=True)
            wt.start()
            try:
                def call(method, path, body=None, headers=()):
                    c = http.client.HTTPConnection("127.0.0.1", srv.server_port, timeout=6)
                    c.putrequest(method, path, skip_host=True)
                    c.putheader("Host", "192.168.1.135:9377")
                    c.putheader("Cookie", "ops_session=test-parent")
                    raw = b""
                    if body is not None:
                        raw = json.dumps(body).encode("utf-8")
                        c.putheader("Content-Type", "application/json")
                        c.putheader("Content-Length", str(len(raw)))
                    for k, v in headers:
                        c.putheader(k, v)
                    c.endheaders(raw if body is not None else None)
                    resp = c.getresponse()
                    out = resp.status, json.loads(resp.read().decode("utf-8"))
                    c.close()
                    return out

                st, me = call("GET", "/api/auth/me")
                assert st == 200 and me["native_status"] == "pending"
                assert me["registration"]["eligible"] is True
                assert me["registration"]["request"] is None
                assert "ou_pending_emp" not in json.dumps(me)
                csrf = me["csrf_token"]

                # CSRF + Origin required
                st_bad, _ = call("POST", "/auth/registration-request", {"requested_user_id": "new_emp"})
                assert st_bad == 403

                # Valid submission
                st_ok, res = call(
                    "POST",
                    "/auth/registration-request",
                    {"requested_user_id": "new_emp", "reason": "申请接入"},
                    headers=[("Origin", ORIGIN), ("X-CSRF-Token", csrf)],
                )
                assert st_ok == 200 and res["ok"] is True
                assert res["registration"]["request"]["status"] == "pending"
                assert "ou_pending_emp" not in json.dumps(res)

                # Subsequent /auth/ops/status reflects pending request
                st2, me2 = call("GET", "/auth/ops/status")
                assert st2 == 200 and me2["registration"]["request"]["requested_user_id"] == "new_emp"

                # Business APIs stay blocked
                st_b, err_b = call("GET", "/api/console-v2/overview")
                assert st_b == 403 and err_b["error"] == "account_pending"
            finally:
                srv.shutdown()
                srv.server_close()
    finally:
        central.shutdown()
        central.server_close()
