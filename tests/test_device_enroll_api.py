"""Unit tests for Web Console v2 device-enrollment APIs."""
from __future__ import annotations

import io
from pathlib import Path
import shutil
import zipfile

import pytest

from evolvmem import device_enrollment as de
from evolvmem.web_v2 import api_device_enroll as ade
from evolvmem.web_v2.common import V2ApiError
from scripts.release_windows_client import CLIENT_FILES, cmd_keygen, cmd_publish, cmd_sign

REPO_ROOT = Path(__file__).resolve().parents[1]


class _FakeConsole:
    def __init__(self, actor: dict, principal_map: dict[str, str] | None = None) -> None:
        self._actor = actor
        self.pg_mode = True
        self._expected_owner_id = "owner"
        self._pg_store = _FakePgStore(principal_map or {})

    def dispatch(self, method: str, path: str, _params: dict, _session):
        if method == "GET" and path == "/me":
            return 200, {}, {
                "current_user": self._actor,
                "libraries": [{"id": self._actor["id"], "can_read_experience": True, "can_read_history": True}],
            }
        raise AssertionError(f"unexpected dispatch {method} {path}")


class _FakePgStore:
    def __init__(self, principal_map: dict[str, str]) -> None:
        self._map = principal_map

    def list_users(self, _owner: str):
        return [{"id": k, "principal_id": v} for k, v in self._map.items()]


def test_decide_enroll_wires_principal_and_issues_token(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    store = tmp_path / "enroll.json"
    monkeypatch.setenv("EVOLVMEM_ENROLL_STORE", str(store))

    started = de.start_enrollment(store, device_id="win-alice-9", device_label="ALICE-PC")
    console = _FakeConsole({"id": "alice", "display_name": "Alice"}, {"alice": "uuid-alice-123"})

    issued_calls = []

    def fake_issue(uid: str, *, device_id: str, label: str, replace_device: bool):
        issued_calls.append((uid, device_id, label, replace_device))
        return {"raw_token": "raw-tok-alice-9", "token_id": "deadbeef1234", "user_id": uid}

    monkeypatch.setattr(ade, "issue_mcp_token", fake_issue)
    monkeypatch.setattr(ade, "resolve_team_paths", lambda: {"mcp_url": "http://192.168.1.135:9378/mcp"})

    looked = ade.lookup_enroll_request(console, object(), started["user_code"], "192.168.1.77")
    assert looked["ok"] is True
    assert looked["request"]["device_id"] == "win-alice-9"
    assert "token" not in looked["request"]

    res = ade.decide_enroll_request(console, object(), started["user_code"], "approve")
    assert res["ok"] is True
    assert res["status"] == "approved"
    assert issued_calls == [("alice", "win-alice-9", "ALICE-PC", True)]

    polled = de.poll(store, started["device_code"])
    assert polled["status"] == "approved"
    assert polled["expected_user"] == "uuid-alice-123"
    assert polled["token"] == "raw-tok-alice-9"

    # Missing principal must fail closed (never fall back to uid)
    s2 = de.start_enrollment(store, device_id="win-nopid")
    console_no_pid = _FakeConsole({"id": "bob"}, {})
    with pytest.raises(V2ApiError) as ei:
        ade.decide_enroll_request(console_no_pid, object(), s2["user_code"], "approve")
    assert ei.value.code == "principal_unavailable"


def test_build_setup_exe_from_signed_release(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    src = tmp_path / "src"
    for _name, rel in CLIENT_FILES:
        dst = src / rel
        dst.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(REPO_ROOT / rel, dst)

    abin = tmp_path / "bins"
    win_dir = abin / "windows-amd64"
    win_dir.mkdir(parents=True)
    agent_payload = b"MZ" + b"\x00" * 1024 + b"FAKE-SETUP-EXE"
    (win_dir / "evolvmem-agent.exe").write_bytes(agent_payload)
    (win_dir / "evolvmem-bootstrap.exe").write_bytes(b"MZbootstrap")

    key_dir = tmp_path / "keys"
    key_meta = cmd_keygen(key_dir)
    signed_dir = tmp_path / "signed"
    cmd_sign(
        source_dir=src,
        version="2.0.15-agent.20261209",
        key_path=key_dir / "evolvmem-client-ed25519.key",
        out_dir=signed_dir,
        agent_bin_dir=abin,
    )
    rel_base = tmp_path / "releases"
    cmd_publish(signed_dir=signed_dir, channel="stable", local_base=rel_base, enable_agent_migration=True)

    import evolvmem.client_release as cr
    monkeypatch.setattr(cr, "TRUSTED_RELEASE_PUBLIC_KEYS", {key_meta["key_id"]: key_meta["public_key_b64"]})

    exe_bytes = ade.build_setup_exe(env={"EVOLVMEM_CLIENT_RELEASES_DIR": str(rel_base)})
    assert exe_bytes == agent_payload
    assert exe_bytes.startswith(b"MZ")
