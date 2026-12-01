"""LAN MCP HTTP endpoint handlers for signed client releases, policies, and heartbeats."""
from __future__ import annotations

import re
from typing import Any, Callable

from evolvmem.client_fleet import (
    ClientFleetError,
    get_device_override,
    get_effective_policy,
    record_heartbeat,
)
from evolvmem.client_release import read_verified_platform_artifact, read_verified_release_zip, resolve_client_manifest

_AGENT_RELEASE_ZIP_RE = re.compile(r"^/agent/releases/([A-Za-z0-9._-]{1,64})/windows\.zip$")
_AGENT_PLATFORM_ART_RE = re.compile(r"^/agent/releases/([A-Za-z0-9._-]{1,64})/(agent-(?:windows|linux|darwin)-(?:amd64|arm64)\.(?:zip|tar\.gz))$")
AGENT_HEARTBEAT_MAX_BYTES = 16384


def is_client_get_path(path: str) -> bool:
    return path in (
        "/client/windows.zip",
        "/client/windows/manifest.json",
        "/agent/manifest",
        "/agent/policy",
    ) or bool(_AGENT_RELEASE_ZIP_RE.fullmatch(path)) or bool(_AGENT_PLATFORM_ART_RE.fullmatch(path))


def is_client_post_path(path: str) -> bool:
    return path == "/agent/heartbeat"


def is_allowed_library_client_path(path: str) -> bool:
    return is_client_get_path(path) or is_client_post_path(path)


def _control_store_of(library_host: Any):
    if library_host is None:
        return None
    return getattr(library_host, "control_store", None) or getattr(library_host, "_pg_store", None)


def _identity_info(library_host: Any, user: Any, headers: Any) -> tuple[str, str, str, str]:
    fn = getattr(library_host, "client_identity_meta", None) if library_host is not None else None
    uid = dev = pid = ""
    if callable(fn):
        uid, dev, pid = fn(user)
    if not uid and isinstance(user, str):
        uid = user.strip()
    hdr_dev = str((headers.get("X-EvolvMem-Device-Id") if headers else "") or "").strip()[:128]
    if hdr_dev and (not dev or dev.startswith("lan-")):
        dev = hdr_dev
    if not dev:
        dev = hdr_dev or "default"
    client_name = str((headers.get("X-EvolvMem-Agent") if headers else "") or "").strip()[:64]
    return uid, dev, pid, client_name


def handle_client_get(
    path: str,
    library_host: Any,
    user: Any,
    headers: Any,
    record_activity_fn: Callable[..., None],
    *,
    env: dict[str, Any] | None = None,
) -> tuple[int, str, bytes | dict[str, Any], dict[str, str]]:
    """Handle GET /agent/manifest, /client/windows/manifest.json, /agent/policy, and signed zip downloads."""
    uid, dev, _pid, client_name = _identity_info(library_host, user, headers)
    store = _control_store_of(library_host)

    channel = "stable"
    pinned_version = ""
    if store is not None and dev:
        try:
            ov = get_device_override(store, dev)
            channel = ov["channel"]
            pinned_version = ov["pinned_version"]
        except Exception:
            pass

    if path == "/agent/policy":
        if store is None:
            return 503, "json", {"error": "control_store_unavailable"}, {}
        pol = get_effective_policy(store, user_id=uid, device_id=dev)
        record_activity_fn(user, event="policy_fetch", client_name=client_name)
        return 200, "json", {
            "ok": True,
            "user_id": uid,
            "device_id": dev,
            "channel": channel,
            "pinned_version": pinned_version,
            "policy": pol,
        }, {"Cache-Control": "no-store"}

    if path in ("/client/windows/manifest.json", "/agent/manifest"):
        try:
            manifest = resolve_client_manifest(
                user_id=uid,
                device_id=dev,
                channel=channel,
                pinned_version=pinned_version,
                env=env,
            )
        except Exception:
            return 503, "json", {"error": "signed_client_release_unavailable"}, {}
        return 200, "json", manifest, {"Cache-Control": "no-store"}

    plat_match = _AGENT_PLATFORM_ART_RE.fullmatch(path)
    if plat_match:
        pver, pname = plat_match.group(1), plat_match.group(2)
        try:
            resolved_ver, ctype, blob = read_verified_platform_artifact(pver, pname, env=env)
        except Exception:
            return 503, "json", {"error": "signed_client_release_unavailable"}, {}
        record_activity_fn(user, event="artifact_download", tool=f"{resolved_ver}:{pname}", client_name=client_name)
        return 200, "zip" if ctype == "application/zip" else ctype, blob, {
            "Cache-Control": "no-store",
            "X-Content-Type-Options": "nosniff",
            "Content-Disposition": f'attachment; filename="{pname}"',
        }

    ver_match = _AGENT_RELEASE_ZIP_RE.fullmatch(path)
    explicit_ver = ver_match.group(1) if ver_match else None
    try:
        resolved_ver, blob = read_verified_release_zip(
            explicit_ver,
            user_id=uid,
            device_id=dev,
            channel=channel,
            pinned_version=pinned_version,
            env=env,
        )
    except Exception:
        return 503, "json", {"error": "signed_client_release_unavailable"}, {}
    record_activity_fn(user, event="zip_download", tool=resolved_ver, client_name=client_name)
    return 200, "zip", blob, {
        "Cache-Control": "no-store",
        "X-Content-Type-Options": "nosniff",
        "Content-Disposition": 'attachment; filename="evolvmem-windows-client.zip"',
    }


def handle_client_heartbeat(
    library_host: Any,
    user: Any,
    headers: Any,
    body: Any,
    client_ip: str,
    record_activity_fn: Callable[..., None],
    *,
    env: dict[str, Any] | None = None,
) -> tuple[int, dict[str, Any]]:
    """Handle POST /agent/heartbeat (status-only telemetry, returns merged policy & target version)."""
    store = _control_store_of(library_host)
    if store is None:
        return 503, {"error": "control_store_unavailable"}
    uid, dev, pid, client_name = _identity_info(library_host, user, headers)
    if not uid:
        return 403, {"error": "heartbeat_identity_unknown"}
    try:
        res = record_heartbeat(
            store,
            user_id=uid,
            principal_id=pid,
            device_id=dev,
            payload=body,
            source_ip=client_ip,
        )
    except ClientFleetError as exc:
        return 400, {"error": str(exc)}
    except Exception:
        return 503, {"error": "control_store_unavailable"}

    target_version = ""
    try:
        man = resolve_client_manifest(
            user_id=uid,
            device_id=str(res.get("device_id") or dev),
            channel=str(res.get("channel") or "stable"),
            pinned_version=str(res.get("pinned_version") or ""),
            env=env,
        )
        target_version = str(man.get("version") or "")
    except Exception:
        pass

    record_activity_fn(user, event="heartbeat", tool=str(body.get("version") or "")[:32], client_name=client_name)
    return 200, {**res, "target_version": target_version}
