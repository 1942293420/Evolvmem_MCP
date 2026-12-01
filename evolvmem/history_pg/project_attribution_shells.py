"""Shell project counting, retirement, and projects.json rewrite helpers."""
from __future__ import annotations

import json
import re
from typing import Any

from evolvmem.history_pg.project_attribution_state import (
    DB_MOVE_PREFIX,
    MERGE_PREFIX,
    PROJ_META_PREFIX,
    _put_meta,
    aliases_by_target,
    children_map,
    load_attribution_state,
    resolve_alias,
)

_WS_ID_IN_KEY_RE = re.compile(r"workstream:(ws_[a-zA-Z0-9_-]+):checkpoint", re.IGNORECASE)


def _count_visible_blocks_for_project(conn: Any, project_key: str, state: dict[str, Any]) -> int:
    """Count active non-trashed session blocks currently attributed to `project_key`."""
    pk = resolve_alias(str(project_key or "").strip(), state)
    if not pk:
        return 0
    pk_low = pk.lower()

    # Collect raw project keys that resolve to pk (typically just pk if not merged as target)
    alias_srcs = {pk_low}
    for src_low, m in (state.get("merges") or {}).items():
        if isinstance(m, dict) and m.get("relation", "alias") == "alias":
            tgt = resolve_alias(str(m.get("target_project") or ""), state)
            if tgt.lower() == pk_low:
                alias_srcs.add(src_low.lower())

    trashed_blocks = {
        str(r[0])
        for r in conn.execute("SELECT key FROM em_history.management_trash WHERE kind = 'block'").fetchall()
        if r and r[0]
    }
    trashed_proj_blocks = {
        str(r[0])
        for r in conn.execute(
            "SELECT key FROM em_history.management_trash WHERE kind = 'project_block' AND lower(COALESCE(project, '')) = ANY(%s)",
            (sorted(alias_srcs),),
        ).fetchall()
        if r and r[0]
    }
    bp_bids = {
        str(r[0])
        for r in conn.execute(
            "SELECT DISTINCT block_id FROM em_history.block_projects WHERE lower(project) = ANY(%s)",
            (sorted(alias_srcs),),
        ).fetchall()
        if r and r[0]
    }
    overrides = state.get("block_overrides") or {}
    visible_bids: set[str] = set()
    for bid in bp_bids:
        if bid in trashed_blocks or bid in trashed_proj_blocks:
            continue
        ovr = overrides.get(bid)
        if isinstance(ovr, dict) and ovr.get("project"):
            ovr_tgt = resolve_alias(str(ovr["project"]), state)
            if ovr_tgt.lower() != pk_low:
                continue
        visible_bids.add(bid)

    for bid, ovr in overrides.items():
        if not isinstance(ovr, dict) or not ovr.get("project"):
            continue
        if resolve_alias(str(ovr["project"]), state).lower() != pk_low:
            continue
        if bid in trashed_blocks or bid in trashed_proj_blocks:
            continue
        exists = conn.execute("SELECT 1 FROM em_history.blocks WHERE block_id = %s", (bid,)).fetchone()
        if exists:
            visible_bids.add(bid)

    return len(visible_bids)

def _count_active_memories_for_project(conn: Any, project_key: str) -> int:
    pk = str(project_key or "").strip()
    if not pk:
        return 0
    row = conn.execute(
        "SELECT COUNT(*)::int FROM em_runtime.context_items "
        "WHERE status = 'active' AND content_type <> 'session_backfill' AND lower(COALESCE(project, '')) = lower(%s)",
        (pk,),
    ).fetchone()
    return int(row[0] or 0) if row else 0

def _project_has_rules_or_managed(project_key: str, state: dict[str, Any]) -> tuple[bool, str]:
    """Return (is_protected, reason) if project is formal/managed or has explicit rules attached."""
    pk = resolve_alias(str(project_key or "").strip(), state)
    pk_low = pk.lower()
    pmeta_map = state.get("project_meta") or {}
    pmeta = pmeta_map.get(pk) or next(
        (v for k, v in pmeta_map.items() if str(k).strip().lower() == pk_low and isinstance(v, dict)),
        {},
    )
    if pmeta.get("managed") or pmeta.get("explicit"):
        return True, "formal_project_cannot_auto_retire"
    for bind in (state.get("workspace_bindings") or {}).values():
        if isinstance(bind, dict) and resolve_alias(str(bind.get("project") or ""), state).lower() == pk_low:
            return True, "project_has_workspace_bindings"
    for rb in (state.get("repo_bindings") or {}).values():
        if isinstance(rb, dict) and resolve_alias(str(rb.get("project") or ""), state).lower() == pk_low:
            return True, "project_has_repo_bindings"
    if aliases_by_target(state).get(pk):
        return True, "project_has_merged_aliases"
    if children_map(state).get(pk):
        return True, "project_has_child_projects"
    for ovr in (state.get("block_overrides") or {}).values():
        if isinstance(ovr, dict) and resolve_alias(str(ovr.get("project") or ""), state).lower() == pk_low:
            return True, "project_has_claimed_blocks"
    return False, ""

def _maybe_retire_empty_unconfirmed_shell(
    conn: Any,
    project_key: str,
    *,
    now: str,
) -> dict[str, Any] | None:
    """Safely archive an unconfirmed 0-block / 0-memory empty shell WITHOUT creating any alias.

    Returns a reversible snapshot dict (`project`, `project_status_snap`, `project_meta_snap`)
    if retired, or `None` if protected or still non-empty.
    """
    state = load_attribution_state(conn)
    pk = resolve_alias(str(project_key or "").strip(), state)
    if not pk:
        return None
    pk_low = pk.lower()

    is_prot, _ = _project_has_rules_or_managed(pk, state)
    if is_prot:
        return None

    pmeta_map = state.get("project_meta") or {}
    existing_pm_key = next((k for k in pmeta_map.keys() if str(k).strip().lower() == pk_low), None)
    pmeta = dict(pmeta_map[existing_pm_key]) if existing_pm_key and isinstance(pmeta_map[existing_pm_key], dict) else {}
    proj_row = (state.get("projects") or {}).get(pk) or {}
    cur_lc = str(pmeta.get("lifecycle") or ("archived" if proj_row.get("status") == "archived" else "active")).strip().lower()
    if cur_lc in ("archived", "ignored"):
        return None

    if _count_visible_blocks_for_project(conn, pk, state) > 0:
        return None
    if _count_active_memories_for_project(conn, pk) > 0:
        return None

    hp_row = conn.execute(
        "SELECT project, status FROM em_history.projects WHERE lower(project) = %s",
        (pk_low,),
    ).fetchone()
    reg_row = None
    try:
        reg_row = conn.execute(
            "SELECT project, status FROM em_runtime.context_project_registry WHERE lower(project) = %s",
            (pk_low,),
        ).fetchone()
    except Exception:
        reg_row = None

    status_snap: dict[str, Any] | None = None
    if hp_row or reg_row:
        status_snap = {
            "project": str((hp_row or reg_row)[0]),
            "history_status": str(hp_row[1]) if hp_row else None,
            "registry_status": str(reg_row[1]) if reg_row else None,
        }
        if hp_row:
            conn.execute(
                "UPDATE em_history.projects SET status = 'archived', updated_at = %s WHERE project = %s",
                (now, hp_row[0]),
            )
        if reg_row:
            conn.execute(
                "UPDATE em_runtime.context_project_registry SET status = 'archived', updated_at = %s WHERE project = %s",
                (now, reg_row[0]),
            )

    pm_key = existing_pm_key or pk
    pm_snap = {
        "project": pm_key,
        "existed": bool(existing_pm_key),
        "before": dict(pmeta) if existing_pm_key else None,
    }
    next_meta = dict(pmeta)
    next_meta.update({
        "project": pm_key,
        "managed": False,
        "lifecycle": "archived",
        "retired_empty_shell": True,
        "retired_at": now,
        "updated_at": now,
    })
    _put_meta(conn, PROJ_META_PREFIX + pm_key, next_meta)

    return {
        "project": pk,
        "project_status_snap": status_snap,
        "project_meta_snap": pm_snap,
    }

def _unretire_shell_if_needed(conn: Any, project_key: str, *, now: str) -> bool:
    """If `project_key` was auto-retired as an empty shell, reopen it to `active` upon rollback."""
    pk = str(project_key or "").strip()
    if not pk:
        return False
    pk_low = pk.lower()
    row = conn.execute(
        "SELECT key, value FROM em_history.candidate_meta WHERE lower(key) = lower(%s)",
        (PROJ_META_PREFIX + pk,),
    ).fetchone()
    if not row:
        return False
    try:
        meta = json.loads(row[1] or "{}")
    except (ValueError, TypeError):
        return False
    if not isinstance(meta, dict) or not meta.get("retired_empty_shell") or meta.get("lifecycle") != "archived":
        return False

    meta["lifecycle"] = "active"
    meta["retired_empty_shell"] = False
    meta["updated_at"] = now
    _put_meta(conn, str(row[0]), meta)
    conn.execute(
        "UPDATE em_history.projects SET status = 'active', updated_at = %s WHERE lower(project) = %s AND status = 'archived'",
        (now, pk_low),
    )
    try:
        conn.execute(
            "UPDATE em_runtime.context_project_registry SET status = 'active', updated_at = %s WHERE lower(project) = %s AND status = 'archived'",
            (now, pk_low),
        )
    except Exception:
        pass
    return True

def _attach_shell_retire_to_move(conn: Any, move_id: str, ret_snap: dict[str, Any]) -> None:
    mid = str(move_id or "").strip()
    if not mid or not ret_snap:
        return
    row = conn.execute(
        "SELECT value FROM em_history.candidate_meta WHERE key = %s",
        (DB_MOVE_PREFIX + mid,),
    ).fetchone()
    if not row:
        return
    try:
        ledger = json.loads(row[0] or "{}")
    except (ValueError, TypeError):
        return
    snaps = ledger.setdefault("snapshots", {})
    if ret_snap.get("project_status_snap"):
        snaps.setdefault("project_statuses", []).append(ret_snap["project_status_snap"])
    if ret_snap.get("project_meta_snap"):
        snaps.setdefault("project_meta_snapshots", []).append(ret_snap["project_meta_snap"])
    _put_meta(conn, DB_MOVE_PREFIX + mid, ledger)

def _rewrite_projects_json_replace(old_ps: str, src_low: str, tgt: str) -> tuple[str, bool]:
    ops = str(old_ps or "[]")
    try:
        parsed = json.loads(ops) if ops.strip() else []
    except (ValueError, TypeError):
        return ops, False
    if not isinstance(parsed, list):
        return ops, False
    tgt_low = tgt.lower()
    rebuilt: list[Any] = []
    seen_l: set[str] = set()
    changed = False
    for entry in parsed:
        sval = str(entry or "").strip()
        if sval.lower() == src_low:
            changed = True
            if tgt_low not in seen_l:
                seen_l.add(tgt_low)
                rebuilt.append(tgt)
        else:
            low = sval.lower()
            if low and low not in seen_l:
                seen_l.add(low)
                rebuilt.append(entry)
    if not changed:
        return ops, False
    return json.dumps(rebuilt, ensure_ascii=False), True
