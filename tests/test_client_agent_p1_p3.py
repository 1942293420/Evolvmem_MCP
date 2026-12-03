"""Integration tests for P1 LAN HTTPS, multi-platform releases, P2 migration flags, and P3 Feishu alerting."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
import hashlib
import http.client
import io
import json
from pathlib import Path
import shutil
import ssl
import subprocess
import threading
from types import SimpleNamespace
from urllib.parse import urlparse
import zipfile

import pytest

from evolvmem import lan_server
from evolvmem.client_alerts import evaluate_fleet_alerts
from evolvmem.client_fleet import get_effective_policy, record_heartbeat, upsert_policy
from evolvmem.client_release import resolve_client_manifest, verify_release_manifest
from evolvmem.experience_v2.control.pg_console_store import PgConsoleStore, PgControlConfig
from evolvmem.library_foundation import RequestIdentity
from evolvmem.web_v2 import http_router
from scripts.release_windows_client import CLIENT_FILES, cmd_keygen, cmd_publish, cmd_sign
from tests.stage1.pg_stage1_harness import create_isolated_control_db, drop_isolated_db

REPO_ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture
def pg_v9(tmp_path):
    env = create_isolated_control_db(tmp_path, up_to_version=9)
    try:
        store = PgConsoleStore(PgControlConfig.from_file(env.config_file))
        yield env, store
    finally:
        drop_isolated_db(env.database, (env.owner_role, env.coordinator_role, env.reader_role))


def _stage_all(tmp_path: Path):
    src = tmp_path / "src"
    for _name, rel in CLIENT_FILES:
        dst = src / rel
        dst.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(REPO_ROOT / rel, dst)

    abin = tmp_path / "bins"
    for plat, files in (
        ("windows-amd64", ("evolvmem-bootstrap.exe", "evolvmem-agent.exe", "evolvmem-tray.exe")),
        ("linux-amd64", ("evolvmem-bootstrap", "evolvmem-agent")),
        ("darwin-arm64", ("evolvmem-bootstrap", "evolvmem-agent")),
        ("darwin-amd64", ("evolvmem-bootstrap", "evolvmem-agent")),
    ):
        d = abin / plat
        d.mkdir(parents=True)
        for fn in files:
            (d / fn).write_bytes(f"binary-{plat}-{fn}-payload".encode("utf-8"))
    return src, abin


def _make_tls_certs(tmp_path: Path) -> tuple[Path, Path, Path]:
    ca_key = tmp_path / "ca.key"
    ca_crt = tmp_path / "ca.crt"
    srv_key = tmp_path / "srv.key"
    srv_csr = tmp_path / "srv.csr"
    srv_crt = tmp_path / "srv.crt"
    ext = tmp_path / "ext.cnf"
    ext.write_text(
        "basicConstraints=CA:FALSE\nkeyUsage=critical,digitalSignature,keyEncipherment\n"
        "extendedKeyUsage=serverAuth\nsubjectAltName=IP:127.0.0.1,DNS:localhost\n",
        encoding="utf-8",
    )
    subprocess.run(["openssl", "ecparam", "-name", "prime256v1", "-genkey", "-noout", "-out", str(ca_key)], check=True)
    subprocess.run(
        ["openssl", "req", "-x509", "-new", "-nodes", "-key", str(ca_key), "-sha256", "-days", "30",
         "-subj", "/CN=TestLANCA", "-out", str(ca_crt)],
        check=True,
    )
    subprocess.run(["openssl", "ecparam", "-name", "prime256v1", "-genkey", "-noout", "-out", str(srv_key)], check=True)
    subprocess.run(["openssl", "req", "-new", "-key", str(srv_key), "-subj", "/CN=127.0.0.1", "-out", str(srv_csr)], check=True)
    subprocess.run(
        ["openssl", "x509", "-req", "-in", str(srv_csr), "-CA", str(ca_crt), "-CAkey", str(ca_key),
         "-CAcreateserial", "-out", str(srv_crt), "-days", "30", "-sha256", "-extfile", str(ext)],
        check=True,
    )
    return ca_crt, srv_crt, srv_key


class _Host:
    def __init__(self, store):
        self.control_store = store
        self.identity = RequestIdentity(
            "00000000-0000-0000-0000-000000000020",
            "00000000-0000-0000-0000-000000000021",
            "00000000-0000-0000-0000-000000000022",
            1,
        )

    def authenticate(self, tok):
        return self.identity if tok == "tok-tls" else None

    def client_identity_meta(self, ident):
        return "xuan", "xuan-pc", ident.principal_id

    def serve_rpc(self, ident, req, *, publish):
        publish({"jsonrpc": "2.0", "id": req["id"], "result": {"tls_ok": True}})


def test_multi_platform_sign_publish_and_https_delivery(tmp_path: Path, pg_v9, monkeypatch):
    pub = cmd_keygen(tmp_path / "keys")
    monkeypatch.setenv("EVOLVMEM_CLIENT_TRUSTED_PUBKEYS_JSON", json.dumps({pub["key_id"]: pub["public_key_b64"]}))
    rel_base = tmp_path / "rel"
    monkeypatch.setenv("EVOLVMEM_CLIENT_RELEASES_DIR", str(rel_base))

    src, abin = _stage_all(tmp_path)
    sdir = tmp_path / "signed"
    res = cmd_sign(
        source_dir=src,
        version="2.0.0-agent.test",
        key_path=tmp_path / "keys/evolvmem-client-ed25519.key",
        out_dir=sdir,
        git_commit="abc12345",
        agent_bin_dir=abin,
    )
    assert sorted(res["platforms"]) == ["darwin-amd64", "darwin-arm64", "linux-amd64", "windows-amd64"]

    # Publish to canary (with migration) and early (idempotent overwrite check)
    cmd_publish(signed_dir=sdir, channel="canary", rollout=100, agent_migration=True, local_base=rel_base)
    cmd_publish(signed_dir=sdir, channel="early", rollout=100, agent_migration=False, local_base=rel_base)

    m_canary = resolve_client_manifest(user_id="xuan", device_id="xuan-pc", channel="canary")
    m_early = resolve_client_manifest(user_id="xuan", device_id="xuan-pc", channel="early")
    assert m_canary["agent_migration"]["enabled"] is True
    assert m_early["agent_migration"]["enabled"] is False
    assert "evolvmem-agent.exe" in m_canary["agent_files"]
    assert "linux-amd64" in m_canary["platforms"]

    ca_crt, srv_crt, srv_key = _make_tls_certs(tmp_path)
    _env, store = pg_v9
    srv = lan_server.make_http_server(
        None, host="127.0.0.1", port=0, library_host=_Host(store), tls_cert_file=srv_crt, tls_key_file=srv_key
    )
    th = threading.Thread(target=srv.serve_forever, daemon=True)
    th.start()
    try:
        port = srv.server_address[1]
        ctx = ssl.create_default_context(cafile=str(ca_crt))
        conn = http.client.HTTPSConnection("127.0.0.1", port, context=ctx, timeout=5)
        conn.request("GET", "/agent/releases/2.0.0-agent.test/agent-linux-amd64.tar.gz", headers={"Authorization": "Bearer tok-tls"})
        resp = conn.getresponse()
        body = resp.read()
        conn.close()
        assert resp.status == 200 and body == (sdir / "agent-linux-amd64.tar.gz").read_bytes()

        # Verify ZIP contains agent binaries signed in manifest
        with zipfile.ZipFile(io.BytesIO((sdir / "windows.zip").read_bytes()), "r") as zf:
            raw_agent = zf.read("evolvmem-windows-client/agent/evolvmem-agent.exe")
        assert hashlib.sha256(raw_agent).hexdigest() == m_canary["agent_files"]["evolvmem-agent.exe"]["sha256"]

        # Verify manifest check verifies platform key cleanly
        doc = json.loads((sdir / "release-manifest.json").read_bytes().decode("utf-8"))
        verify_release_manifest(doc, artifact_key="darwin-arm64", artifact_bytes=(sdir / "agent-darwin-arm64.tar.gz").read_bytes())
    finally:
        srv.shutdown()
        th.join(3)
        srv.server_close()


def test_feishu_alerts_dedup_and_sec5_policy_masking(tmp_path: Path, pg_v9):
    _env, store = pg_v9

    class _Console:
        def __init__(self):
            self._pg_store = store

        def dispatch(self, method, path, params, session):
            return 200, "application/json", {"current_user": {"id": "admin", "is_admin": True}, "libraries": [{"id": "admin"}]}

    class _Handler:
        def __init__(self, method: str, payload: dict | None = None):
            self.command = method
            self._payload = payload
            self.status = 0
            self.headers: dict[str, str] = {}
            self.wfile = io.BytesIO()

        def send_response(self, status):
            self.status = status

        def send_header(self, k, v):
            self.headers[k] = v

        def end_headers(self):
            pass

        def _send_json(self, obj, status):
            self.status = status
            self.wfile.write(json.dumps(obj).encode("utf-8"))

        def _read_body(self):
            return self._payload, False

    auth = SimpleNamespace(enabled=True, session=lambda _h: "admin", _valid_csrf=lambda _h, _s: True)
    console = _Console()

    def call(method: str, path: str, payload: dict | None = None):
        h = _Handler(method, payload)
        http_router.handle_web_v2_request(
            h, parsed=urlparse(path), policy=SimpleNamespace(console_enabled=True),
            auth=auth, auth_lock=threading.RLock(), ensure_control_plane_ready=lambda: console,
        )
        return h.status, json.loads(h.wfile.getvalue())

    st, _ = call("POST", "/api/console-v2/client-fleet/policy", {
        "scope_type": "global",
        "scope_id": "*",
        "collectors": ["codex", "dsh", "kimi"],
        "features": {
            "upload_rate_limit_kbps": 512,
            "large_file_idle_only": True,
            "upload_window_start": "09:00",
            "upload_window_end": "22:00",
            "title_sync_enabled": False,
            "experience_recall_enabled": True,
            "prefer_https": True,
            "feishu_alerts_enabled": True,
            "feishu_alert_webhook_url": "https://open.feishu.cn/open-apis/bot/v2/hook/secret-webhook-12345",
        },
    })
    assert st == 200

    st, fleet = call("GET", "/api/console-v2/client-fleet")
    assert st == 200
    gpol = next(p for p in fleet["policies"] if p["scope_type"] == "global")
    assert gpol["collectors"] == ["codex", "dsh", "kimi"]
    assert "feishu_alert_webhook_url" not in gpol["features"]
    assert gpol["features"]["feishu_alert_webhook_configured"] is True

    # Blank webhook on next save preserves existing webhook URL
    st, _ = call("POST", "/api/console-v2/client-fleet/policy", {
        "scope_type": "global",
        "scope_id": "*",
        "collectors": ["codex", "dsh"],
        "features": {"feishu_alerts_enabled": True, "feishu_alert_webhook_url": ""},
    })
    assert st == 200
    raw_pol = get_effective_policy(store, user_id="", device_id="")
    assert raw_pol["features"]["feishu_alert_webhook_url"].endswith("secret-webhook-12345")

    # Test Feishu alert transitions: offline_or_error -> dedup -> recovered
    now = datetime.now(timezone.utc)
    record_heartbeat(store, user_id="xuan", principal_id="px", device_id="dev-x", payload={"version": "2.0.0", "hooks_status": "ok", "pending_failed_versions": 1})
    sent: list[tuple[str, str]] = []
    state_file = tmp_path / "alert-state.json"

    r1 = evaluate_fleet_alerts(store, release_snapshot={}, registered_credentials=[], state_path=state_file, now=now, sender=lambda u, m: sent.append((u, m["content"]["text"])))
    assert r1["sent"] == 1 and "异常告警" in sent[-1][1]

    # Dedup within cooldown
    r2 = evaluate_fleet_alerts(store, release_snapshot={}, registered_credentials=[], state_path=state_file, now=now + timedelta(minutes=5), sender=lambda u, m: sent.append((u, m["content"]["text"])))
    assert r2["sent"] == 0

    # Recovery
    record_heartbeat(store, user_id="xuan", principal_id="px", device_id="dev-x", payload={"version": "2.0.0", "hooks_status": "ok", "pending_failed_versions": 0})
    r3 = evaluate_fleet_alerts(store, release_snapshot={}, registered_credentials=[], state_path=state_file, now=now + timedelta(minutes=6), sender=lambda u, m: sent.append((u, m["content"]["text"])))
    assert r3["sent"] == 1 and "恢复正常" in sent[-1][1]


def test_feishu_dm_alerts_sustained_threshold_and_recovery(pg_v9, tmp_path: Path) -> None:
    _env, store = pg_v9
    upsert_policy(
        store,
        scope_type="global",
        scope_id="*",
        features={
            "feishu_alerts_enabled": True,
            "feishu_alert_mode": "dm",
            "feishu_alert_open_id": "ou_test_owner",
            "feishu_alert_min_unhealthy_seconds": 1800,
            "feishu_alert_cooldown_seconds": 7200,
        }
    )
    real_now = datetime.now(timezone.utc)
    t0 = real_now - timedelta(minutes=45)
    record_heartbeat(
        store,
        user_id="jiangli",
        principal_id="pj",
        device_id="dev-dm-1",
        payload={"version": "2.0.3", "hooks_status": "ok", "pending_failed_versions": 2},
    )
    dms: list[tuple[str, str]] = []
    state_file = tmp_path / "dm-alert-state.json"

    # t0: first observation of error -> starts timer, does not alert yet
    r0 = evaluate_fleet_alerts(
        store, release_snapshot={}, registered_credentials=[], state_path=state_file,
        now=t0, dm_sender=lambda oid, txt: dms.append((oid, txt)),
    )
    assert r0["sent"] == 0 and r0["mode"] == "dm"

    # t0 + 15 min: still < 30 min -> no alert
    r15 = evaluate_fleet_alerts(
        store, release_snapshot={}, registered_credentials=[], state_path=state_file,
        now=t0 + timedelta(minutes=15), dm_sender=lambda oid, txt: dms.append((oid, txt)),
    )
    assert r15["sent"] == 0

    # t0 + 31 min: sustained >= 30 min -> sends DM to ou_test_owner
    r31 = evaluate_fleet_alerts(
        store, release_snapshot={}, registered_credentials=[], state_path=state_file,
        now=t0 + timedelta(minutes=31), dm_sender=lambda oid, txt: dms.append((oid, txt)),
    )
    assert r31["sent"] == 1
    assert dms[-1][0] == "ou_test_owner"
    assert "异常告警" in dms[-1][1] and "持续异常：31 分钟" in dms[-1][1]

    # t0 + 40 min: still within 2h cooldown -> no duplicate DM
    r40 = evaluate_fleet_alerts(
        store, release_snapshot={}, registered_credentials=[], state_path=state_file,
        now=t0 + timedelta(minutes=40), dm_sender=lambda oid, txt: dms.append((oid, txt)),
    )
    assert r40["sent"] == 0

    # real_now + 1s: fresh healthy heartbeat -> sends recovery DM
    record_heartbeat(
        store,
        user_id="jiangli",
        principal_id="pj",
        device_id="dev-dm-1",
        payload={"version": "2.0.3", "hooks_status": "ok", "pending_failed_versions": 0},
    )
    r45 = evaluate_fleet_alerts(
        store, release_snapshot={}, registered_credentials=[], state_path=state_file,
        now=datetime.now(timezone.utc) + timedelta(seconds=1), dm_sender=lambda oid, txt: dms.append((oid, txt)),
    )
    assert r45["sent"] == 1
    assert dms[-1][0] == "ou_test_owner" and "恢复正常" in dms[-1][1]


def test_tray_pe_subsystem_guard(tmp_path: Path) -> None:
    import struct
    from scripts.release_windows_client import _assert_windows_gui_subsystem

    def _make_pe(subsystem: int) -> bytes:
        buf = bytearray(256)
        buf[0:2] = b"MZ"
        struct.pack_into("<I", buf, 0x3C, 0x80)
        buf[0x80:0x84] = b"PE\x00\x00"
        struct.pack_into("<H", buf, 0x80 + 24 + 68, subsystem)
        return bytes(buf)

    tray_path = tmp_path / "evolvmem-tray.exe"
    _assert_windows_gui_subsystem(tray_path, _make_pe(2))
    _assert_windows_gui_subsystem(tray_path, b"non-pe-mock-payload")
    with pytest.raises(ValueError, match="tray_not_windows_gui_subsystem"):
        _assert_windows_gui_subsystem(tray_path, _make_pe(3))
