"""Control-plane persistence and health aggregation for Windows desktop/PS1 clients."""
from __future__ import annotations

from datetime import datetime, timezone
import json
import re
from typing import Any

from evolvmem.experience_v2.control.pg_console_store import (
    PgConsoleStore,
    PgControlConfig,
    PgControlUnavailableError,
)

_FORBIDDEN_HEARTBEAT_KEYS = frozenset({"messages", "transcript", "content", "prompt", "raw_transcript", "records"})
_VALID_CHANNELS = frozenset({"canary", "early", "stable"})
_VALID_SCOPE_TYPES = frozenset({"global", "user", "device"})
_HOOKS_BROKEN_PREFIXES = ("invalid", "broken", "missing", "error")
_OFFLINE_AFTER_SECONDS = 900.0


class ClientFleetError(ValueError):
    """Raised when heartbeat, policy, or release override inputs fail validation."""


def _store(config_or_store: PgConsoleStore | PgControlConfig) -> PgConsoleStore:
    if isinstance(config_or_store, PgConsoleStore):
        return config_or_store
    return PgConsoleStore(config_or_store)


def _norm_str_list(values: Any, *, max_items: int = 500, max_len: int = 512) -> list[str]:
    if values is None:
        return []
    if isinstance(values, str):
        raw = [line.strip() for line in values.splitlines() if line.strip()]
    elif isinstance(values, (list, tuple, set)):
        raw = [str(x or "").strip() for x in values]
    else:
        raise ClientFleetError("invalid_policy_list")
    seen: set[str] = set()
    out: list[str] = []
    for item in raw:
        if not item or item in seen:
            continue
        if len(item) > max_len or any(ch in item for ch in ("\r", "\n", "\x00")):
            raise ClientFleetError("invalid_policy_item")
        seen.add(item)
        out.append(item)
        if len(out) >= max_items:
            break
    return out


def _parse_iso(val: Any) -> datetime | None:
    if isinstance(val, datetime):
        return val if val.tzinfo else val.replace(tzinfo=timezone.utc)
    s = str(val or "").strip()
    if not s:
        return None
    try:
        dt = datetime.fromisoformat(s.replace("Z", "+00:00"))
        return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)
    except ValueError:
        return None


def _iso_str(val: Any) -> str:
    dt = _parse_iso(val)
    return dt.astimezone(timezone.utc).isoformat() if dt else ""


def _safe_json_obj(val: Any) -> dict[str, Any]:
    if isinstance(val, dict):
        return dict(val)
    if isinstance(val, str) and val.strip():
        try:
            loaded = json.loads(val)
            return dict(loaded) if isinstance(loaded, dict) else {}
        except ValueError:
            return {}
    return {}


def _safe_json_list(val: Any) -> list[Any]:
    if isinstance(val, list):
        return list(val)
    if isinstance(val, str) and val.strip():
        try:
            loaded = json.loads(val)
            return list(loaded) if isinstance(loaded, list) else []
        except ValueError:
            return []
    return []


def _list_policies_raw(store: PgConsoleStore) -> list[dict[str, Any]]:
    try:
        rows = store.query("SELECT * FROM em_control.list_agent_policies()")
    except PgControlUnavailableError:
        return []
    return list(rows)


def get_device_override(
    config_or_store: PgConsoleStore | PgControlConfig,
    device_id: str,
) -> dict[str, str]:
    """Return channel/pinned_version override for device_id (defaulting safely to stable)."""
    dev = str(device_id or "").strip()
    if not dev:
        return {"device_id": "", "channel": "stable", "pinned_version": ""}
    store = _store(config_or_store)
    try:
        rows = store.query("SELECT * FROM em_control.list_agent_release_overrides()")
    except PgControlUnavailableError:
        return {"device_id": dev, "channel": "stable", "pinned_version": ""}
    for row in rows:
        if str(row.get("device_id") or "") == dev:
            ch = str(row.get("channel") or "stable").strip().lower()
            return {
                "device_id": dev,
                "channel": ch if ch in _VALID_CHANNELS else "stable",
                "pinned_version": str(row.get("pinned_version") or "").strip(),
                "updated_by": str(row.get("updated_by") or ""),
                "updated_at": _iso_str(row.get("updated_at")),
            }
    return {"device_id": dev, "channel": "stable", "pinned_version": ""}


def set_device_override(
    config_or_store: PgConsoleStore | PgControlConfig,
    *,
    device_id: str,
    channel: str = "stable",
    pinned_version: str = "",
    actor_id: str = "",
) -> dict[str, str]:
    """Set channel or pinned_version override for a device."""
    dev = str(device_id or "").strip()
    if not dev or len(dev) > 128 or re.search(r"\s", dev):
        raise ClientFleetError("invalid_device_id")
    ch = str(channel or "stable").strip().lower()
    if ch not in _VALID_CHANNELS:
        raise ClientFleetError("invalid_channel")
    pin = str(pinned_version or "").strip()
    if pin and not re.fullmatch(r"[A-Za-z0-9._-]{1,64}", pin):
        raise ClientFleetError("invalid_pinned_version")
    store = _store(config_or_store)
    store.mutate(
        "SELECT em_control.upsert_agent_release_override(%s, %s, %s, %s)",
        (dev, ch, pin, str(actor_id or "")[:64]),
    )
    return {"device_id": dev, "channel": ch, "pinned_version": pin}


def get_effective_policy(
    config_or_store: PgConsoleStore | PgControlConfig,
    *,
    user_id: str,
    device_id: str,
) -> dict[str, Any]:
    """Merge global -> user -> device exclusion lists and feature toggles."""
    uid = str(user_id or "").strip()
    dev = str(device_id or "").strip()
    rows = _list_policies_raw(_store(config_or_store))

    matched: list[dict[str, Any]] = []
    targets = {("global", "*")}
    if uid:
        targets.add(("user", uid))
    if dev:
        targets.add(("device", dev))
    for row in rows:
        if (str(row.get("scope_type") or ""), str(row.get("scope_id") or "")) in targets:
            matched.append(row)

    order_map = {"global": 0, "user": 1, "device": 2}
    matched.sort(key=lambda r: order_map.get(str(r.get("scope_type") or ""), 9))

    excl_sessions: list[str] = []
    excl_workspaces: list[str] = []
    excl_projects: list[str] = []
    collectors = ["codex"]
    features: dict[str, Any] = {}
    policy_version = 1

    def _extend_unique(dst: list[str], items: list[Any]) -> None:
        seen = set(dst)
        for x in items:
            s = str(x or "").strip()
            if s and s not in seen:
                seen.add(s)
                dst.append(s)

    for row in matched:
        _extend_unique(excl_sessions, _safe_json_list(row.get("excluded_session_ids")))
        _extend_unique(excl_workspaces, _safe_json_list(row.get("excluded_workspaces")))
        _extend_unique(excl_projects, _safe_json_list(row.get("excluded_projects")))
        col = [str(x).strip() for x in _safe_json_list(row.get("collectors")) if str(x).strip()]
        if col:
            collectors = col
        features.update(_safe_json_obj(row.get("features")))
        policy_version = max(policy_version, int(row.get("policy_version") or 1))

    return {
        "policy_version": policy_version,
        "excluded_session_ids": excl_sessions,
        "excluded_workspaces": excl_workspaces,
        "excluded_projects": excl_projects,
        "collectors": collectors,
        "features": features,
    }


def upsert_policy(
    config_or_store: PgConsoleStore | PgControlConfig,
    *,
    scope_type: str,
    scope_id: str,
    excluded_session_ids: Any = None,
    excluded_workspaces: Any = None,
    excluded_projects: Any = None,
    collectors: Any = None,
    features: Any = None,
    actor_id: str = "",
) -> dict[str, Any]:
    """Create or update an agent exclusion/feature policy for global, user, or device scope."""
    st = str(scope_type or "").strip().lower()
    if st not in _VALID_SCOPE_TYPES:
        raise ClientFleetError("invalid_scope_type")
    sid = "*" if st == "global" else str(scope_id or "").strip()
    if not sid or len(sid) > 128 or any(ch in sid for ch in ("\r", "\n", "\x00")):
        raise ClientFleetError("invalid_scope_id")

    sess = _norm_str_list(excluded_session_ids)
    wss = _norm_str_list(excluded_workspaces)
    projs = _norm_str_list(excluded_projects)
    cols = _norm_str_list(collectors, max_items=16, max_len=32) or ["codex"]
    feat = dict(features) if isinstance(features, dict) else {}

    res = _store(config_or_store).mutate(
        "SELECT em_control.upsert_agent_policy(%s, %s, %s::jsonb, %s::jsonb, %s::jsonb, %s::jsonb, %s::jsonb, %s) AS ver",
        (
            st,
            sid,
            json.dumps(sess, ensure_ascii=False),
            json.dumps(wss, ensure_ascii=False),
            json.dumps(projs, ensure_ascii=False),
            json.dumps(cols, ensure_ascii=False),
            json.dumps(feat, ensure_ascii=False),
            str(actor_id or "")[:64],
        ),
    )
    new_ver = int(res[0]["ver"]) if res else 1
    return {
        "scope_type": st,
        "scope_id": sid,
        "excluded_session_ids": sess,
        "excluded_workspaces": wss,
        "excluded_projects": projs,
        "collectors": cols,
        "features": feat,
        "policy_version": new_ver,
    }


def record_heartbeat(
    config_or_store: PgConsoleStore | PgControlConfig,
    *,
    user_id: str,
    principal_id: str,
    device_id: str,
    payload: dict[str, Any],
    source_ip: str = "",
) -> dict[str, Any]:
    """Validate status-only client heartbeat, store in control DB, and return policy."""
    if not isinstance(payload, dict):
        raise ClientFleetError("invalid_heartbeat_payload")
    for k in payload:
        if str(k).strip().lower() in _FORBIDDEN_HEARTBEAT_KEYS:
            raise ClientFleetError("forbidden_heartbeat_content_field")

    uid = str(user_id or "").strip()
    dev = str(payload.get("device_id") or device_id or "").strip()
    if not uid or not dev or len(dev) > 128 or re.search(r"\s", dev):
        raise ClientFleetError("invalid_heartbeat_identity")

    store = _store(config_or_store)
    override = get_device_override(store, dev)
    client_kind = str(payload.get("client_kind") or "ps1").strip()[:32] or "ps1"
    version = str(payload.get("version") or "").strip()[:64]
    channel = override["channel"] or str(payload.get("channel") or "stable").strip()[:32] or "stable"
    last_sync_ok = _parse_iso(payload.get("last_sync_ok_utc") or payload.get("last_sync_ok_at"))
    pending_ver = max(0, int(payload.get("pending_versions") or 0))
    pending_fail = max(0, int(payload.get("pending_failed_versions") or 0))
    errors = _norm_str_list(payload.get("error_codes"), max_items=32, max_len=128)
    hooks_status = str(payload.get("hooks_status") or "unknown").strip()[:64] or "unknown"
    disk_raw = payload.get("disk_free_bytes")
    disk_free = int(disk_raw) if disk_raw is not None and str(disk_raw).strip() != "" else None
    safe_raw = {
        "client_kind": client_kind,
        "version": version,
        "channel": override["channel"],
        "pending_versions": pending_ver,
        "pending_failed_versions": pending_fail,
        "error_codes": errors,
        "hooks_status": hooks_status,
        "disk_free_bytes": disk_free,
        "worker_status": str(payload.get("worker_status") or "")[:64],
    }

    store.mutate(
        "SELECT em_control.upsert_agent_heartbeat(%s,%s,%s,%s,%s,%s,%s,%s,%s,%s::jsonb,%s,%s,%s,%s::jsonb)",
        (
            dev, uid, str(principal_id or "")[:64], client_kind, version, channel,
            last_sync_ok, pending_ver, pending_fail,
            json.dumps(errors, ensure_ascii=False), hooks_status, disk_free,
            str(source_ip or "")[:64], json.dumps(safe_raw, ensure_ascii=False),
        ),
    )
    policy = get_effective_policy(store, user_id=uid, device_id=dev)
    return {
        "ok": True,
        "device_id": dev,
        "channel": override["channel"],
        "pinned_version": override["pinned_version"],
        "policy": policy,
    }


def _classify_health(
    *,
    last_hb: datetime | None,
    now_dt: datetime,
    version: str,
    target_version: str,
    pending_versions: int,
    pending_failed_versions: int,
    error_codes: list[Any],
    hooks_status: str,
) -> str:
    if last_hb is None:
        return "never_seen"
    age = (now_dt - last_hb).total_seconds()
    hk = str(hooks_status or "").strip().lower()
    if age > _OFFLINE_AFTER_SECONDS or pending_failed_versions > 0 or bool(error_codes) or hk.startswith(_HOOKS_BROKEN_PREFIXES):
        return "offline_or_error"
    if (target_version and version and version != target_version) or pending_versions > 0:
        return "behind"
    return "healthy"


def get_fleet_snapshot(
    config_or_store: PgConsoleStore | PgControlConfig,
    *,
    release_snapshot: dict[str, Any] | None = None,
    registered_credentials: list[dict[str, Any]] | None = None,
    now: datetime | None = None,
) -> dict[str, Any]:
    """Return device health list, release channel state, and all configured policies."""
    store = _store(config_or_store)
    now_dt = now or datetime.now(timezone.utc)
    if now_dt.tzinfo is None:
        now_dt = now_dt.replace(tzinfo=timezone.utc)

    channels_doc = (release_snapshot or {}).get("channels") or {}
    try:
        hb_rows = list(store.query("SELECT * FROM em_control.list_agent_heartbeats()"))
    except PgControlUnavailableError:
        hb_rows = []
    try:
        ov_rows = list(store.query("SELECT * FROM em_control.list_agent_release_overrides()"))
    except PgControlUnavailableError:
        ov_rows = []
    pol_rows = _list_policies_raw(store)

    ov_by_dev = {str(r["device_id"]): dict(r) for r in ov_rows}
    hb_by_dev = {str(r["device_id"]): dict(r) for r in hb_rows}
    all_devs = list(hb_by_dev.keys())
    cred_user_by_dev: dict[str, str] = {}
    for c in registered_credentials or []:
        dev = str(c.get("device_id") or "").strip()
        if dev and not dev.startswith("lan-"):
            cred_user_by_dev.setdefault(dev, str(c.get("user_id") or ""))
            if dev not in hb_by_dev:
                all_devs.append(dev)
    for dev in ov_by_dev:
        if dev not in hb_by_dev and dev not in cred_user_by_dev:
            all_devs.append(dev)

    devices: list[dict[str, Any]] = []
    seen: set[str] = set()
    for dev in all_devs:
        if dev in seen:
            continue
        seen.add(dev)
        hb = hb_by_dev.get(dev)
        ov = ov_by_dev.get(dev) or {}
        ch = str(ov.get("channel") or (hb.get("channel") if hb else "") or "stable")
        if ch not in _VALID_CHANNELS:
            ch = "stable"
        pinned = str(ov.get("pinned_version") or "")
        ch_cfg = channels_doc.get(ch) or {}
        target_ver = pinned or (str(ch_cfg.get("rollback_to") or "") if ch_cfg.get("halted") else str(ch_cfg.get("version") or ""))
        last_hb_dt = _parse_iso(hb.get("last_heartbeat_at")) if hb else None
        err_codes = _safe_json_list(hb.get("error_codes")) if hb else []
        pending_ver = int(hb.get("pending_versions") or 0) if hb else 0
        pending_fail = int(hb.get("pending_failed_versions") or 0) if hb else 0
        ver = str(hb.get("version") or "") if hb else ""
        hk = str(hb.get("hooks_status") or "unknown") if hb else "unknown"
        health = _classify_health(
            last_hb=last_hb_dt,
            now_dt=now_dt,
            version=ver,
            target_version=target_ver,
            pending_versions=pending_ver,
            pending_failed_versions=pending_fail,
            error_codes=err_codes,
            hooks_status=hk,
        )
        devices.append({
            "device_id": dev,
            "user_id": str((hb or {}).get("user_id") or cred_user_by_dev.get(dev) or ""),
            "client_kind": str((hb or {}).get("client_kind") or "ps1"),
            "version": ver,
            "target_version": target_ver,
            "channel": ch,
            "pinned_version": pinned,
            "health": health,
            "last_heartbeat_at": _iso_str(last_hb_dt),
            "last_sync_ok_at": _iso_str((hb or {}).get("last_sync_ok_at")),
            "pending_versions": pending_ver,
            "pending_failed_versions": pending_fail,
            "error_codes": err_codes,
            "hooks_status": hk,
            "disk_free_bytes": (hb or {}).get("disk_free_bytes"),
            "source_ip": str((hb or {}).get("source_ip") or ""),
        })

    policies = [
        {
            "scope_type": str(r.get("scope_type") or ""),
            "scope_id": str(r.get("scope_id") or ""),
            "excluded_session_ids": _safe_json_list(r.get("excluded_session_ids")),
            "excluded_workspaces": _safe_json_list(r.get("excluded_workspaces")),
            "excluded_projects": _safe_json_list(r.get("excluded_projects")),
            "collectors": _safe_json_list(r.get("collectors")) or ["codex"],
            "features": _safe_json_obj(r.get("features")),
            "policy_version": int(r.get("policy_version") or 1),
            "updated_by": str(r.get("updated_by") or ""),
            "updated_at": _iso_str(r.get("updated_at")),
        }
        for r in pol_rows
    ]
    return {"devices": devices, "policies": policies, "releases": release_snapshot or {}}
