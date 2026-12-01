"""Admin Web API handlers for client fleet health, signed release channels, and exclusion policies."""
from __future__ import annotations

import json
import os
from typing import Any

from evolvmem.client_fleet import (
    ClientFleetError,
    get_effective_policy,
    get_fleet_snapshot,
    set_device_override,
    upsert_policy,
)
from evolvmem.client_release import ClientReleaseError, list_releases_snapshot, resolve_release_dir, update_channel
from evolvmem.experience_v2.control.pg_console_store import PgConsoleStore, PgControlConfig
from evolvmem.web_v2.api_team_access import resolve_team_paths
from evolvmem.web_v2.common import V2ApiError, resolve_actor_and_library


def _require_admin_store(console: Any, session: Any) -> tuple[dict[str, Any], PgConsoleStore]:
    actor, _oid, _is_own, _lib, _me = resolve_actor_and_library(console, session, None)
    if not actor.get("is_admin"):
        raise V2ApiError("admin_required", 403)
    store = getattr(console, "_pg_store", None) or getattr(console, "control_store", None)
    if store is None:
        cfg_path = str(os.environ.get("EVOLVMEM_CONSOLE_PG_CONFIG") or "").strip()
        if not cfg_path:
            raise V2ApiError("pg_control_unavailable", 503)
        store = PgConsoleStore(PgControlConfig.from_file(cfg_path))
    return actor, store


def _registered_credentials(env: dict[str, Any] | None = None) -> list[dict[str, Any]]:
    paths = resolve_team_paths(env)
    mcp_path = paths.get("mcp_cfg_path")
    if mcp_path is None or not mcp_path.is_file():
        return []
    try:
        raw = json.loads(mcp_path.read_text(encoding="utf-8"))
    except (OSError, ValueError, TypeError):
        return []
    tokens_raw = raw.get("tokens") if isinstance(raw, dict) else {}
    out: list[dict[str, Any]] = []
    if isinstance(tokens_raw, dict):
        for tok_sha, meta in tokens_raw.items():
            if not isinstance(meta, dict) or len(str(tok_sha)) < 12:
                continue
            out.append({
                "token_id": str(tok_sha)[:12].lower(),
                "user_id": str(meta.get("user_id") or "").strip(),
                "device_id": str(meta.get("device_id") or "default").strip(),
                "label": str(meta.get("label") or "").strip(),
                "created_at": str(meta.get("created_at") or "").strip(),
            })
    return out


def _mask_policy_secrets(pol: dict[str, Any]) -> dict[str, Any]:
    feats = dict(pol.get("features") or {})
    raw_hook = str(feats.pop("feishu_alert_webhook_url", "") or "").strip()
    feats["feishu_alert_webhook_configured"] = bool(raw_hook)
    if raw_hook:
        feats["feishu_alert_webhook_masked"] = (raw_hook[:28] + "...") if len(raw_hook) > 32 else "***"
    else:
        feats["feishu_alert_webhook_masked"] = ""
    out = dict(pol)
    out["features"] = feats
    return out


def get_client_fleet(console: Any, session: Any, *, env: dict[str, Any] | None = None) -> dict[str, Any]:
    _actor, store = _require_admin_store(console, session)
    rel_snap = list_releases_snapshot(env)
    creds = _registered_credentials(env)
    snap = get_fleet_snapshot(store, release_snapshot=rel_snap, registered_credentials=creds)
    snap["policies"] = [_mask_policy_secrets(p) for p in snap.get("policies") or []]
    return {"ok": True, **snap}


def post_client_fleet_policy(console: Any, session: Any, params: dict[str, Any]) -> dict[str, Any]:
    actor, store = _require_admin_store(console, session)
    scope_type = str(params.get("scope_type") or "")
    scope_id = "*" if scope_type.strip().lower() == "global" else str(params.get("scope_id") or "")
    features = dict(params.get("features") or {}) if isinstance(params.get("features"), dict) else {}
    if "feishu_alert_webhook_url" in features:
        new_hook = str(features.get("feishu_alert_webhook_url") or "").strip()
        if not new_hook or new_hook.endswith("...") or new_hook == "***":
            existing = get_effective_policy(
                store,
                user_id=scope_id if scope_type == "user" else "",
                device_id=scope_id if scope_type == "device" else "",
            )
            old_hook = str((existing.get("features") or {}).get("feishu_alert_webhook_url") or "")
            if old_hook:
                features["feishu_alert_webhook_url"] = old_hook
            else:
                features.pop("feishu_alert_webhook_url", None)
    try:
        saved = upsert_policy(
            store,
            scope_type=scope_type,
            scope_id=scope_id,
            excluded_session_ids=params.get("excluded_session_ids"),
            excluded_workspaces=params.get("excluded_workspaces"),
            excluded_projects=params.get("excluded_projects"),
            collectors=params.get("collectors"),
            features=features,
            actor_id=str(actor.get("id") or ""),
        )
    except ClientFleetError as exc:
        raise V2ApiError(str(exc), 400) from None
    return {"ok": True, "policy": _mask_policy_secrets(saved)}


def post_client_fleet_device(console: Any, session: Any, params: dict[str, Any]) -> dict[str, Any]:
    actor, store = _require_admin_store(console, session)
    try:
        saved = set_device_override(
            store,
            device_id=str(params.get("device_id") or ""),
            channel=str(params.get("channel") or "stable"),
            pinned_version=str(params.get("pinned_version") or ""),
            actor_id=str(actor.get("id") or ""),
        )
    except ClientFleetError as exc:
        raise V2ApiError(str(exc), 400) from None
    return {"ok": True, "override": saved}


def post_client_fleet_channel(
    console: Any,
    session: Any,
    params: dict[str, Any],
    *,
    env: dict[str, Any] | None = None,
) -> dict[str, Any]:
    _actor, _store = _require_admin_store(console, session)
    rel_dir = resolve_release_dir(env)
    try:
        updated = update_channel(
            rel_dir,
            channel=str(params.get("channel") or ""),
            version=str(params["version"]).strip() if "version" in params and params["version"] is not None else None,
            rollout_percent=int(params["rollout_percent"]) if "rollout_percent" in params and params["rollout_percent"] is not None else None,
            halted=bool(params["halted"]) if "halted" in params and params["halted"] is not None else None,
            rollback_to=str(params["rollback_to"]) if "rollback_to" in params and params["rollback_to"] is not None else None,
            agent_migration_enabled=bool(params["agent_migration_enabled"]) if "agent_migration_enabled" in params and params["agent_migration_enabled"] is not None else None,
            min_agent_version=str(params["min_agent_version"]) if "min_agent_version" in params and params["min_agent_version"] is not None else None,
        )
    except (ClientReleaseError, FileNotFoundError, ValueError, TypeError) as exc:
        raise V2ApiError(str(exc) or "invalid_channel_update", 400) from None
    return {"ok": True, "channel_state": updated, "releases": list_releases_snapshot(env)}
