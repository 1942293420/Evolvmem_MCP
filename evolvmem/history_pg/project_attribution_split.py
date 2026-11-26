"""Split and batch-split session block messages into new or existing projects."""
from __future__ import annotations

import hashlib
import json
import re
from typing import Any
import uuid

from evolvmem.history_pg.project_attribution_ops import assign_blocks, create_project
from evolvmem.history_pg.project_attribution_shells import (
    _attach_shell_retire_to_move,
    _maybe_retire_empty_unconfirmed_shell,
)
from evolvmem.history_pg.project_attribution_state import (
    BLOCK_OVR_PREFIX,
    DB_MOVE_PREFIX,
    SPLIT_EXCL_PREFIX,
    _put_meta,
    _record_attr_op,
    _utc_now,
    _valid_project,
    ensure_project_registered,
    load_attribution_state,
    resolve_alias,
)


def _derive_split_title(rows: list[tuple[Any, ...]], fallback_title: str) -> str:
    """Derive a clean readable title from the first user/non-empty message in a split segment."""
    chosen = ""
    for _ord, role, content, _rec, _aid, _att in rows:
        txt = str(content or "").strip()
        if not txt:
            continue
        # Strip leading XML wrappers like <skill>...</skill> or <heartbeat>...</heartbeat>
        cleaned = re.sub(r"<[a-zA-Z0-9_:-]+[^>]*>[\s\S]*?</[a-zA-Z0-9_:-]+>", " ", txt)
        cleaned = re.sub(r"\s+", " ", cleaned).strip()
        if not cleaned:
            cleaned = re.sub(r"\s+", " ", txt).strip()
        if role == "user" and cleaned:
            chosen = cleaned
            break
        if not chosen and cleaned:
            chosen = cleaned
    if not chosen:
        chosen = fallback_title or "拆分会话片段"
    snippet = chosen[:68].strip()
    return f"[拆分] {snippet}"

def split_block_messages(
    conn: Any,
    *,
    source_block_id: str,
    ordinals: list[int],
    target_project: str,
    title: str = "",
) -> dict[str, Any]:
    """Split selected messages out of a session block into a target project (or move whole block if all selected).

    Atomically moves rows in em_history.messages + creates a real em_history.blocks segment bound to target_project,
    records excluded ordinals so live sync never resurrects moved rows, and writes a 1-click reversible db_move ledger.
    Physical CAS archive files are never modified.
    """
    src_bid = str(source_block_id or "").strip()
    if not src_bid:
        raise ValueError("missing_source_block_id")
    clean_ords: list[int] = []
    seen_ords: set[int] = set()
    for raw in ordinals or []:
        try:
            val = int(raw)
        except (ValueError, TypeError):
            continue
        if val >= 0 and val not in seen_ords:
            seen_ords.add(val)
            clean_ords.append(val)
    clean_ords.sort()
    if not clean_ords:
        raise ValueError("empty_ordinals")

    state = load_attribution_state(conn)
    tgt = resolve_alias(_valid_project(target_project), state)

    blk_row = conn.execute(
        "SELECT block_id, adapter, kind, family_key, native_session_id, native_device_id, native_id_evidence, "
        "       title, message_count, turn_count, attachment_recovered, attachment_missing, "
        "       observed_first_at, observed_last_at, ended_at, coverage_state, coverage_json, "
        "       source_archive_ids, failed_archive_ids, projects, block_json, block_sha256, device_id "
        "FROM em_history.blocks WHERE block_id = %s FOR UPDATE",
        (src_bid,),
    ).fetchone()
    if not blk_row:
        raise ValueError(f"block_not_found:{src_bid}")

    all_ord_rows = conn.execute(
        "SELECT ordinal FROM em_history.messages WHERE block_id = %s ORDER BY ordinal",
        (src_bid,),
    ).fetchall()
    all_ords = [int(r[0]) for r in all_ord_rows]
    if not all_ords:
        raise ValueError("source_block_has_no_messages")
    all_ord_set = set(all_ords)
    valid_ords = [o for o in clean_ords if o in all_ord_set]
    if not valid_ords:
        raise ValueError("ordinals_not_found_in_block")

    # If user selected ALL remaining messages in this block, move the whole block cleanly without creating an empty shell
    if len(valid_ords) >= len(all_ords):
        whole_res = assign_blocks(conn, block_ids=[src_bid], target_project=tgt, reason="move_all_messages")
        return {
            "ok": True,
            "mode": "moved_whole_block",
            "source_block_id": src_bid,
            "new_block_id": src_bid,
            "target_project": tgt,
            "moved_count": len(valid_ords),
            "remaining_count": 0,
            "db_sync": {
                **(whole_res.get("db_sync") or {}),
                "messages_moved": len(valid_ords),
                "physical_files_touched": 0,
            },
        }

    sel_rows = conn.execute(
        "SELECT ordinal, role, content, recorded_at, archive_id, attachments "
        "FROM em_history.messages WHERE block_id = %s AND ordinal = ANY(%s) ORDER BY ordinal",
        (src_bid, valid_ords),
    ).fetchall()
    if not sel_rows:
        raise ValueError("ordinals_not_found_in_block")

    now = _utc_now()
    ensure_project_registered(conn, tgt, now_iso=now)
    new_bid = f"split-{uuid.uuid4().hex[:12]}"

    custom_title = str(title or "").strip()[:160]
    seg_title = custom_title or _derive_split_title(sel_rows, str(blk_row[7] or ""))
    sel_ts = [str(r[3] or "") for r in sel_rows if str(r[3] or "").strip()]
    seg_first = min(sel_ts) if sel_ts else str(blk_row[12] or now)
    seg_last = max(sel_ts) if sel_ts else str(blk_row[13] or now)
    seg_msg_cnt = len(sel_rows)
    seg_turn_cnt = max(1, sum(1 for r in sel_rows if str(r[1] or "") == "user"))
    seg_aids = sorted({int(r[4]) for r in sel_rows if r[4] is not None})
    if not seg_aids:
        try:
            seg_aids = json.loads(blk_row[17] or "[]")
        except (ValueError, TypeError):
            seg_aids = []
    seg_att_rec = 0
    seg_att_mis = 0
    for r in sel_rows:
        try:
            atts = json.loads(r[5] or "[]")
        except (ValueError, TypeError):
            atts = []
        if isinstance(atts, list):
            for a in atts:
                if isinstance(a, dict):
                    if a.get("status") == "recovered":
                        seg_att_rec += 1
                    elif a.get("status") == "missing":
                        seg_att_mis += 1

    seg_block_json = json.dumps({
        "split_from_block_id": src_bid,
        "split_from_title": str(blk_row[7] or ""),
        "source_native_session_id": str(blk_row[4] or ""),
        "source_ordinals": valid_ords,
        "split_at": now,
    }, ensure_ascii=False)
    seg_sha = hashlib.sha256(f"{new_bid}:{src_bid}:{valid_ords}".encode()).hexdigest()

    # Create new real block in em_history.blocks (native_session_id="" avoids fork-tree collision with source block)
    conn.execute(
        "INSERT INTO em_history.blocks ("
        "  block_id, adapter, kind, family_key, native_session_id, native_device_id, native_id_evidence, "
        "  title, message_count, turn_count, attachment_recovered, attachment_missing, "
        "  observed_first_at, observed_last_at, ended_at, coverage_state, coverage_json, "
        "  source_archive_ids, failed_archive_ids, projects, block_json, block_sha256, device_id"
        ") VALUES ("
        "  %s, %s, 'split_segment', %s, '', %s, %s, "
        "  %s, %s, %s, %s, %s, "
        "  %s, %s, %s, 'complete', '{}', "
        "  %s, '[]', %s, %s, %s, %s"
        ")",
        (
            new_bid, str(blk_row[1] or "codex"), str(blk_row[3] or src_bid),
            str(blk_row[5] or ""), seg_title[:80],
            seg_title, seg_msg_cnt, seg_turn_cnt, seg_att_rec, seg_att_mis,
            seg_first, seg_last, seg_last,
            json.dumps(seg_aids), json.dumps([tgt], ensure_ascii=False),
            seg_block_json, seg_sha, str(blk_row[22] or ""),
        ),
    )

    # Atomically move selected message rows (preserving ordinal, archive_id, message_index, attachments, search_tsv, embedding)
    conn.execute(
        "INSERT INTO em_history.messages "
        "(block_id, ordinal, role, content, recorded_at, archive_id, message_index, attachments, embedding) "
        "SELECT %s, ordinal, role, content, recorded_at, archive_id, message_index, attachments, embedding "
        "FROM em_history.messages WHERE block_id = %s AND ordinal = ANY(%s)",
        (new_bid, src_bid, valid_ords),
    )
    conn.execute(
        "DELETE FROM em_history.messages WHERE block_id = %s AND ordinal = ANY(%s)",
        (src_bid, valid_ords),
    )

    # Recompute remaining stats on source block WITHOUT altering block_sha256 (keeps verified workspace_path valid!)
    rem_stats = conn.execute(
        "SELECT COUNT(*), COUNT(*) FILTER (WHERE role = 'user'), MIN(recorded_at), MAX(recorded_at) "
        "FROM em_history.messages WHERE block_id = %s",
        (src_bid,),
    ).fetchone()
    rem_cnt = int(rem_stats[0] or 0)
    rem_turns = max(1, int(rem_stats[1] or 0)) if rem_cnt > 0 else 0
    rem_first = str(rem_stats[2] or blk_row[12] or "")
    rem_last = str(rem_stats[3] or blk_row[13] or "")
    conn.execute(
        "UPDATE em_history.blocks SET message_count = %s, turn_count = %s, "
        "observed_first_at = %s, observed_last_at = %s, ended_at = %s WHERE block_id = %s",
        (rem_cnt, rem_turns, rem_first, rem_last, rem_last, src_bid),
    )

    # Attribute new block to target_project in both block_projects and block_override
    conn.execute(
        "INSERT INTO em_history.block_projects (block_id, project, evidence) VALUES (%s, %s, 'attribution:split_messages') "
        "ON CONFLICT (block_id, project) DO NOTHING",
        (new_bid, tgt),
    )
    _put_meta(conn, BLOCK_OVR_PREFIX + new_bid, {
        "block_id": new_bid,
        "project": tgt,
        "reason": "split_messages",
        "split_from": src_bid,
        "updated_at": now,
    })

    # Record excluded ordinals on source block so live_history_sync never resurrects split-out messages
    prev_excl: list[int] = []
    excl_row = conn.execute(
        "SELECT value FROM em_history.candidate_meta WHERE key = %s",
        (SPLIT_EXCL_PREFIX + src_bid,),
    ).fetchone()
    if excl_row:
        try:
            prev_excl = [int(x) for x in (json.loads(excl_row[0] or "{}").get("ordinals") or [])]
        except (ValueError, TypeError):
            prev_excl = []
    _put_meta(conn, SPLIT_EXCL_PREFIX + src_bid, {
        "block_id": src_bid,
        "ordinals": sorted(set(prev_excl) | set(valid_ords)),
        "updated_at": now,
    })

    # Write reversible db_move audit ledger
    move_id = f"mv-{uuid.uuid4().hex[:16]}"
    counts = {
        "block_projects_moved": 1,
        "context_items_moved": 0,
        "resolutions_moved": 0,
        "workstreams_moved": 0,
        "messages_moved": seg_msg_cnt,
        "physical_files_touched": 0,
    }
    ledger = {
        "move_id": move_id,
        "action": "split_messages",
        "source_project": "",
        "source_block_id": src_bid,
        "source_block_title": str(blk_row[7] or ""),
        "new_block_id": new_bid,
        "new_block_title": seg_title,
        "target_project": tgt,
        "moved_ordinals": valid_ords,
        "source_block_before": {
            "message_count": int(blk_row[8] or 0),
            "turn_count": int(blk_row[9] or 0),
            "observed_first_at": str(blk_row[12] or ""),
            "observed_last_at": str(blk_row[13] or ""),
            "ended_at": str(blk_row[14] or ""),
        },
        "created_at": now,
        "rolled_back_at": "",
        "counts": counts,
    }
    _put_meta(conn, DB_MOVE_PREFIX + move_id, ledger)
    _record_attr_op(conn, conn.info.dbname, "split_block_messages", new_bid, {
        "move_id": move_id,
        "source_block_id": src_bid,
        "new_block_id": new_bid,
        "target_project": tgt,
        "moved_count": seg_msg_cnt,
        "remaining_count": rem_cnt,
    }, now)
    return {
        "ok": True,
        "mode": "split_segment",
        "move_id": move_id,
        "source_block_id": src_bid,
        "new_block_id": new_bid,
        "new_block_title": seg_title,
        "target_project": tgt,
        "moved_count": seg_msg_cnt,
        "remaining_count": rem_cnt,
        "db_sync": {"move_id": move_id, **counts},
    }

def batch_split_block_messages(
    conn: Any,
    *,
    source_block_id: str,
    groups: list[dict[str, Any]],
) -> dict[str, Any]:
    """Atomically execute multiple AI/manual message-split groups from one session block.

    - Supports optionally creating new formal projects inline (`create_new_project=True`).
    - Validates zero ordinal overlap across groups.
    - When all remaining messages of `source_block_id` are covered across `groups`,
      schedules the largest group LAST so the main topic keeps the original block shell
      (`moved_whole_block`, preserving `native_session_id` / `block_sha256` / `workspace_path`)
      while smaller digressions split out cleanly as `split-<12hex>` segments.
    - Every moved group gets its own reversible `db_move` ledger entry (`physical_files_touched: 0`).
    """
    src_bid = str(source_block_id or "").strip()
    if not src_bid:
        raise ValueError("missing_source_block_id")
    if not isinstance(groups, list) or not groups:
        raise ValueError("empty_split_groups")

    blk_row = conn.execute(
        "SELECT block_id FROM em_history.blocks WHERE block_id = %s FOR UPDATE",
        (src_bid,),
    ).fetchone()
    if not blk_row:
        raise ValueError(f"block_not_found:{src_bid}")

    all_ord_rows = conn.execute(
        "SELECT ordinal FROM em_history.messages WHERE block_id = %s ORDER BY ordinal",
        (src_bid,),
    ).fetchall()
    all_ord_set = {int(r[0]) for r in all_ord_rows}
    if not all_ord_set:
        raise ValueError("source_block_has_no_messages")

    pre_split_projects = sorted({
        str(r[0]).strip()
        for r in conn.execute(
            "SELECT project FROM em_history.block_projects WHERE block_id = %s",
            (src_bid,),
        ).fetchall()
        if r and str(r[0] or "").strip()
    })

    state = load_attribution_state(conn)
    existing_keys_low = {
        str(k).strip().lower()
        for k in (
            set((state.get("projects") or {}).keys())
            | set((state.get("project_meta") or {}).keys())
        )
        if str(k).strip()
    }

    normalized_groups: list[dict[str, Any]] = []
    seen_ords: set[int] = set()
    created_projects: list[dict[str, Any]] = []

    for idx, g in enumerate(groups):
        if not isinstance(g, dict):
            continue
        raw_ords = g.get("ordinals") or []
        clean_ords: list[int] = []
        local_seen: set[int] = set()
        for raw_o in raw_ords:
            try:
                val = int(raw_o)
            except (ValueError, TypeError):
                continue
            if val in all_ord_set and val not in local_seen:
                if val in seen_ords:
                    raise ValueError(f"overlapping_ordinal:{val}")
                local_seen.add(val)
                seen_ords.add(val)
                clean_ords.append(val)
        clean_ords.sort()
        if not clean_ords:
            continue

        create_new = bool(g.get("create_new_project"))
        raw_target = str(g.get("target_project") or g.get("project") or "").strip()
        new_name = str(g.get("new_project_name") or g.get("display_name") or raw_target).strip()

        if create_new:
            proj_key = _valid_project(raw_target or new_name)
            if proj_key.lower() not in existing_keys_low:
                created = create_project(
                    conn,
                    project=proj_key,
                    display_name=new_name or proj_key,
                    description=str(g.get("description") or "").strip(),
                    category=str(g.get("category") or "").strip(),
                    lifecycle="active",
                )
                created_projects.append({
                    "project": created["project"],
                    "display_name": created["display_name"],
                })
                existing_keys_low.add(proj_key.lower())
            target_proj = proj_key
        else:
            target_proj = _valid_project(raw_target)

        normalized_groups.append({
            "orig_index": idx,
            "target_project": target_proj,
            "ordinals": clean_ords,
            "title": str(g.get("title") or "").strip()[:160],
        })

    if not normalized_groups:
        raise ValueError("empty_valid_split_groups")

    # If all messages of the source block are covered across multiple groups,
    # run the largest group LAST so it preserves the original block shell via moved_whole_block.
    covers_all = len(seen_ords) >= len(all_ord_set)
    ordered_groups = list(normalized_groups)
    if covers_all and len(ordered_groups) > 1:
        ordered_groups.sort(key=lambda item: (len(item["ordinals"]), item["orig_index"]))

    results: list[dict[str, Any]] = []
    move_ids: list[str] = []
    total_moved = 0
    moved_whole = False
    remaining_count = len(all_ord_set)

    for item in ordered_groups:
        res = split_block_messages(
            conn,
            source_block_id=src_bid,
            ordinals=item["ordinals"],
            target_project=item["target_project"],
            title=item["title"],
        )
        results.append(res)
        total_moved += int(res.get("moved_count") or len(item["ordinals"]))
        remaining_count = int(res.get("remaining_count") or 0)
        if res.get("mode") == "moved_whole_block":
            moved_whole = True
        mid = str(res.get("move_id") or (res.get("db_sync") or {}).get("move_id") or "").strip()
        if mid:
            move_ids.append(mid)

    retired_empty_projects: list[str] = []
    if moved_whole and pre_split_projects:
        now_retire = _utc_now()
        target_lows = {str(g["target_project"]).strip().lower() for g in ordered_groups}
        last_mid = move_ids[-1] if move_ids else ""
        for old_p in pre_split_projects:
            if old_p.lower() in target_lows:
                continue
            ret_snap = _maybe_retire_empty_unconfirmed_shell(conn, old_p, now=now_retire)
            if ret_snap:
                retired_empty_projects.append(ret_snap["project"])
                if last_mid:
                    _attach_shell_retire_to_move(conn, last_mid, ret_snap)

    return {
        "ok": True,
        "source_block_id": src_bid,
        "group_count": len(results),
        "total_messages_moved": total_moved,
        "remaining_count": remaining_count,
        "moved_whole_block": moved_whole,
        "created_projects": created_projects,
        "retired_empty_projects": retired_empty_projects,
        "move_ids": move_ids,
        "physical_files_touched": 0,
        "results": results,
    }
