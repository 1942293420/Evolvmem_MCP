"""Physical database table migration and rollback for merged/renamed projects."""
from __future__ import annotations

import json
from typing import Any
import uuid

from evolvmem.history_pg.project_attribution_shells import _unretire_shell_if_needed
from evolvmem.history_pg.project_attribution_state import (
    BLOCK_OVR_PREFIX,
    DB_MOVE_PREFIX,
    MERGE_PREFIX,
    PROJ_META_PREFIX,
    SPLIT_EXCL_PREFIX,
    WS_BIND_PREFIX,
    _put_meta,
    _record_attr_op,
    _utc_now,
    _valid_project,
    load_attribution_state,
    resolve_alias,
)


def _sync_db_project_move(
    conn: Any,
    *,
    action: str,
    target_project: str,
    source_project: str = "",
    block_ids: list[str] | None = None,
    workspace_key_str: str = "",
    now: str | None = None,
) -> dict[str, Any]:
    """Atomically migrate logical project columns in PG business tables while keeping physical CAS archives untouched.

    Captures exact pre-move row snapshots in candidate_meta (DB_MOVE_PREFIX) for 1-click reversible rollback.
    """
    ts = now or _utc_now()
    tgt = _valid_project(target_project)
    src = str(source_project or "").strip()
    src_low = src.lower()
    tgt_low = tgt.lower()

    bp_snaps: list[dict[str, Any]] = []
    ci_snaps: list[dict[str, Any]] = []
    res_snaps: list[dict[str, Any]] = []
    ws_snaps: list[dict[str, Any]] = []
    status_snaps: list[dict[str, Any]] = []

    if action in ("merge_alias", "sync_alias") and src and src_low != tgt_low:
        # 1. em_history.block_projects
        bp_rows = conn.execute(
            "SELECT block_id, project, evidence FROM em_history.block_projects WHERE lower(project) = %s",
            (src_low,),
        ).fetchall()
        if bp_rows:
            bids = sorted({str(r[0]) for r in bp_rows})
            existing_tgt = {
                str(r[0])
                for r in conn.execute(
                    "SELECT block_id FROM em_history.block_projects WHERE block_id = ANY(%s) AND project = %s",
                    (bids, tgt),
                ).fetchall()
            }
            for bid, old_p, ev in bp_rows:
                b = str(bid)
                bp_snaps.append({
                    "block_id": b,
                    "project": str(old_p),
                    "evidence": str(ev or ""),
                    "target_existed": b in existing_tgt,
                })
                conn.execute(
                    "INSERT INTO em_history.block_projects (block_id, project, evidence) VALUES (%s, %s, %s) "
                    "ON CONFLICT (block_id, project) DO NOTHING",
                    (b, tgt, str(ev or f"migration:{src}")),
                )
            conn.execute(
                "DELETE FROM em_history.block_projects WHERE lower(project) = %s AND project <> %s",
                (src_low, tgt),
            )

        # 2. em_runtime.context_items (project column + JSON text projects array)
        ci_candidates = conn.execute(
            "SELECT id, project, projects FROM em_runtime.context_items "
            "WHERE lower(COALESCE(project, '')) = %s "
            "   OR (COALESCE(projects, '') <> '' AND COALESCE(projects, '') <> '[]' AND lower(projects) LIKE %s)",
            (src_low, f"%{src_low}%"),
        ).fetchall()
        moved_item_ids: list[int] = []
        for item_id, old_p, old_ps in ci_candidates:
            op = str(old_p or "")
            ops = str(old_ps or "[]")
            new_p = tgt if op.strip().lower() == src_low else op
            changed = (new_p != op)
            new_ps = ops
            try:
                parsed = json.loads(ops) if ops.strip() else []
            except (ValueError, TypeError):
                parsed = None
            if isinstance(parsed, list):
                rebuilt: list[Any] = []
                seen_l: set[str] = set()
                list_changed = False
                for entry in parsed:
                    sval = str(entry or "").strip()
                    if sval.lower() == src_low:
                        list_changed = True
                        if tgt_low not in seen_l:
                            seen_l.add(tgt_low)
                            rebuilt.append(tgt)
                    else:
                        low = sval.lower()
                        if low not in seen_l:
                            seen_l.add(low)
                            rebuilt.append(entry)
                if list_changed:
                    new_ps = json.dumps(rebuilt, ensure_ascii=False)
                    changed = True
            if changed:
                ci_snaps.append({"id": int(item_id), "project": op, "projects": ops})
                moved_item_ids.append(int(item_id))
                conn.execute(
                    "UPDATE em_runtime.context_items SET project = %s, projects = %s, updated_at = %s WHERE id = %s",
                    (new_p, new_ps, ts, int(item_id)),
                )

        # 3. em_runtime.context_project_resolutions
        if moved_item_ids:
            res_rows = conn.execute(
                "SELECT item_id, resolution_state, decision_source, proposed_project, resolved_project, method "
                "FROM em_runtime.context_project_resolutions "
                "WHERE lower(COALESCE(resolved_project, '')) = %s OR item_id = ANY(%s)",
                (src_low, moved_item_ids),
            ).fetchall()
        else:
            res_rows = conn.execute(
                "SELECT item_id, resolution_state, decision_source, proposed_project, resolved_project, method "
                "FROM em_runtime.context_project_resolutions "
                "WHERE lower(COALESCE(resolved_project, '')) = %s",
                (src_low,),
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
                "    method = 'project_migration', revision = revision + 1, reviewed_at = %s, updated_at = %s "
                "WHERE item_id = %s",
                (tgt, ts, ts, int(iid)),
            )

        # 4. em_runtime.continuity_workstreams
        ws_rows = conn.execute(
            "SELECT id, project FROM em_runtime.continuity_workstreams WHERE lower(COALESCE(project, '')) = %s",
            (src_low,),
        ).fetchall()
        for wid, old_wp in ws_rows:
            ws_snaps.append({"id": str(wid), "project": str(old_wp or "")})
            conn.execute(
                "UPDATE em_runtime.continuity_workstreams SET project = %s WHERE id = %s",
                (tgt, str(wid)),
            )

        # 5. Mark merged source project archived in em_history.projects & context_project_registry
        hp_row = conn.execute(
            "SELECT project, status FROM em_history.projects WHERE lower(project) = %s",
            (src_low,),
        ).fetchone()
        reg_row = conn.execute(
            "SELECT project, status FROM em_runtime.context_project_registry WHERE lower(project) = %s",
            (src_low,),
        ).fetchone()
        if hp_row or reg_row:
            status_snaps.append({
                "project": str((hp_row or reg_row)[0]),
                "history_status": str(hp_row[1]) if hp_row else None,
                "registry_status": str(reg_row[1]) if reg_row else None,
            })
            if hp_row:
                conn.execute(
                    "UPDATE em_history.projects SET status = 'archived', updated_at = %s WHERE project = %s",
                    (ts, hp_row[0]),
                )
            if reg_row:
                conn.execute(
                    "UPDATE em_runtime.context_project_registry SET status = 'archived', updated_at = %s WHERE project = %s",
                    (ts, reg_row[0]),
                )

    elif action in ("bind_workspace", "assign_blocks"):
        target_bids: list[str] = []
        if action == "bind_workspace" and workspace_key_str:
            f_rows = conn.execute(
                "SELECT substring(key FROM 32) FROM em_history.candidate_meta "
                "WHERE key LIKE %s AND value = %s",
                ("workspace_projection:v1:folder:%", workspace_key_str),
            ).fetchall()
            target_bids = sorted({str(r[0]) for r in f_rows if r[0]})
        elif block_ids:
            target_bids = sorted({str(b).strip() for b in block_ids if str(b).strip()})

        if target_bids:
            bp_rows = conn.execute(
                "SELECT block_id, project, evidence FROM em_history.block_projects "
                "WHERE block_id = ANY(%s) AND lower(project) <> %s",
                (target_bids, tgt_low),
            ).fetchall()
            existing_tgt = {
                str(r[0])
                for r in conn.execute(
                    "SELECT block_id FROM em_history.block_projects WHERE block_id = ANY(%s) AND project = %s",
                    (target_bids, tgt),
                ).fetchall()
            }
            for bid, old_p, ev in bp_rows:
                b = str(bid)
                bp_snaps.append({
                    "block_id": b,
                    "project": str(old_p),
                    "evidence": str(ev or ""),
                    "target_existed": b in existing_tgt,
                })
            for bid in target_bids:
                conn.execute(
                    "INSERT INTO em_history.block_projects (block_id, project, evidence) VALUES (%s, %s, %s) "
                    "ON CONFLICT (block_id, project) DO NOTHING",
                    (bid, tgt, f"attribution:{action}"),
                )
            if bp_rows:
                conn.execute(
                    "DELETE FROM em_history.block_projects WHERE block_id = ANY(%s) AND lower(project) <> %s",
                    (target_bids, tgt_low),
                )

    counts = {
        "block_projects_moved": len(bp_snaps),
        "context_items_moved": len(ci_snaps),
        "resolutions_moved": len(res_snaps),
        "workstreams_moved": len(ws_snaps),
        "physical_files_touched": 0,
    }
    total_moved = (
        counts["block_projects_moved"]
        + counts["context_items_moved"]
        + counts["resolutions_moved"]
        + counts["workstreams_moved"]
    )
    if total_moved == 0 and not status_snaps:
        return {"move_id": "", **counts}

    move_id = f"mv-{uuid.uuid4().hex[:16]}"
    ledger = {
        "move_id": move_id,
        "action": action,
        "source_project": src,
        "target_project": tgt,
        "workspace_key": workspace_key_str,
        "block_ids": list(block_ids or []) if action == "assign_blocks" else [],
        "created_at": ts,
        "rolled_back_at": "",
        "counts": counts,
        "snapshots": {
            "block_projects": bp_snaps,
            "context_items": ci_snaps,
            "context_project_resolutions": res_snaps,
            "continuity_workstreams": ws_snaps,
            "project_statuses": status_snaps,
        },
    }
    _put_meta(conn, DB_MOVE_PREFIX + move_id, ledger)
    return {"move_id": move_id, **counts}

def rollback_db_move(conn: Any, *, move_id: str, cleanup_rule: bool = True) -> dict[str, Any]:
    """Atomically reverse a recorded DB project migration back to its exact pre-move state."""
    mid = str(move_id or "").strip()
    if not mid:
        raise ValueError("missing_move_id")
    row = conn.execute(
        "SELECT value FROM em_history.candidate_meta WHERE key = %s",
        (DB_MOVE_PREFIX + mid,),
    ).fetchone()
    if not row:
        raise ValueError("db_move_not_found")
    ledger = json.loads(row[0] or "{}")
    if ledger.get("rolled_back_at"):
        raise ValueError("db_move_already_rolled_back")

    now = _utc_now()
    tgt = str(ledger.get("target_project") or "")
    src = str(ledger.get("source_project") or "")
    action = str(ledger.get("action") or "")
    snaps = ledger.get("snapshots") or {}

    if action == "split_messages":
        src_bid = str(ledger.get("source_block_id") or "")
        new_bid = str(ledger.get("new_block_id") or "")
        moved_ords = [int(x) for x in (ledger.get("moved_ordinals") or [])]
        if not src_bid or not new_bid:
            raise ValueError("invalid_split_move_ledger")
        src_exists = conn.execute("SELECT 1 FROM em_history.blocks WHERE block_id = %s", (src_bid,)).fetchone()
        if not src_exists:
            raise ValueError("source_block_missing")
        cur = conn.execute(
            "INSERT INTO em_history.messages "
            "(block_id, ordinal, role, content, recorded_at, archive_id, message_index, attachments, embedding) "
            "SELECT %s, ordinal, role, content, recorded_at, archive_id, message_index, attachments, embedding "
            "FROM em_history.messages WHERE block_id = %s "
            "ON CONFLICT (block_id, ordinal) DO NOTHING",
            (src_bid, new_bid),
        )
        restored_msgs = int(cur.rowcount or 0)
        conn.execute("DELETE FROM em_history.messages WHERE block_id = %s", (new_bid,))
        conn.execute("DELETE FROM em_history.block_projects WHERE block_id = %s", (new_bid,))
        conn.execute("DELETE FROM em_history.blocks WHERE block_id = %s", (new_bid,))
        conn.execute("DELETE FROM em_history.candidate_meta WHERE key = %s", (BLOCK_OVR_PREFIX + new_bid,))
        before = ledger.get("source_block_before") or {}
        rem_stats = conn.execute(
            "SELECT COUNT(*), COUNT(*) FILTER (WHERE role = 'user'), MIN(recorded_at), MAX(recorded_at) "
            "FROM em_history.messages WHERE block_id = %s",
            (src_bid,),
        ).fetchone()
        rem_cnt = int(rem_stats[0] or 0)
        rem_turns = max(1, int(rem_stats[1] or 0)) if rem_cnt > 0 else 0
        rem_first = str(rem_stats[2] or before.get("observed_first_at") or "")
        rem_last = str(rem_stats[3] or before.get("observed_last_at") or "")
        conn.execute(
            "UPDATE em_history.blocks SET message_count = %s, turn_count = %s, "
            "observed_first_at = %s, observed_last_at = %s, ended_at = %s WHERE block_id = %s",
            (rem_cnt, rem_turns, rem_first, rem_last, rem_last, src_bid),
        )
        # Remove rolled-back ordinals from split_excluded set
        excl_row = conn.execute(
            "SELECT value FROM em_history.candidate_meta WHERE key = %s",
            (SPLIT_EXCL_PREFIX + src_bid,),
        ).fetchone()
        if excl_row:
            try:
                ex_data = json.loads(excl_row[0] or "{}")
                cur_ords = [int(x) for x in (ex_data.get("ordinals") or []) if int(x) not in set(moved_ords)]
            except (ValueError, TypeError):
                cur_ords = []
            if cur_ords:
                _put_meta(conn, SPLIT_EXCL_PREFIX + src_bid, {"block_id": src_bid, "ordinals": sorted(set(cur_ords)), "updated_at": now})
            else:
                conn.execute("DELETE FROM em_history.candidate_meta WHERE key = %s", (SPLIT_EXCL_PREFIX + src_bid,))
        ledger["rolled_back_at"] = now
        _put_meta(conn, DB_MOVE_PREFIX + mid, ledger)
        restored = {
            "move_id": mid,
            "action": action,
            "source_block_id": src_bid,
            "new_block_id": new_bid,
            "target_project": tgt,
            "messages_restored": restored_msgs,
            "physical_files_touched": 0,
        }
        _record_attr_op(conn, conn.info.dbname, "rollback_db_move", mid, restored, now)
        return {"ok": True, **restored}

    # 1. Restore block_projects
    bp_restored = 0
    bp_snaps = snaps.get("block_projects") or []
    del_tgt_bids = sorted({str(x["block_id"]) for x in bp_snaps if not x.get("target_existed")})
    if del_tgt_bids and tgt:
        conn.execute(
            "DELETE FROM em_history.block_projects WHERE block_id = ANY(%s) AND project = %s",
            (del_tgt_bids, tgt),
        )
    for item in bp_snaps:
        conn.execute(
            "INSERT INTO em_history.block_projects (block_id, project, evidence) VALUES (%s, %s, %s) "
            "ON CONFLICT (block_id, project) DO NOTHING",
            (str(item["block_id"]), str(item["project"]), str(item.get("evidence") or "")),
        )
        bp_restored += 1

    # 2. Restore context_items (including status when captured by memory triage/delete moves)
    ci_restored = 0
    restored_ci_projects: set[str] = set()
    for item in (snaps.get("context_items") or []):
        orig_proj = str(item.get("project") or "")
        if orig_proj:
            restored_ci_projects.add(orig_proj)
        if "status" in item and item.get("status"):
            conn.execute(
                "UPDATE em_runtime.context_items SET project = %s, projects = %s, status = %s, updated_at = %s WHERE id = %s",
                (orig_proj, str(item.get("projects") or "[]"), str(item["status"]), now, int(item["id"])),
            )
        else:
            conn.execute(
                "UPDATE em_runtime.context_items SET project = %s, projects = %s, updated_at = %s WHERE id = %s",
                (orig_proj, str(item.get("projects") or "[]"), now, int(item["id"])),
            )
        ci_restored += 1

    # 3. Restore context_project_resolutions
    res_restored = 0
    for item in (snaps.get("context_project_resolutions") or []):
        conn.execute(
            "UPDATE em_runtime.context_project_resolutions "
            "SET resolution_state = %s, decision_source = %s, proposed_project = %s, "
            "    resolved_project = %s, method = %s, revision = revision + 1, updated_at = %s "
            "WHERE item_id = %s",
            (
                str(item.get("resolution_state") or "unresolved"),
                str(item.get("decision_source") or "automatic"),
                str(item.get("proposed_project") or ""),
                str(item.get("resolved_project") or ""),
                str(item.get("method") or ""),
                now,
                int(item["item_id"]),
            ),
        )
        res_restored += 1

    # 4. Restore continuity_workstreams
    ws_restored = 0
    for item in (snaps.get("continuity_workstreams") or []):
        conn.execute(
            "UPDATE em_runtime.continuity_workstreams SET project = %s WHERE id = %s",
            (str(item.get("project") or ""), str(item["id"])),
        )
        ws_restored += 1

    # 5. Restore project statuses & project_meta snapshots (e.g. retired empty shells)
    for st in (snaps.get("project_statuses") or []):
        p = str(st.get("project") or "")
        if not p:
            continue
        if st.get("history_status"):
            conn.execute(
                "UPDATE em_history.projects SET status = %s, updated_at = %s WHERE project = %s",
                (str(st["history_status"]), now, p),
            )
        if st.get("registry_status"):
            conn.execute(
                "UPDATE em_runtime.context_project_registry SET status = %s, updated_at = %s WHERE project = %s",
                (str(st["registry_status"]), now, p),
            )
    for pm_snap in (snaps.get("project_meta_snapshots") or []):
        pm_proj = str(pm_snap.get("project") or "").strip()
        if not pm_proj:
            continue
        if pm_snap.get("existed") and isinstance(pm_snap.get("before"), dict):
            _put_meta(conn, PROJ_META_PREFIX + pm_proj, pm_snap["before"])
        else:
            conn.execute(
                "DELETE FROM em_history.candidate_meta WHERE lower(key) = lower(%s)",
                (PROJ_META_PREFIX + pm_proj,),
            )

    # Safety invariant: if rollback restored memories or blocks back to a shell that had been
    # auto-retired by a sibling move in the same triage batch, un-retire it so restored items stay visible!
    reopen_candidates = set(restored_ci_projects)
    if src and (ci_restored > 0 or bp_restored > 0):
        reopen_candidates.add(src)
    for item in bp_snaps:
        bp_p = str(item.get("project") or "").strip()
        if bp_p:
            reopen_candidates.add(bp_p)
    for cand_p in sorted(reopen_candidates):
        _unretire_shell_if_needed(conn, cand_p, now=now)

    # 6. Clean up associated logical attribution rule when rolling back directly from audit log
    if cleanup_rule:
        if action in ("merge_alias", "sync_alias") and src:
            conn.execute("DELETE FROM em_history.candidate_meta WHERE lower(key) = lower(%s)", (MERGE_PREFIX + src,))
            conn.execute("DELETE FROM em_runtime.context_project_aliases WHERE lower(alias) = lower(%s)", (src,))
        elif action == "bind_workspace" and ledger.get("workspace_key"):
            conn.execute("DELETE FROM em_history.candidate_meta WHERE key = %s", (WS_BIND_PREFIX + str(ledger["workspace_key"]),))
        elif action == "assign_blocks" and ledger.get("block_ids"):
            keys = [BLOCK_OVR_PREFIX + str(b) for b in ledger["block_ids"]]
            conn.execute("DELETE FROM em_history.candidate_meta WHERE key = ANY(%s)", (keys,))

    ledger["rolled_back_at"] = now
    _put_meta(conn, DB_MOVE_PREFIX + mid, ledger)
    restored = {
        "move_id": mid,
        "action": action,
        "source_project": src,
        "target_project": tgt,
        "block_projects_restored": bp_restored,
        "context_items_restored": ci_restored,
        "resolutions_restored": res_restored,
        "workstreams_restored": ws_restored,
        "physical_files_touched": 0,
    }
    _record_attr_op(conn, conn.info.dbname, "rollback_db_move", mid, restored, now)
    return {"ok": True, **restored}

def count_pending_db_sync(conn: Any, state: dict[str, Any]) -> dict[str, Any]:
    """Count DB rows still stored under merged alias keys that haven't been migrated yet."""
    alias_pairs = []
    for m in (state.get("merges") or {}).values():
        if m.get("relation", "alias") != "alias":
            continue
        src = str(m.get("source_project") or "").strip()
        tgt = resolve_alias(str(m.get("target_project") or ""), state)
        if src and tgt and src.lower() != tgt.lower():
            alias_pairs.append((src, tgt))
    if not alias_pairs:
        return {"alias_count": 0, "block_projects": 0, "context_items": 0, "resolutions": 0, "workstreams": 0, "total_rows": 0}
    lows = sorted({s.lower() for s, _ in alias_pairs})
    bp_cnt = int(conn.execute("SELECT COUNT(*) FROM em_history.block_projects WHERE lower(project) = ANY(%s)", (lows,)).fetchone()[0])
    ci_cnt = int(conn.execute("SELECT COUNT(*) FROM em_runtime.context_items WHERE lower(COALESCE(project, '')) = ANY(%s)", (lows,)).fetchone()[0])
    res_cnt = int(conn.execute("SELECT COUNT(*) FROM em_runtime.context_project_resolutions WHERE lower(COALESCE(resolved_project, '')) = ANY(%s)", (lows,)).fetchone()[0])
    ws_cnt = int(conn.execute("SELECT COUNT(*) FROM em_runtime.continuity_workstreams WHERE lower(COALESCE(project, '')) = ANY(%s)", (lows,)).fetchone()[0])
    total = bp_cnt + ci_cnt + res_cnt + ws_cnt
    return {
        "alias_count": len(alias_pairs) if total > 0 else 0,
        "block_projects": bp_cnt,
        "context_items": ci_cnt,
        "resolutions": res_cnt,
        "workstreams": ws_cnt,
        "total_rows": total,
    }

def sync_existing_merges(conn: Any) -> dict[str, Any]:
    """Sync all already-configured alias merge rules into PG business tables with reversible audit entries."""
    state = load_attribution_state(conn)
    now = _utc_now()
    moves = []
    totals = {"block_projects_moved": 0, "context_items_moved": 0, "resolutions_moved": 0, "workstreams_moved": 0, "physical_files_touched": 0}
    for m in sorted((state.get("merges") or {}).values(), key=lambda x: str(x.get("source_project") or "").lower()):
        if m.get("relation", "alias") != "alias":
            continue
        src = str(m.get("source_project") or "").strip()
        tgt = resolve_alias(str(m.get("target_project") or ""), state)
        if not src or not tgt or src.lower() == tgt.lower():
            continue
        res = _sync_db_project_move(conn, action="sync_alias", source_project=src, target_project=tgt, now=now)
        if res.get("move_id"):
            moves.append(res)
            for k in ("block_projects_moved", "context_items_moved", "resolutions_moved", "workstreams_moved"):
                totals[k] += int(res.get(k) or 0)
    if moves:
        _record_attr_op(conn, conn.info.dbname, "sync_existing_merges", "all_aliases", {"move_count": len(moves), **totals}, now)
    return {"ok": True, "move_count": len(moves), "moves": moves, "db_sync": totals}
