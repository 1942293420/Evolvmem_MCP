"""Admin Web API handlers for client fleet health, signed release channels, and exclusion policies."""
from __future__ import annotations

import json
import os
from typing import Any

from evolvmem.client_fleet import (
    ClientFleetError,
    _list_policies_raw,
    _safe_json_list,
    _safe_json_obj,
    get_effective_policy,
    get_fleet_snapshot,
    set_device_override,
    upsert_policy,
)
from evolvmem.client_release import ClientReleaseError, list_releases_snapshot, resolve_release_dir, update_channel
from evolvmem.experience_v2.control.pg_console_store import PgConsoleStore, PgControlConfig
from evolvmem.experience_v2.recall_tuning import (
    invalidate_recall_tuning_cache,
    normalize_recall_tuning,
)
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


def _resolve_store_optional(console: Any) -> PgConsoleStore | None:
    store = getattr(console, "_pg_store", None) or getattr(console, "control_store", None)
    if store is not None:
        return store
    cfg_path = str(os.environ.get("EVOLVMEM_CONSOLE_PG_CONFIG") or "").strip()
    if not cfg_path:
        return None
    try:
        return PgConsoleStore(PgControlConfig.from_file(cfg_path))
    except Exception:
        return None


def _exact_scope_policy_row(store: Any, scope_type: str, scope_id: str) -> dict[str, Any] | None:
    rows = _list_policies_raw(store)
    for row in rows:
        if str(row.get("scope_type") or "").strip().lower() == scope_type and str(row.get("scope_id") or "").strip() == scope_id:
            return {
                "excluded_session_ids": _safe_json_list(row.get("excluded_session_ids")),
                "excluded_workspaces": _safe_json_list(row.get("excluded_workspaces")),
                "excluded_projects": _safe_json_list(row.get("excluded_projects")),
                "collectors": _safe_json_list(row.get("collectors")) or ["codex"],
                "features": _safe_json_obj(row.get("features")),
                "policy_version": int(row.get("policy_version") or 1),
            }
    return None


def post_client_fleet_policy(console: Any, session: Any, params: dict[str, Any]) -> dict[str, Any]:
    actor, store = _require_admin_store(console, session)
    scope_type = str(params.get("scope_type") or "").strip().lower()
    scope_id = "*" if scope_type == "global" else str(params.get("scope_id") or "").strip()
    features = dict(params.get("features") or {}) if isinstance(params.get("features"), dict) else {}
    existing_row = _exact_scope_policy_row(store, scope_type, scope_id)
    if "recall_tuning" not in features:
        old_tuning = (existing_row or {}).get("features", {}).get("recall_tuning")
        if old_tuning is None and scope_type == "global":
            eff = get_effective_policy(store, user_id="", device_id="")
            old_tuning = (eff.get("features") or {}).get("recall_tuning")
        if isinstance(old_tuning, dict):
            features["recall_tuning"] = old_tuning
    if "feishu_alert_webhook_url" in features:
        new_hook = str(features.get("feishu_alert_webhook_url") or "").strip()
        if not new_hook or new_hook.endswith("...") or new_hook == "***":
            existing = existing_row or get_effective_policy(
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
    invalidate_recall_tuning_cache()
    return {"ok": True, "policy": _mask_policy_secrets(saved)}


def get_recall_tuning(console: Any, session: Any, params: dict[str, Any]) -> dict[str, Any]:
    actor, _oid, _is_own, _lib, _me = resolve_actor_and_library(console, session, None)
    scope_type = str((params or {}).get("scope_type") or "global").strip().lower()
    if scope_type not in ("global", "user", "device"):
        raise V2ApiError("invalid_scope_type", 400)
    scope_id = "*" if scope_type == "global" else str((params or {}).get("scope_id") or "").strip()
    if scope_type != "global" and not scope_id:
        raise V2ApiError("invalid_scope_id", 400)

    store = _resolve_store_optional(console)
    if store is not None:
        pol = get_effective_policy(
            store,
            user_id=scope_id if scope_type == "user" else "",
            device_id=scope_id if scope_type == "device" else "",
        )
        tuning = normalize_recall_tuning((pol.get("features") or {}).get("recall_tuning"))
        policy_version = int(pol.get("policy_version") or 1)
    else:
        tuning = normalize_recall_tuning(None)
        policy_version = 1
    return {
        "ok": True,
        "scope_type": scope_type,
        "scope_id": scope_id,
        "tuning": tuning,
        "defaults": normalize_recall_tuning(None),
        "policy_version": policy_version,
        "can_edit": bool(actor.get("is_admin")),
    }


def post_recall_tuning(console: Any, session: Any, params: dict[str, Any]) -> dict[str, Any]:
    actor, store = _require_admin_store(console, session)
    scope_type = str((params or {}).get("scope_type") or "global").strip().lower()
    if scope_type not in ("global", "user", "device"):
        raise V2ApiError("invalid_scope_type", 400)
    scope_id = "*" if scope_type == "global" else str((params or {}).get("scope_id") or "").strip()
    if scope_type != "global" and not scope_id:
        raise V2ApiError("invalid_scope_id", 400)

    reset = bool((params or {}).get("reset"))
    raw_tuning = None if reset else (params or {}).get("tuning")
    if not reset and not isinstance(raw_tuning, dict):
        raise V2ApiError("invalid_recall_tuning", 400)
    new_tuning = normalize_recall_tuning(raw_tuning)

    existing_row = _exact_scope_policy_row(store, scope_type, scope_id)
    if existing_row is None and scope_type == "global":
        eff = get_effective_policy(store, user_id="", device_id="")
        existing_row = {
            "excluded_session_ids": list(eff.get("excluded_session_ids") or []),
            "excluded_workspaces": list(eff.get("excluded_workspaces") or []),
            "excluded_projects": list(eff.get("excluded_projects") or []),
            "collectors": list(eff.get("collectors") or ["codex"]),
            "features": dict(eff.get("features") or {}),
        }
    base = existing_row or {
        "excluded_session_ids": [],
        "excluded_workspaces": [],
        "excluded_projects": [],
        "collectors": ["codex"],
        "features": {},
    }
    features = dict(base.get("features") or {})
    features["recall_tuning"] = new_tuning
    try:
        saved = upsert_policy(
            store,
            scope_type=scope_type,
            scope_id=scope_id,
            excluded_session_ids=base.get("excluded_session_ids"),
            excluded_workspaces=base.get("excluded_workspaces"),
            excluded_projects=base.get("excluded_projects"),
            collectors=base.get("collectors"),
            features=features,
            actor_id=str(actor.get("id") or ""),
        )
    except ClientFleetError as exc:
        raise V2ApiError(str(exc), 400) from None
    invalidate_recall_tuning_cache()
    return {
        "ok": True,
        "scope_type": scope_type,
        "scope_id": scope_id,
        "tuning": new_tuning,
        "defaults": normalize_recall_tuning(None),
        "policy_version": int(saved.get("policy_version") or 1),
        "can_edit": True,
    }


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
