"""HTTP endpoint tests for unauthenticated LAN device-code enrollment routes."""
from __future__ import annotations

import http.client
import json
import threading

import pytest

from evolvmem.lan_server import make_http_server


class _DummyLibraryHost:
    def authenticate(self, _token):
        return None

    def serve_rpc(self, *_args, **_kwargs):
        return None


@pytest.fixture
def enroll_lan_server(tmp_path, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("EVOLVMEM_ENROLL_STORE", str(tmp_path / "enroll.json"))
    monkeypatch.setenv("EVOLVMEM_ENROLL_VERIFY_ORIGIN", "http://192.168.1.135")
    srv = make_http_server(None, host="127.0.0.1", port=0, library_host=_DummyLibraryHost(), allow_legacy=False)
    thread = threading.Thread(target=srv.serve_forever, daemon=True)
    thread.start()
    try:
        yield srv
    finally:
        srv.shutdown()
        thread.join(timeout=3)
        srv.server_close()


def _post(srv, path: str, body: str, headers: dict[str, str] | None = None) -> tuple[int, dict]:
    conn = http.client.HTTPConnection(*srv.server_address, timeout=5)
    hdr = {"Content-Type": "application/json"}
    if headers:
        hdr.update(headers)
    conn.request("POST", path, body=body.encode("utf-8"), headers=hdr)
    resp = conn.getresponse()
    raw = resp.read()
    conn.close()
    return resp.status, json.loads(raw.decode("utf-8")) if raw else {}


def test_lan_enroll_start_poll_and_security_gates(enroll_lan_server) -> None:
    st, started = _post(
        enroll_lan_server,
        "/agent/enroll/start",
        json.dumps({"device_id": "win-test-01", "device_label": "HOST-1", "platform": "windows-amd64"}),
    )
    assert st == 200
    assert started["user_code"]
    assert started["verification_uri"] == f"http://192.168.1.135/v2/?enroll={started['user_code']}"

    st_p, polled = _post(
        enroll_lan_server,
        "/agent/enroll/poll",
        json.dumps({"device_code": started["device_code"]}),
    )
    assert st_p == 200
    assert polled == {"status": "authorization_pending"}

    # Origin header forbidden on CLI-only endpoints
    st_o, err_o = _post(
        enroll_lan_server,
        "/agent/enroll/start",
        json.dumps({"device_id": "win-test-02"}),
        headers={"Origin": "http://evil.example"},
    )
    assert st_o == 403
    assert err_o["error"] == "origin_forbidden"

    # Non-JSON content type rejected
    st_c, err_c = _post(
        enroll_lan_server,
        "/agent/enroll/start",
        "{}",
        headers={"Content-Type": "text/plain"},
    )
    assert st_c == 415
    assert err_c["error"] == "unsupported_media_type"
