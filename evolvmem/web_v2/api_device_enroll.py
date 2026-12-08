"""Web Console v2 APIs for device-code enrollment approval and Setup.exe download."""
from __future__ import annotations

import io
from typing import Any
import zipfile

from evolvmem import device_enrollment
from evolvmem.client_release import (
    load_channels,
    read_verified_platform_artifact,
    resolve_release_dir,
)
from evolvmem.web_v2.api_team_access import (
    issue_mcp_token,
    resolve_principal_ids,
    resolve_team_paths,
    validate_colleague_user_id,
)
from evolvmem.web_v2.common import V2ApiError, resolve_actor_and_library


def lookup_enroll_request(
    console: Any,
    session: Any,
    code: str,
    approver_ip: str = "",
) -> dict[str, Any]:
    actor, _oid, _is_own, _lib, _me = resolve_actor_and_library(console, session, None)
    try:
        info = device_enrollment.lookup(device_enrollment.default_store_path(), code)
    except device_enrollment.EnrollmentError as exc:
        raise V2ApiError(exc.code, exc.status, exc.detail) from None
    return {
        "ok": True,
        "request": info,
        "approver_ip": str(approver_ip or ""),
        "approver": {
            "id": str(actor.get("id") or ""),
            "display_name": str(actor.get("display_name") or actor.get("name") or actor.get("id") or ""),
        },
    }


def decide_enroll_request(
    console: Any,
    session: Any,
    code: str,
    decision: str,
) -> dict[str, Any]:
    actor, _oid, _is_own, _lib, _me = resolve_actor_and_library(console, session, None)
    uid = validate_colleague_user_id(actor.get("id"))
    dec = str(decision or "").strip().lower()
    if dec not in ("approve", "deny"):
        raise V2ApiError("invalid_decision", 400)

    expected_user = str(actor.get("principal_id") or "").strip()
    if not expected_user:
        expected_user = str(resolve_principal_ids(console=console).get(uid) or "").strip()
    if not expected_user:
        raise V2ApiError("principal_unavailable", 503)

    mcp_url = str(resolve_team_paths()["mcp_url"])
    issue = lambda dev, label: issue_mcp_token(
        uid,
        device_id=dev,
        label=(label or "enroll")[:64],
        replace_device=True,
    )
    try:
        res = device_enrollment.decide(
            device_enrollment.default_store_path(),
            code,
            approve=(dec == "approve"),
            approver_id=uid,
            issue_token=issue,
            expected_user=expected_user,
            mcp_url=mcp_url,
        )
    except device_enrollment.EnrollmentError as exc:
        raise V2ApiError(exc.code, exc.status, exc.detail) from None

    return {
        "ok": True,
        "status": res["status"],
        "request": res,
    }


def build_setup_exe(*, env: dict[str, Any] | None = None) -> bytes:
    try:
        rel_dir = resolve_release_dir(env)
        channels = load_channels(rel_dir).get("channels") or {}
        stable = channels.get("stable") or {}
        ver = str(stable.get("version") or "").strip()
        if not ver:
            raise V2ApiError("setup_unavailable", 503)
        _ver, _ctype, blob = read_verified_platform_artifact(ver, "agent-windows-amd64.zip", env=env)
        with zipfile.ZipFile(io.BytesIO(blob)) as zf:
            exe = zf.read("evolvmem-agent.exe")
    except V2ApiError:
        raise
    except Exception:
        raise V2ApiError("setup_unavailable", 503) from None
    if not exe.startswith(b"MZ"):
        raise V2ApiError("setup_unavailable", 503)
    return exe
