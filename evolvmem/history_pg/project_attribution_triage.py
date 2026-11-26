"""Batch triage for project memories/blocks and retiring empty project shells."""
from __future__ import annotations

import json
from typing import Any
import uuid

from evolvmem.history_pg.project_attribution_ops import assign_blocks, create_project
from evolvmem.history_pg.project_attribution_shells import (
    _WS_ID_IN_KEY_RE,
    _attach_shell_retire_to_move,
    _count_active_memories_for_project,
    _count_visible_blocks_for_project,
    _maybe_retire_empty_unconfirmed_shell,
    _project_has_rules_or_managed,
    _rewrite_projects_json_replace,
)
from evolvmem.history_pg.project_attribution_state import (
    DB_MOVE_PREFIX,
    PROJ_META_PREFIX,
    _put_meta,
    _record_attr_op,
    _utc_now,
    _valid_project,
    ensure_project_registered,
    load_attribution_state,
    resolve_alias,
)


def batch_triage_memories(
    conn: Any,
    *,
    source_project: str,
    operations: list[dict[str, Any]],
    auto_retire_empty: bool = True,
) -> dict[str, Any]:
    """Atomically move or soft-delete individual `em_runtime.context_items` WITHOUT creating aliases.

    - Each operation is `{item_id: int, action: 'move'|'delete'|'keep', target_project?: str,
      create_new_project?: bool, new_project_name?: str}`.
    - Reassigns linked `context_project_resolutions` and `continuity_workstreams` per item.
    - Never writes to `context_project_aliases` or `MERGE_PREFIX`.
    - Every target group and delete group gets its own reversible `db_move` ledger entry
      (`physical_files_touched: 0`).
    - When `auto_retire_empty=True` and the unconfirmed source project reaches 0 visible blocks
      and 0 active memories, automatically archives the empty shell (reversible on rollback).
    """
    state = load_attribution_state(conn)
    src = resolve_alias(_valid_project(source_project), state)
    src_low = src.lower()
    if not isinstance(operations, list) or not operations:
        raise ValueError("empty_memory_operations")

    existing_keys_low = {
        str(k).strip().lower()
        for k in (
            set((state.get("projects") or {}).keys())
            | set((state.get("project_meta") or {}).keys())
        )
        if str(k).strip()
    }

    now = _utc_now()
    created_projects: list[dict[str, Any]] = []
    moves_by_target: dict[str, list[int]] = {}
    delete_ids: list[int] = []
    seen_ids: set[int] = set()

    for op in operations:
        if not isinstance(op, dict):
            continue
        try:
            iid = int(op.get("item_id") or op.get("id") or 0)
        except (ValueError, TypeError):
            continue
        if iid <= 0 or iid in seen_ids:
            continue
        act = str(op.get("action") or "keep").strip().lower()
        if act == "keep":
            continue
        seen_ids.add(iid)

        if act == "delete":
            delete_ids.append(iid)
            continue

        if act in ("move", "create_and_move"):
            create_new = bool(op.get("create_new_project")) or act == "create_and_move"
            raw_tgt = str(op.get("target_project") or op.get("project") or "").strip()
            new_name = str(op.get("new_project_name") or op.get("display_name") or raw_tgt).strip()
            if create_new:
                proj_key = _valid_project(raw_tgt or new_name)
                if proj_key.lower() not in existing_keys_low:
                    created = create_project(
                        conn,
                        project=proj_key,
                        display_name=new_name or proj_key,
                        description=str(op.get("description") or "").strip(),
                        category=str(op.get("category") or "").strip(),
                        lifecycle="active",
                    )
                    created_projects.append({
                        "project": created["project"],
                        "display_name": created["display_name"],
                    })
                    existing_keys_low.add(proj_key.lower())
                tgt = proj_key
            else:
                tgt = resolve_alias(_valid_project(raw_tgt), state)
            if tgt.lower() == src_low:
                continue
            moves_by_target.setdefault(tgt, []).append(iid)

    if not moves_by_target and not delete_ids:
        raise ValueError("no_effective_memory_operations")

    recorded_moves: list[dict[str, Any]] = []
    total_moved = 0
    total_deleted = 0
    total_ws_moved = 0
    allowed_src_lows = {src_low}
    for m_src, m_obj in (state.get("merges") or {}).items():
        if isinstance(m_obj, dict) and m_obj.get("relation", "alias") == "alias":
            if resolve_alias(str(m_obj.get("target_project") or ""), state).lower() == src_low:
                allowed_src_lows.add(str(m_src).strip().lower())
    allowed_src_list = sorted(allowed_src_lows)

    # 1. Execute per-target memory moves (ZERO alias creation!)
    for tgt, raw_ids in moves_by_target.items():
        ensure_project_registered(conn, tgt, now_iso=now)
        rows = conn.execute(
            "SELECT id, identity_key, project, projects, status "
            "FROM em_runtime.context_items "
            "WHERE id = ANY(%s) AND status = 'active' AND lower(COALESCE(project, '')) = ANY(%s)",
            (raw_ids, allowed_src_list),
        ).fetchall()
        if not rows:
            continue

        ci_snaps: list[dict[str, Any]] = []
        moved_ids: list[int] = []
        linked_ws_ids: set[str] = set()
        for item_id, ik, old_p, old_ps, old_st in rows:
            op_str = str(old_p or "")
            ops_str = str(old_ps or "[]")
            new_ps, _ = _rewrite_projects_json_replace(ops_str, op_str.strip().lower() or src_low, tgt)
            ci_snaps.append({
                "id": int(item_id),
                "project": op_str,
                "projects": ops_str,
                "status": str(old_st or "active"),
            })
            moved_ids.append(int(item_id))
            conn.execute(
                "UPDATE em_runtime.context_items SET project = %s, projects = %s, updated_at = %s WHERE id = %s",
                (tgt, new_ps, now, int(item_id)),
            )
            m_ws = _WS_ID_IN_KEY_RE.search(str(ik or ""))
            if m_ws:
                linked_ws_ids.add(m_ws.group(1))

        res_snaps: list[dict[str, Any]] = []
        res_rows = conn.execute(
            "SELECT item_id, resolution_state, decision_source, proposed_project, resolved_project, method "
            "FROM em_runtime.context_project_resolutions "
            "WHERE item_id = ANY(%s)",
            (moved_ids,),
        ).fetchall()
        for iid, rstate, dsrc, pproj, rproj, rmethod in res_rows:
            res_snaps.append({
                "item_id": int(iid),
                "resolution_state": str(rstate or ""),
                "decision_source": str(dsrc or ""),
                "proposed_project": str(pproj or ""),
                "resolved_project": str(rproj or ""),
                "method": str(rmethod or ""),
            })
            conn.execute(
                "UPDATE em_runtime.context_project_resolutions "
                "SET resolved_project = %s, resolution_state = 'resolved', decision_source = 'manual', "
                "    method = 'memory_triage', revision = revision + 1, reviewed_at = %s, updated_at = %s "
                "WHERE item_id = %s",
                (tgt, now, now, int(iid)),
            )

        ws_snaps: list[dict[str, Any]] = []
        ws_rows = conn.execute(
            "SELECT id, project FROM em_runtime.continuity_workstreams "
            "WHERE (current_context_id = ANY(%s) OR id = ANY(%s)) AND lower(COALESCE(project, '')) <> lower(%s)",
            (moved_ids, sorted(linked_ws_ids), tgt),
        ).fetchall()
        for wid, old_wp in ws_rows:
            ws_snaps.append({"id": str(wid), "project": str(old_wp or "")})
            conn.execute(
                "UPDATE em_runtime.continuity_workstreams SET project = %s WHERE id = %s",
                (tgt, str(wid)),
            )

        move_id = "mv-" + uuid.uuid4().hex[:16]
        counts = {
            "block_projects_moved": 0,
            "context_items_moved": len(ci_snaps),
            "resolutions_moved": len(res_snaps),
            "workstreams_moved": len(ws_snaps),
            "physical_files_touched": 0,
        }
        ledger = {
            "move_id": move_id,
            "action": "reassign_memories",
            "source_project": src,
            "target_project": tgt,
            "workspace_key": "",
            "block_ids": [],
            "created_at": now,
            "rolled_back_at": "",
            "counts": counts,
            "snapshots": {
                "block_projects": [],
                "context_items": ci_snaps,
                "context_project_resolutions": res_snaps,
                "continuity_workstreams": ws_snaps,
                "project_statuses": [],
                "project_meta_snapshots": [],
            },
        }
        _put_meta(conn, DB_MOVE_PREFIX + move_id, ledger)
        _record_attr_op(conn, conn.info.dbname, "reassign_memories", move_id, {"source": src, "target": tgt, **counts}, now)
        recorded_moves.append({"move_id": move_id, "action": "reassign_memories", "target_project": tgt, **counts})
        total_moved += len(ci_snaps)
        total_ws_moved += len(ws_snaps)

    # 2. Execute soft-delete / invalidate memory operations (reversible via rollback!)
    if delete_ids:
        del_rows = conn.execute(
            "SELECT id, project, projects, status "
            "FROM em_runtime.context_items "
            "WHERE id = ANY(%s) AND status = 'active' AND lower(COALESCE(project, '')) = ANY(%s)",
            (delete_ids, allowed_src_list),
        ).fetchall()
        if del_rows:
            del_snaps: list[dict[str, Any]] = []
            for item_id, old_p, old_ps, old_st in del_rows:
                del_snaps.append({
                    "id": int(item_id),
                    "project": str(old_p or ""),
                    "projects": str(old_ps or "[]"),
                    "status": str(old_st or "active"),
                })
                conn.execute(
                    "UPDATE em_runtime.context_items SET status = 'deleted', updated_at = %s WHERE id = %s",
                    (now, int(item_id)),
                )
            move_id = "mv-" + uuid.uuid4().hex[:16]
            counts = {
                "block_projects_moved": 0,
                "context_items_moved": len(del_snaps),
                "resolutions_moved": 0,
                "workstreams_moved": 0,
                "physical_files_touched": 0,
            }
            ledger = {
                "move_id": move_id,
                "action": "delete_memories",
                "source_project": src,
                "target_project": "__deleted__",
                "workspace_key": "",
                "block_ids": [],
                "created_at": now,
                "rolled_back_at": "",
                "counts": counts,
                "snapshots": {
                    "block_projects": [],
                    "context_items": del_snaps,
                    "context_project_resolutions": [],
                    "continuity_workstreams": [],
                    "project_statuses": [],
                    "project_meta_snapshots": [],
                },
            }
            _put_meta(conn, DB_MOVE_PREFIX + move_id, ledger)
            _record_attr_op(conn, conn.info.dbname, "delete_memories", move_id, {"source": src, **counts}, now)
            recorded_moves.append({"move_id": move_id, "action": "delete_memories", "target_project": "__deleted__", **counts})
            total_deleted += len(del_snaps)

    # 3. Auto-retire empty unconfirmed shell if 0 visible blocks AND 0 active memories remain
    retired_empty_shell = False
    if auto_retire_empty:
        ret_snap = _maybe_retire_empty_unconfirmed_shell(conn, src, now=now)
        if ret_snap:
            retired_empty_shell = True
            if recorded_moves:
                _attach_shell_retire_to_move(conn, recorded_moves[-1]["move_id"], ret_snap)

    remaining_memories = _count_active_memories_for_project(conn, src)
    return {
        "ok": True,
        "source_project": src,
        "moved_count": total_moved,
        "deleted_count": total_deleted,
        "workstreams_moved": total_ws_moved,
        "remaining_memories": remaining_memories,
        "retired_empty_shell": retired_empty_shell,
        "created_projects": created_projects,
        "moves": recorded_moves,
        "move_ids": [m["move_id"] for m in recorded_moves],
        "physical_files_touched": 0,
    }

def retire_empty_project(conn: Any, *, project: str) -> dict[str, Any]:
    """Explicitly retire an unconfirmed 0-block / 0-memory empty shell (NO alias, reversible)."""
    state = load_attribution_state(conn)
    pk = resolve_alias(_valid_project(project), state)
    is_prot, reason = _project_has_rules_or_managed(pk, state)
    if is_prot:
        raise ValueError(reason)
    vis_blocks = _count_visible_blocks_for_project(conn, pk, state)
    if vis_blocks > 0:
        raise ValueError(f"project_still_has_blocks:{vis_blocks}")
    act_mems = _count_active_memories_for_project(conn, pk)
    if act_mems > 0:
        raise ValueError(f"project_still_has_memories:{act_mems}")

    now = _utc_now()
    ret_snap = _maybe_retire_empty_unconfirmed_shell(conn, pk, now=now)
    if not ret_snap:
        return {"ok": True, "project": pk, "already_retired": True, "move_id": "", "physical_files_touched": 0}

    move_id = "mv-" + uuid.uuid4().hex[:16]
    counts = {
        "block_projects_moved": 0,
        "context_items_moved": 0,
        "resolutions_moved": 0,
        "workstreams_moved": 0,
        "physical_files_touched": 0,
    }
    ledger = {
        "move_id": move_id,
        "action": "retire_empty_shell",
        "source_project": pk,
        "target_project": "__retired__",
        "workspace_key": "",
        "block_ids": [],
        "created_at": now,
        "rolled_back_at": "",
        "counts": counts,
        "snapshots": {
            "block_projects": [],
            "context_items": [],
            "context_project_resolutions": [],
            "continuity_workstreams": [],
            "project_statuses": [ret_snap["project_status_snap"]] if ret_snap.get("project_status_snap") else [],
            "project_meta_snapshots": [ret_snap["project_meta_snap"]] if ret_snap.get("project_meta_snap") else [],
        },
    }
    _put_meta(conn, DB_MOVE_PREFIX + move_id, ledger)
    _record_attr_op(conn, conn.info.dbname, "retire_empty_shell", move_id, {"project": pk}, now)
    return {
        "ok": True,
        "project": pk,
        "already_retired": False,
        "move_id": move_id,
        "physical_files_touched": 0,
    }

def batch_triage_blocks(
    conn: Any,
    *,
    source_project: str,
    operations: list[dict[str, Any]],
    auto_retire_empty: bool = True,
) -> dict[str, Any]:
    """Atomically reassign multiple session blocks across target projects (ZERO alias binding).

    - Each operation is `{block_id: str, action: 'move'|'create_and_move'|'keep',
      target_project?: str, create_new_project?: bool, new_project_name?: str}`.
    - Creates any requested new formal projects once.
    - Delegates each target bucket to `assign_blocks(..., reason='ai_batch_triage')`,
      producing reversible `db_move` ledgers with `physical_files_touched: 0`.
    - When `auto_retire_empty=True` and an unconfirmed source shell reaches 0 blocks
      and 0 active memories, automatically archives the empty shell (reversible).
    """
    state = load_attribution_state(conn)
    src = resolve_alias(_valid_project(source_project), state) if str(source_project or "").strip() else ""
    src_low = src.lower()
    if not isinstance(operations, list) or not operations:
        raise ValueError("empty_block_operations")

    existing_keys_low = {
        str(k).strip().lower()
        for k in (
            set((state.get("projects") or {}).keys())
            | set((state.get("project_meta") or {}).keys())
        )
        if str(k).strip()
    }

    now = _utc_now()
    created_projects: list[dict[str, Any]] = []
    moves_by_target: dict[str, list[str]] = {}
    seen_bids: set[str] = set()

    for op in operations:
        if not isinstance(op, dict):
            continue
        bid = str(op.get("block_id") or op.get("id") or "").strip()
        if not bid or bid in seen_bids:
            continue
        act = str(op.get("action") or "keep").strip().lower()
        if act == "keep":
            continue
        seen_bids.add(bid)

        if act in ("move", "create_and_move"):
            create_new = bool(op.get("create_new_project")) or act == "create_and_move"
            raw_tgt = str(op.get("target_project") or op.get("project") or "").strip()
            new_name = str(op.get("new_project_name") or op.get("display_name") or raw_tgt).strip()
            if create_new:
                proj_key = _valid_project(raw_tgt or new_name)
                if proj_key.lower() not in existing_keys_low:
                    created = create_project(
                        conn,
                        project=proj_key,
                        display_name=new_name or proj_key,
                        description=str(op.get("description") or "").strip(),
                        category=str(op.get("category") or "").strip(),
                        lifecycle="active",
                    )
                    created_projects.append({
                        "project": created["project"],
                        "display_name": created["display_name"],
                    })
                    existing_keys_low.add(proj_key.lower())
                tgt = proj_key
            else:
                tgt = resolve_alias(_valid_project(raw_tgt), state)
            if src_low and tgt.lower() == src_low:
                continue
            moves_by_target.setdefault(tgt, []).append(bid)

    if not moves_by_target:
        raise ValueError("no_effective_block_operations")

    per_target_results: list[dict[str, Any]] = []
    total_moved = 0
    for tgt, bids in moves_by_target.items():
        res = assign_blocks(conn, block_ids=bids, target_project=tgt, reason="ai_batch_triage")
        moved_n = int(res.get("count") or len(bids))
        total_moved += moved_n
        per_target_results.append({
            "target_project": res.get("project") or tgt,
            "count": moved_n,
            "block_ids": list(res.get("block_ids") or bids),
            "move_id": str(((res.get("db_sync") or {}).get("move_id")) or ""),
        })

    retired_empty = False
    if auto_retire_empty and src:
        ret_snap = _maybe_retire_empty_unconfirmed_shell(conn, src, now=now)
        if ret_snap:
            retired_empty = True
            ret_move_id = "mv-" + uuid.uuid4().hex[:16]
            ret_ledger = {
                "move_id": ret_move_id,
                "action": "retire_empty_shell",
                "source_project": src,
                "target_project": "__retired__",
                "workspace_key": "",
                "block_ids": [],
                "created_at": now,
                "rolled_back_at": "",
                "counts": {
                    "block_projects_moved": 0,
                    "context_items_moved": 0,
                    "resolutions_moved": 0,
                    "workstreams_moved": 0,
                    "physical_files_touched": 0,
                },
                "snapshots": {
                    "block_projects": [],
                    "context_items": [],
                    "context_project_resolutions": [],
                    "continuity_workstreams": [],
                    "project_statuses": [ret_snap["project_status_snap"]] if ret_snap.get("project_status_snap") else [],
                    "project_meta_snapshots": [ret_snap["project_meta_snap"]] if ret_snap.get("project_meta_snap") else [],
                },
            }
            _put_meta(conn, DB_MOVE_PREFIX + ret_move_id, ret_ledger)
            _record_attr_op(conn, conn.info.dbname, "retire_empty_shell", ret_move_id, {"project": src}, now)

    return {
        "ok": True,
        "source_project": src,
        "moved_count": total_moved,
        "group_count": len(per_target_results),
        "created_projects": created_projects,
        "moves": per_target_results,
        "retired_empty_shell": retired_empty,
        "physical_files_touched": 0,
    }
