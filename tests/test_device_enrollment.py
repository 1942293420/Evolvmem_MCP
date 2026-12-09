"""Unit tests for device-code enrollment store."""
from __future__ import annotations

import os
from pathlib import Path
import stat
import pytest

from evolvmem import device_enrollment as de


def _fake_issuer(dev: str, label: str) -> dict[str, str]:
    return {"raw_token": f"tok-{dev}-{label}", "token_id": "abc123def456", "user_id": "alice"}


def test_approve_flow_single_use_and_lookup_redaction(tmp_path: Path) -> None:
    store = tmp_path / "enroll.json"
    t0 = 1000.0
    started = de.start_enrollment(
        store,
        device_id="win-dev-01",
        device_label="DESKTOP-ALICE",
        platform="windows-amd64",
        client_version="2.0.15",
        peer_ip="192.168.1.50",
        verify_origin="http://192.168.1.135",
        now=t0,
    )
    assert started["verification_uri"] == f"http://192.168.1.135/v2/?enroll={started['user_code']}"
    assert started["expires_in"] == 600
    assert started["interval"] == 3

    if os.name == "posix":
        assert stat.S_IMODE(store.stat().st_mode) == 0o600

    p1 = de.poll(store, started["device_code"], now=t0 + 2.0)
    assert p1 == {"status": "authorization_pending"}
    p_fast = de.poll(store, started["device_code"], now=t0 + 2.3)
    assert p_fast == {"status": "slow_down"}

    info = de.lookup(store, started["user_code"], now=t0 + 5.0)
    assert info["device_id"] == "win-dev-01"
    assert "token" not in info

    decided = de.decide(
        store,
        started["user_code"],
        approve=True,
        approver_id="alice",
        issue_token=_fake_issuer,
        expected_user="uuid-alice",
        mcp_url="http://192.168.1.135:9378/mcp",
        now=t0 + 10.0,
    )
    assert decided["status"] == "approved"
    assert "token" not in decided

    info_after = de.lookup(store, started["user_code"], now=t0 + 11.0)
    assert info_after["status"] == "approved"
    assert "token" not in info_after

    p2 = de.poll(store, started["device_code"], now=t0 + 12.0)
    assert p2 == {
        "status": "approved",
        "token": "tok-win-dev-01-DESKTOP-ALICE",
        "expected_user": "uuid-alice",
        "mcp_url": "http://192.168.1.135:9378/mcp",
        "user_id": "alice",
        "device_id": "win-dev-01",
    }

    p3 = de.poll(store, started["device_code"], now=t0 + 13.0)
    assert p3 == {"status": "invalid_device_code"}

    with pytest.raises(de.EnrollmentError) as ei:
        de.decide(
            store,
            started["user_code"],
            approve=True,
            approver_id="alice",
            issue_token=_fake_issuer,
            expected_user="uuid-alice",
            mcp_url="http://192.168.1.135:9378/mcp",
            now=t0 + 14.0,
        )
    assert ei.value.status == 409


def test_deny_and_expiry_and_normalization_and_capacity(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    store = tmp_path / "enroll.json"
    t0 = 2000.0

    # Normalization
    assert de.normalize_user_code(" abcd efgh ") == "ABCD-EFGH"
    for bad in ("1234", "ABCD-EFGI", "ABCD-EFGO", "ABCD-EFG0", ""):
        with pytest.raises(de.EnrollmentError):
            de.normalize_user_code(bad)

    # Deny
    s1 = de.start_enrollment(store, device_id="win-deny", now=t0)
    de.decide(
        store, s1["user_code"], approve=False, approver_id="bob",
        issue_token=_fake_issuer, expected_user="u-bob", mcp_url="http://x/mcp", now=t0 + 1.0,
    )
    assert de.poll(store, s1["device_code"], now=t0 + 2.0) == {"status": "access_denied"}

    # Second decide -> 409
    with pytest.raises(de.EnrollmentError) as ei2:
        de.decide(
            store, s1["user_code"], approve=True, approver_id="bob",
            issue_token=_fake_issuer, expected_user="u-bob", mcp_url="http://x/mcp", now=t0 + 3.0,
        )
    assert ei2.value.status == 409

    # Expiry
    s2 = de.start_enrollment(store, device_id="win-exp", now=t0)
    assert de.poll(store, s2["device_code"], now=t0 + 601.0) == {"status": "expired_token"}
    with pytest.raises(de.EnrollmentError) as e_exp:
        de.lookup(store, s2["user_code"], now=t0 + 601.0)
    assert e_exp.value.status == 410

    # Capacity
    monkeypatch.setattr(de, "MAX_PENDING", 3)
    store2 = tmp_path / "cap.json"
    for i in range(3):
        de.start_enrollment(store2, device_id=f"win-cap-{i}", now=t0)
    with pytest.raises(de.EnrollmentError) as e_cap:
        de.start_enrollment(store2, device_id="win-cap-over", now=t0)
    assert e_cap.value.status == 503


def test_list_releases_snapshot_sorts_numerically(tmp_path: Path) -> None:
    from evolvmem.client_release import list_releases_snapshot

    rel_dir = tmp_path / "releases"
    for ver in ("2.0.6-agent.20261203", "2.0.15-agent.20261209", "2.0.14-agent.20261209", "2.0.3-agent.20261129"):
        (rel_dir / "releases" / ver).mkdir(parents=True)
    snap = list_releases_snapshot({"EVOLVMEM_CLIENT_RELEASES_DIR": str(rel_dir)})
    assert [v["version"] for v in snap["versions"]] == [
        "2.0.15-agent.20261209",
        "2.0.14-agent.20261209",
        "2.0.6-agent.20261203",
        "2.0.3-agent.20261129",
    ]
