"""Tests for Ed25519 signed Windows client releases, HTTP fleet APIs, and control-plane policies."""
from __future__ import annotations

import base64
from datetime import datetime, timedelta, timezone
import http.client
import io
import json
from pathlib import Path
import shutil
import threading
from types import SimpleNamespace
from urllib.parse import urlparse
import zipfile

import pytest

from evolvmem import lan_server
from evolvmem.client_fleet import (
    ClientFleetError,
    get_device_override,
    get_effective_policy,
    get_fleet_snapshot,
    record_heartbeat,
    set_device_override,
    upsert_policy,
)
from evolvmem.client_release import (
    ClientReleaseError,
    list_releases_snapshot,
    read_verified_release_zip,
    resolve_client_manifest,
    update_channel,
    verify_release_manifest,
)
from evolvmem.experience_v2.control.pg_console_store import PgConsoleStore, PgControlConfig
from evolvmem.library_foundation import RequestIdentity
from evolvmem.web_v2 import http_router
from evolvmem.windows_client_bundle import build_windows_client_zip
from scripts.release_windows_client import CLIENT_FILES, cmd_keygen, cmd_publish, cmd_sign
from tests.stage1.pg_stage1_harness import (
    TEST_PG_HOST,
    TEST_PG_PORT,
    create_isolated_control_db,
    drop_isolated_db,
    superuser_password,
)

REPO_ROOT = Path(__file__).resolve().parents[1]


def _stage_client_source(dst: Path) -> Path:
    for _name, rel in CLIENT_FILES:
        src = REPO_ROOT / rel
        target = dst / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(src, target)
    return dst


def _b64_flip_byte(b64_text: str, index: int = 0) -> str:
    raw = bytearray(base64.b64decode(b64_text))
    raw[index] ^= 0x01
    return base64.b64encode(bytes(raw)).decode("ascii")


@pytest.fixture
def pg_v9(tmp_path):
    env = create_isolated_control_db(tmp_path, up_to_version=9)
    try:
        store = PgConsoleStore(PgControlConfig.from_file(env.config_file))
        yield env, store
    finally:
        drop_isolated_db(env.database, (env.owner_role, env.coordinator_role, env.reader_role))


def _make_signed_repo(
    tmp_path: Path,
    versions: tuple[str, ...] = ("1.0.0-test.1", "1.0.0-test.2"),
    monkeypatch=None,
):
    key_dir = tmp_path / "keys"
    pub = cmd_keygen(key_dir)
    key_path = key_dir / "evolvmem-client-ed25519.key"
    src_dir = _stage_client_source(tmp_path / "client_src")
    rel_base = tmp_path / "releases_repo"
    signed_dirs: dict[str, Path] = {}
    for idx, ver in enumerate(versions):
        sdir = tmp_path / f"signed_{idx}"
        cmd_sign(
            source_dir=src_dir,
            version=ver,
            key_path=key_path,
            out_dir=sdir,
            git_commit=f"deadbeef{idx}",
        )
        signed_dirs[ver] = sdir
    env = {
        "EVOLVMEM_CLIENT_RELEASES_DIR": str(rel_base),
        "EVOLVMEM_CLIENT_TRUSTED_PUBKEYS_JSON": json.dumps({pub["key_id"]: pub["public_key_b64"]}),
    }
    if monkeypatch is not None:
        for k, v in env.items():
            monkeypatch.setenv(k, v)
    return pub, key_path, src_dir, rel_base, signed_dirs, env


def test_ps1_client_strictly_pure_ascii():
    raw = (REPO_ROOT / "scripts/windows/evolvmem-codex.ps1").read_bytes()
    bad = [i for i, b in enumerate(raw) if b > 127]
    assert bad == [], f"Non-ASCII byte offsets in evolvmem-codex.ps1: {bad[:10]}"


def test_release_sign_verify_publish_and_tamper_rejection(tmp_path: Path, monkeypatch):
    pub, _kp, _src, rel_base, signed_dirs, env = _make_signed_repo(tmp_path, ("1.0.0-test.1",), monkeypatch=monkeypatch)
    sdir = signed_dirs["1.0.0-test.1"]
    cmd_publish(signed_dir=sdir, channel="stable", rollout=100, local_base=rel_base)

    manifest_doc = json.loads((sdir / "release-manifest.json").read_text(encoding="utf-8"))
    zip_bytes = (sdir / "windows.zip").read_bytes()
    payload = verify_release_manifest(manifest_doc, zip_bytes, env=env)
    assert payload["version"] == "1.0.0-test.1"

    with zipfile.ZipFile(io.BytesIO(zip_bytes), "r") as zf:
        names = set(zf.namelist())
    assert {f"evolvmem-windows-client/scripts/windows/{name}" for name, _ in CLIENT_FILES}.issubset(names)

    bad_payload = dict(manifest_doc, signed_payload_b64=_b64_flip_byte(manifest_doc["signed_payload_b64"], 1))
    with pytest.raises(ClientReleaseError, match="invalid_release_signature"):
        verify_release_manifest(bad_payload, zip_bytes, env=env)

    bad_sig = dict(manifest_doc, signature_b64=_b64_flip_byte(manifest_doc["signature_b64"], 5))
    with pytest.raises(ClientReleaseError, match="invalid_release_signature"):
        verify_release_manifest(bad_sig, zip_bytes, env=env)

    with pytest.raises(ClientReleaseError, match="zip_sha256_mismatch"):
        verify_release_manifest(manifest_doc, zip_bytes[:-1] + b"\x01", env=env)

    bad_kid = dict(manifest_doc, public_key_id="0000000000000000")
    with pytest.raises(ClientReleaseError, match="untrusted_public_key_id"):
        verify_release_manifest(bad_kid, zip_bytes, env=env)

    zip_via_bundle = build_windows_client_zip(env=env)
    assert zip_via_bundle == zip_bytes


def test_windows_bundle_fails_closed_without_signed_release(tmp_path: Path):
    missing_env = {"EVOLVMEM_CLIENT_RELEASES_DIR": str(tmp_path / "does_not_exist")}
    with pytest.raises(FileNotFoundError, match="signed_client_release_unavailable"):
        build_windows_client_zip(env=missing_env)

    rel_dir = tmp_path / "unsigned_repo"
    (rel_dir / "releases/1.0.0-bad").mkdir(parents=True)
    (rel_dir / "channels.json").write_text(json.dumps({"channels": {"stable": {"version": "1.0.0-bad"}}}), encoding="utf-8")
    with pytest.raises(FileNotFoundError, match="signed_client_release_unavailable"):
        build_windows_client_zip(env={"EVOLVMEM_CLIENT_RELEASES_DIR": str(rel_dir)})


def test_channels_rollout_halt_rollback_and_pinned_version(tmp_path: Path, monkeypatch):
    _pub, _kp, _src, rel_base, signed_dirs, env = _make_signed_repo(
        tmp_path, ("1.0.0-old", "1.0.0-new"), monkeypatch=monkeypatch
    )
    cmd_publish(signed_dir=signed_dirs["1.0.0-old"], channel="stable", rollout=100, local_base=rel_base)
    cmd_publish(signed_dir=signed_dirs["1.0.0-new"], channel="canary", rollout=100, local_base=rel_base)

    m_stable = resolve_client_manifest(device_id="dev-a", channel="stable", env=env)
    m_canary = resolve_client_manifest(device_id="dev-a", channel="canary", env=env)
    assert m_stable["version"] == "1.0.0-old"
    assert m_canary["version"] == "1.0.0-new"

    update_channel(rel_base, channel="early", version="1.0.0-new", rollout_percent=0, halted=False, rollback_to="1.0.0-old")
    m_deferred = resolve_client_manifest(device_id="dev-a", channel="early", env=env)
    assert m_deferred["version"] == "1.0.0-old"
    assert m_deferred["rollout_eligible"] is False

    m_pinned = resolve_client_manifest(device_id="dev-a", channel="early", pinned_version="1.0.0-new", env=env)
    assert m_pinned["version"] == "1.0.0-new"

    update_channel(rel_base, channel="canary", version="1.0.0-new", halted=True, rollback_to="1.0.0-old")
    m_halted = resolve_client_manifest(device_id="dev-a", channel="canary", env=env)
    assert m_halted["halted"] is True
    assert m_halted["version"] == "1.0.0-old"

    ver, zbytes = read_verified_release_zip("1.0.0-new", env=env)
    assert ver == "1.0.0-new"
    assert zbytes == (signed_dirs["1.0.0-new"] / "windows.zip").read_bytes()


def test_pg_v9_heartbeat_health_policies_and_security_definer(pg_v9):
    import psycopg

    env, store = pg_v9
    with psycopg.connect(
        host=TEST_PG_HOST, port=TEST_PG_PORT, dbname=env.database,
        user="postgres", password=superuser_password(), sslmode="disable",
    ) as conn:
        with conn.cursor() as cur:
            cur.execute("SELECT version FROM em_control.schema_migrations ORDER BY version")
            assert [int(r[0]) for r in cur.fetchall()] == list(range(1, 10))

    with pytest.raises(Exception):
        store.query("SELECT * FROM em_control.schema_migrations")
    with pytest.raises(Exception):
        store.query("SELECT * FROM em_control.agent_heartbeats")

    for bad_key in ("messages", "transcript", "content", "prompt", "raw_transcript", "records"):
        with pytest.raises(ClientFleetError, match="forbidden_heartbeat_content_field"):
            record_heartbeat(store, user_id="jiangli", principal_id="p1", device_id="pc-bad", payload={bad_key: "secret"})

    upsert_policy(store, scope_type="global", scope_id="*", excluded_session_ids=["01a1e1f9*"], excluded_workspaces=["D:/Corp"])
    upsert_policy(store, scope_type="user", scope_id="xuan", excluded_session_ids=["01a20761*"], excluded_projects=["priv-proj"])
    upsert_policy(store, scope_type="device", scope_id="pc-xuan", excluded_workspaces=["D:/XuanOnly"], collectors=["codex", "claude"])

    eff = get_effective_policy(store, user_id="xuan", device_id="pc-xuan")
    assert eff["excluded_session_ids"] == ["01a1e1f9*", "01a20761*"]
    assert eff["excluded_workspaces"] == ["D:/Corp", "D:/XuanOnly"]
    assert eff["excluded_projects"] == ["priv-proj"]
    assert eff["collectors"] == ["codex", "claude"]

    now = datetime.now(timezone.utc)
    record_heartbeat(
        store,
        user_id="xuan",
        principal_id="p-xuan",
        device_id="pc-xuan",
        payload={"version": "1.0.0-new", "pending_versions": 0, "pending_failed_versions": 0, "hooks_status": "ok"},
        source_ip="10.0.0.5",
    )
    record_heartbeat(
        store,
        user_id="alice",
        principal_id="p-alice",
        device_id="pc-behind",
        payload={"version": "0.9.0", "pending_versions": 2, "pending_failed_versions": 0, "hooks_status": "ok"},
    )
    record_heartbeat(
        store,
        user_id="bob",
        principal_id="p-bob",
        device_id="pc-broken",
        payload={"version": "1.0.0-new", "pending_versions": 1, "pending_failed_versions": 2, "error_codes": ["upload_500"], "hooks_status": "invalid_hooks"},
    )
    set_device_override(store, device_id="pc-xuan", channel="canary", pinned_version="1.0.0-new", actor_id="jiangli")
    ov = get_device_override(store, "pc-xuan")
    assert ov["channel"] == "canary" and ov["pinned_version"] == "1.0.0-new" and ov["updated_by"] == "jiangli"

    rel_snap = {"available": True, "channels": {"stable": {"version": "1.0.0-new"}, "canary": {"version": "1.0.0-new"}}, "versions": []}
    snap = get_fleet_snapshot(
        store,
        release_snapshot=rel_snap,
        registered_credentials=[{"device_id": "pc-never", "user_id": "carol"}],
        now=now + timedelta(seconds=5),
    )
    by_dev = {d["device_id"]: d for d in snap["devices"]}
    assert by_dev["pc-xuan"]["health"] == "healthy"
    assert by_dev["pc-behind"]["health"] == "behind"
    assert by_dev["pc-broken"]["health"] == "offline_or_error"
    assert by_dev["pc-never"]["health"] == "never_seen"


class _MockLibraryHost:
    def __init__(self, store):
        self.control_store = store
        self.identity = RequestIdentity(
            "00000000-0000-0000-0000-000000000010",
            "00000000-0000-0000-0000-000000000011",
            "00000000-0000-0000-0000-000000000012",
            1,
        )
        self.activities = []

    def authenticate(self, token):
        return self.identity if token == "tok-xuan" else None

    def client_identity_meta(self, identity):
        return "xuan", "xuan-laptop", identity.principal_id

    def record_activity(self, identity, **kwargs):
        self.activities.append((identity, kwargs))

    def serve_rpc(self, identity, request, *, publish):
        publish({"jsonrpc": "2.0", "id": request["id"], "result": {"ok": True}})


def _http_call(server, method: str, path: str, *, token: str | None = "tok-xuan", body: bytes | None = None, headers: dict[str, str] | None = None):
    port = server.server_address[1]
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
    hdrs = dict(headers or {})
    if token is not None:
        hdrs["Authorization"] = f"Bearer {token}"
    if body is not None and "Content-Type" not in hdrs:
        hdrs["Content-Type"] = "application/json"
    conn.request(method, path, body=body, headers=hdrs)
    resp = conn.getresponse()
    raw = resp.read()
    resp_hdrs = {k.lower(): v for k, v in resp.getheaders()}
    conn.close()
    return resp.status, raw, resp_hdrs


def test_lan_server_client_endpoints(tmp_path: Path, pg_v9, monkeypatch):
    _pub, _kp, _src, rel_base, signed_dirs, env = _make_signed_repo(tmp_path, ("1.0.0-live",), monkeypatch=monkeypatch)
    cmd_publish(signed_dir=signed_dirs["1.0.0-live"], channel="stable", rollout=100, local_base=rel_base)
    for k, v in env.items():
        monkeypatch.setenv(k, v)

    _env, store = pg_v9
    upsert_policy(store, scope_type="global", scope_id="*", excluded_session_ids=["01a1e1f9*"])
    host = _MockLibraryHost(store)
    server = lan_server.make_http_server(None, host="127.0.0.1", port=0, library_host=host)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        st, _raw, _ = _http_call(server, "GET", "/agent/manifest", token=None)
        assert st == 401
        st, _raw, _ = _http_call(server, "GET", "/agent/manifest", headers={"Origin": "http://evil.local"})
        assert st == 403

        st, raw, hdrs = _http_call(server, "GET", "/agent/manifest")
        assert st == 200 and hdrs["cache-control"] == "no-store"
        man = json.loads(raw)
        assert man["version"] == "1.0.0-live" and man["signature_alg"] == "ed25519"

        st, raw2, _ = _http_call(server, "GET", "/client/windows/manifest.json")
        assert st == 200 and json.loads(raw2)["version"] == "1.0.0-live"

        st, pol_raw, _ = _http_call(server, "GET", "/agent/policy")
        assert st == 200 and json.loads(pol_raw)["policy"]["excluded_session_ids"] == ["01a1e1f9*"]

        hb_body = json.dumps({"device_id": "xuan-laptop", "version": "1.0.0-live", "hooks_status": "ok"}).encode()
        st, hb_raw, _ = _http_call(server, "POST", "/agent/heartbeat", body=hb_body)
        hb_doc = json.loads(hb_raw)
        assert st == 200 and hb_doc["target_version"] == "1.0.0-live" and hb_doc["policy"]["excluded_session_ids"] == ["01a1e1f9*"]

        bad_hb = json.dumps({"device_id": "xuan-laptop", "messages": ["leak"]}).encode()
        st, _, _ = _http_call(server, "POST", "/agent/heartbeat", body=bad_hb)
        assert st == 400

        oversized = b'{"device_id":"x","pad":"' + (b"a" * 17000) + b'"}'
        st, _, _ = _http_call(server, "POST", "/agent/heartbeat", body=oversized)
        assert st == 413

        st, zbytes, _ = _http_call(server, "GET", "/agent/releases/1.0.0-live/windows.zip")
        assert st == 200 and zbytes == (signed_dirs["1.0.0-live"] / "windows.zip").read_bytes()
        st, zbytes2, _ = _http_call(server, "GET", "/client/windows.zip")
        assert st == 200 and zbytes2 == zbytes

        monkeypatch.setenv("EVOLVMEM_CLIENT_RELEASES_DIR", str(tmp_path / "missing"))
        st, _, _ = _http_call(server, "GET", "/agent/manifest")
        assert st == 503
    finally:
        server.shutdown()
        thread.join(3)
        server.server_close()


def test_web_v2_client_fleet_router_and_admin_acl(tmp_path: Path, pg_v9, monkeypatch):
    _pub, _kp, _src, rel_base, signed_dirs, env = _make_signed_repo(
        tmp_path, ("1.0.0-v1", "1.0.0-v2"), monkeypatch=monkeypatch
    )
    cmd_publish(signed_dir=signed_dirs["1.0.0-v1"], channel="stable", rollout=100, local_base=rel_base)
    cmd_publish(signed_dir=signed_dirs["1.0.0-v2"], channel="canary", rollout=50, local_base=rel_base)
    for k, v in env.items():
        monkeypatch.setenv(k, v)
    _pg_env, store = pg_v9

    class _Console:
        def __init__(self):
            self._pg_store = store

        def dispatch(self, method, path, params, session):
            assert (method, path) == ("GET", "/me")
            return 200, "application/json", {
                "current_user": {"id": session, "is_admin": session == "admin"},
                "libraries": [{"id": session}],
            }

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

    auth = SimpleNamespace(enabled=True, session=lambda h: h._sess, _valid_csrf=lambda h, s: True)
    console = _Console()

    def call(method: str, path: str, *, sess: str = "admin", payload: dict | None = None):
        h = _Handler(method, payload)
        h._sess = sess
        handled = http_router.handle_web_v2_request(
            h,
            parsed=urlparse(path),
            policy=SimpleNamespace(console_enabled=True),
            auth=auth,
            auth_lock=threading.RLock(),
            ensure_control_plane_ready=lambda: console,
        )
        assert handled is True
        return h.status, h.wfile.getvalue()

    st, raw = call("GET", "/api/console-v2/client-fleet", sess="viewer")
    assert st == 403 and json.loads(raw)["error"] == "admin_required"

    st, _ = call("POST", "/api/console-v2/client-fleet/policy", payload={"scope_type": "user", "scope_id": "xuan", "excluded_session_ids": ["01a1*"]})
    assert st == 200
    st, _ = call("POST", "/api/console-v2/client-fleet/device", payload={"device_id": "xuan-pc", "channel": "canary", "pinned_version": "1.0.0-v2"})
    assert st == 200
    st, _ = call("POST", "/api/console-v2/client-fleet/channel", payload={"channel": "stable", "version": "1.0.0-v2", "rollout_percent": 25, "rollback_to": "1.0.0-v1"})
    assert st == 200
    st, _ = call("POST", "/api/console-v2/client-fleet/channel", payload={"channel": "stable", "version": "1.0.0-v2", "rollout_percent": 100, "rollback_to": "1.0.0-v1"})
    assert st == 200

    st, fleet_raw = call("GET", "/api/console-v2/client-fleet")
    fleet = json.loads(fleet_raw)
    assert st == 200 and fleet["ok"] is True
    assert any(p["scope_type"] == "user" and p["scope_id"] == "xuan" for p in fleet["policies"])
    assert any(d["device_id"] == "xuan-pc" and d["channel"] == "canary" for d in fleet["devices"])
    assert fleet["releases"]["channels"]["stable"]["version"] == "1.0.0-v2"

    st, zip_raw = call("GET", "/api/console-v2/control/windows-client.zip")
    assert st == 200 and zip_raw == (signed_dirs["1.0.0-v2"] / "windows.zip").read_bytes()
