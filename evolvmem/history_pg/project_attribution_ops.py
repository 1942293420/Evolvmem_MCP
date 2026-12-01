"""Project creation, rename, lifecycle update, workspace/repo binding, and merge/unmerge."""
from __future__ import annotations

import json
from typing import Any
import uuid

from evolvmem.history_pg.project_attribution_db_sync import _sync_db_project_move, rollback_db_move
from evolvmem.history_pg.project_attribution_state import (
    BLOCK_OVR_PREFIX,
    FINGERPRINT_PREFIX,
    MERGE_PREFIX,
    PROJ_META_PREFIX,
    REPO_BIND_PREFIX,
    VALID_LIFECYCLES,
    WS_BIND_PREFIX,
    _SHA_HEX_RE,
    _WS_KEY_RE,
    _db_status_for_lifecycle,
    _load_proj_meta,
    _put_meta,
    _record_attr_op,
    _utc_now,
    _valid_lifecycle,
    _valid_project,
    ensure_project_registered,
    is_generic_workspace,
    load_attribution_state,
    resolve_alias,
)
from evolvmem.history_pg.workspace_paths import normalize_workspace_path, workspace_key


def bind_workspace(
    conn: Any,
    *,
    workspace_key_str: str,
    target_project: str,
    workspace_path: str = "",
    source: str = "manual",
    allow_generic: bool = False,
) -> dict[str, Any]:
    wk = str(workspace_key_str or "").strip()
    if not _WS_KEY_RE.fullmatch(wk):
        raise ValueError("invalid_workspace_key")
    state = load_attribution_state(conn)
    target = resolve_alias(_valid_project(target_project), state)
    norm_path = normalize_workspace_path(workspace_path) if workspace_path else ""
    if not norm_path:
        # Look up verified path from candidate_meta if not supplied
        row = conn.execute(
            "SELECT m.value FROM em_history.candidate_meta f "
            "JOIN em_history.candidate_meta m ON m.key = 'workspace_projection:v1:block:' || substring(f.key FROM 32) "
            "WHERE f.key LIKE %s AND f.value = %s LIMIT 1",
            ("workspace_projection:v1:folder:%", wk),
        ).fetchone()
        if row:
            try:
                norm_path = normalize_workspace_path(json.loads(row[0] or "{}").get("workspace_path"))
            except (ValueError, TypeError):
                norm_path = ""
    if norm_path and not allow_generic and is_generic_workspace(norm_path, state):
        raise ValueError("generic_workspace_cannot_bind")
    now = _utc_now()
    ensure_project_registered(conn, target, now_iso=now)
    payload = {
        "workspace_key": wk,
        "workspace_path": norm_path,
        "project": target,
        "source": str(source or "manual"),
        "updated_at": now,
    }
    _put_meta(conn, WS_BIND_PREFIX + wk, payload)
    db_sync = _sync_db_project_move(conn, action="bind_workspace", target_project=target, workspace_key_str=wk, now=now)
    _record_attr_op(conn, conn.info.dbname, "bind_workspace", wk, {**payload, "db_sync": db_sync}, now)
    return {"ok": True, **payload, "db_sync": db_sync}

def unbind_workspace(conn: Any, *, workspace_key_str: str) -> dict[str, Any]:
    wk = str(workspace_key_str or "").strip()
    if not _WS_KEY_RE.fullmatch(wk):
        raise ValueError("invalid_workspace_key")
    now = _utc_now()
    state = load_attribution_state(conn)
    rolled = None
    for mv in (state.get("db_moves") or []):
        if not mv.get("rolled_back_at") and mv.get("action") == "bind_workspace" and mv.get("workspace_key") == wk:
            rolled = rollback_db_move(conn, move_id=mv["move_id"], cleanup_rule=False)
            break
    conn.execute("DELETE FROM em_history.candidate_meta WHERE key = %s", (WS_BIND_PREFIX + wk,))
    _record_attr_op(conn, conn.info.dbname, "unbind_workspace", wk, {"workspace_key": wk, "rolled_back": rolled}, now)
    return {"ok": True, "workspace_key": wk, "rolled_back": rolled}

def _would_cycle(source: str, target: str, relation: str, state: dict[str, Any]) -> bool:
    if source.lower() == target.lower():
        return True
    if relation == "alias":
        # Check if following aliases or merges from target ever loops back to source
        cur = target
        seen: set[str] = {source.lower()}
        for _ in range(8):
            low = cur.lower()
            if low in seen:
                return True
            seen.add(low)
            m = (state.get("merges") or {}).get(low)
            if m and str(m.get("target_project") or "").strip():
                cur = str(m["target_project"]).strip()
                continue
            a = (state.get("aliases") or {}).get(low)
            if a:
                cur = a
                continue
            break
    else:
        # child relation: walk upward from target through merges to ensure source is not an ancestor
        cur = target
        seen_c: set[str] = {source.lower()}
        for _ in range(8):
            low = cur.lower()
            if low in seen_c:
                return True
            seen_c.add(low)
            m = (state.get("merges") or {}).get(low)
            if m and str(m.get("target_project") or "").strip():
                cur = str(m["target_project"]).strip()
                continue
            break
    return False

def merge_project(
    conn: Any,
    *,
    source_project: str,
    target_project: str,
    relation: str = "alias",
) -> dict[str, Any]:
    rel = str(relation or "alias").strip().lower()
    if rel not in ("alias", "child"):
        raise ValueError("invalid_merge_relation")
    src = _valid_project(source_project)
    state = load_attribution_state(conn)
    tgt = resolve_alias(_valid_project(target_project), state)
    if _would_cycle(src, tgt, rel, state):
        raise ValueError("project_merge_cycle")

    now = _utc_now()
    ensure_project_registered(conn, tgt, now_iso=now)
    if rel == "child":
        ensure_project_registered(conn, src, now_iso=now)
    payload = {
        "source_project": src,
        "target_project": tgt,
        "relation": rel,
        "updated_at": now,
    }
    _put_meta(conn, MERGE_PREFIX + src, payload)
    db_sync = {"move_id": "", "block_projects_moved": 0, "context_items_moved": 0, "resolutions_moved": 0, "workstreams_moved": 0, "physical_files_touched": 0}
    if rel == "alias":
        conn.execute(
            "INSERT INTO em_runtime.context_project_aliases (alias, project, revision, created_at, updated_at) "
            "VALUES (%s, %s, 1, %s, %s) "
            "ON CONFLICT (alias) DO UPDATE SET project = EXCLUDED.project, "
            "revision = em_runtime.context_project_aliases.revision + 1, updated_at = EXCLUDED.updated_at",
            (src, tgt, now, now),
        )
        db_sync = _sync_db_project_move(conn, action="merge_alias", source_project=src, target_project=tgt, now=now)
    else:
        conn.execute(
            "DELETE FROM em_runtime.context_project_aliases WHERE lower(alias) = lower(%s)",
            (src,),
        )
    _record_attr_op(conn, conn.info.dbname, "merge_project", src, {**payload, "db_sync": db_sync}, now)
    return {"ok": True, **payload, "db_sync": db_sync}

def unmerge_project(conn: Any, *, source_project: str) -> dict[str, Any]:
    src = _valid_project(source_project)
    now = _utc_now()
    row = conn.execute(
        "SELECT key, value FROM em_history.candidate_meta WHERE lower(key) = lower(%s)",
        (MERGE_PREFIX + src,),
    ).fetchone()
    prev_rel = "alias"
    prev_tgt = ""
    if row:
        try:
            d = json.loads(row[1] or "{}")
            prev_rel = str(d.get("relation") or "alias")
            prev_tgt = str(d.get("target_project") or "")
        except (ValueError, TypeError):
            pass
        conn.execute("DELETE FROM em_history.candidate_meta WHERE key = %s", (row[0],))
    if prev_rel == "alias":
        if prev_tgt:
            conn.execute(
                "DELETE FROM em_runtime.context_project_aliases WHERE lower(alias) = lower(%s) AND project = %s",
                (src, prev_tgt),
            )
        else:
            conn.execute(
                "DELETE FROM em_runtime.context_project_aliases WHERE lower(alias) = lower(%s)",
                (src,),
            )
    rolled = None
    if prev_rel == "alias":
        state = load_attribution_state(conn)
        for mv in (state.get("db_moves") or []):
            if not mv.get("rolled_back_at") and mv.get("action") in ("merge_alias", "sync_alias") and str(mv.get("source_project") or "").lower() == src.lower():
                rolled = rollback_db_move(conn, move_id=mv["move_id"], cleanup_rule=False)
                break
    _record_attr_op(conn, conn.info.dbname, "unmerge_project", src, {"source_project": src, "rolled_back": rolled}, now)
    return {"ok": True, "source_project": src, "rolled_back": rolled}

def assign_blocks(
    conn: Any,
    *,
    block_ids: list[str],
    target_project: str,
    reason: str = "manual",
) -> dict[str, Any]:
    clean_ids = sorted({str(b or "").strip() for b in (block_ids or []) if str(b or "").strip()})
    if not clean_ids:
        raise ValueError("missing_block_ids")
    state = load_attribution_state(conn)
    tgt = resolve_alias(_valid_project(target_project), state)
    found = {
        str(r[0])
        for r in conn.execute("SELECT block_id FROM em_history.blocks WHERE block_id = ANY(%s)", (clean_ids,)).fetchall()
    }
    missing = [b for b in clean_ids if b not in found]
    if missing:
        raise ValueError(f"block_not_found:{missing[0]}")
    now = _utc_now()
    ensure_project_registered(conn, tgt, now_iso=now)
    for bid in clean_ids:
        payload = {"block_id": bid, "project": tgt, "reason": str(reason or "manual"), "updated_at": now}
        _put_meta(conn, BLOCK_OVR_PREFIX + bid, payload)
    db_sync = _sync_db_project_move(conn, action="assign_blocks", target_project=tgt, block_ids=clean_ids, now=now)
    _record_attr_op(conn, conn.info.dbname, "assign_blocks", tgt, {"block_ids": clean_ids, "project": tgt, "reason": reason, "db_sync": db_sync}, now)
    return {"ok": True, "project": tgt, "count": len(clean_ids), "block_ids": clean_ids, "db_sync": db_sync}

def unassign_blocks(conn: Any, *, block_ids: list[str]) -> dict[str, Any]:
    clean_ids = sorted({str(b or "").strip() for b in (block_ids or []) if str(b or "").strip()})
    if not clean_ids:
        raise ValueError("missing_block_ids")
    now = _utc_now()
    state = load_attribution_state(conn)
    id_set = set(clean_ids)
    for mv in (state.get("db_moves") or []):
        if not mv.get("rolled_back_at") and mv.get("action") == "assign_blocks":
            mv_bids = set(mv.get("block_ids") or [])
            if mv_bids and mv_bids <= id_set:
                rollback_db_move(conn, move_id=mv["move_id"], cleanup_rule=False)
    keys = [BLOCK_OVR_PREFIX + bid for bid in clean_ids]
    conn.execute("DELETE FROM em_history.candidate_meta WHERE key = ANY(%s)", (keys,))
    conn.execute(
        "DELETE FROM em_history.block_projects WHERE block_id = ANY(%s) AND evidence LIKE %s",
        (clean_ids, "attribution:%"),
    )
    _record_attr_op(conn, conn.info.dbname, "unassign_blocks", clean_ids[0], {"block_ids": clean_ids}, now)
    return {"ok": True, "count": len(clean_ids), "block_ids": clean_ids}

def bind_repo(
    conn: Any,
    *,
    root_commit: str,
    target_project: str,
    remote_hint: str = "",
) -> dict[str, Any]:
    rc = str(root_commit or "").strip().lower()
    if not _SHA_HEX_RE.fullmatch(rc):
        raise ValueError("invalid_repo_root_commit")
    state = load_attribution_state(conn)
    tgt = resolve_alias(_valid_project(target_project), state)
    now = _utc_now()
    ensure_project_registered(conn, tgt, now_iso=now)
    payload = {"root_commit": rc, "project": tgt, "remote_hint": str(remote_hint or "").strip(), "updated_at": now}
    _put_meta(conn, REPO_BIND_PREFIX + rc, payload)
    _record_attr_op(conn, conn.info.dbname, "bind_repo", rc, payload, now)
    return {"ok": True, **payload}

def rename_project(conn: Any, *, project: str, display_name: str) -> dict[str, Any]:
    proj = _valid_project(project)
    dname = str(display_name or "").strip()
    if not dname or len(dname) > 128:
        raise ValueError("invalid_display_name")
    now = _utc_now()
    prev = _load_proj_meta(conn, proj)
    ensure_project_registered(conn, proj, display_name=dname, now_iso=now)
    payload = {**prev, "project": proj, "display_name": dname, "updated_at": now}
    _put_meta(conn, PROJ_META_PREFIX + proj, payload)
    _record_attr_op(conn, conn.info.dbname, "rename_project", proj, payload, now)
    return {"ok": True, **payload}

def create_project(
    conn: Any,
    *,
    project: str,
    display_name: str = "",
    description: str = "",
    category: str = "",
    lifecycle: str = "active",
    parent_project: str = "",
) -> dict[str, Any]:
    proj = _valid_project(project)
    dname = str(display_name or "").strip()
    desc = str(description or "").strip()[:1000]
    cat = str(category or "").strip()[:64]
    lc = _valid_lifecycle(lifecycle, "active")
    db_st = _db_status_for_lifecycle(lc)
    now = _utc_now()
    ensure_project_registered(conn, proj, display_name=dname, now_iso=now)
    conn.execute(
        "UPDATE em_history.projects SET status = %s, summary = %s, updated_at = %s WHERE project = %s",
        (db_st, desc, now, proj),
    )
    conn.execute(
        "UPDATE em_runtime.context_project_registry SET status = %s, updated_at = %s WHERE project = %s",
        (db_st, now, proj),
    )
    meta = {
        "project": proj,
        "display_name": dname or proj,
        "description": desc,
        "category": cat,
        "lifecycle": lc,
        "managed": True,
        "explicit": True,
        "updated_at": now,
    }
    _put_meta(conn, PROJ_META_PREFIX + proj, meta)
    parent_clean = str(parent_project or "").strip()
    if parent_clean and parent_clean.lower() != proj.lower():
        merge_project(conn, source_project=proj, target_project=parent_clean, relation="child")
    _record_attr_op(conn, conn.info.dbname, "create_project", proj, meta, now)
    return {"ok": True, **meta}

def update_project(
    conn: Any,
    *,
    project: str,
    display_name: str | None = None,
    description: str | None = None,
    category: str | None = None,
    lifecycle: str | None = None,
    managed: bool | None = None,
    parent_project: str | None = None,
) -> dict[str, Any]:
    proj = _valid_project(project)
    now = _utc_now()
    prev = _load_proj_meta(conn, proj)
    row = conn.execute(
        "SELECT display_name, status, summary FROM em_history.projects WHERE project = %s",
        (proj,),
    ).fetchone()
    cur_dname = str(prev.get("display_name") or (row[0] if row else "") or proj).strip()
    cur_desc = str(prev.get("description") if "description" in prev else (row[2] if row else "") or "").strip()
    cur_cat = str(prev.get("category") or "").strip()
    cur_lc = str(prev.get("lifecycle") or ("archived" if (row and row[1] == "archived") else "active")).strip().lower()
    if cur_lc not in VALID_LIFECYCLES:
        cur_lc = "active"

    next_dname = cur_dname if display_name is None else str(display_name).strip()
    if not next_dname or len(next_dname) > 128:
        raise ValueError("invalid_display_name")
    next_desc = cur_desc if description is None else str(description).strip()[:1000]
    next_cat = cur_cat if category is None else str(category).strip()[:64]
    next_lc = cur_lc if lifecycle is None else _valid_lifecycle(lifecycle, cur_lc)
    next_managed = bool(prev.get("managed", prev.get("explicit", False))) if managed is None else bool(managed)
    db_st = _db_status_for_lifecycle(next_lc)

    ensure_project_registered(conn, proj, display_name=next_dname, now_iso=now)
    conn.execute(
        "UPDATE em_history.projects SET display_name = %s, status = %s, summary = %s, updated_at = %s WHERE project = %s",
        (next_dname, db_st, next_desc, now, proj),
    )
    conn.execute(
        "UPDATE em_runtime.context_project_registry SET display_name = %s, status = %s, updated_at = %s WHERE project = %s",
        (next_dname, db_st, now, proj),
    )
    meta = {
        **prev,
        "project": proj,
        "display_name": next_dname,
        "description": next_desc,
        "category": next_cat,
        "lifecycle": next_lc,
        "managed": next_managed,
        "explicit": bool(prev.get("explicit") or next_managed),
        "updated_at": now,
    }
    _put_meta(conn, PROJ_META_PREFIX + proj, meta)

    if parent_project is not None:
        parent_clean = str(parent_project or "").strip()
        if not parent_clean:
            existing_m = conn.execute(
                "SELECT value FROM em_history.candidate_meta WHERE lower(key) = lower(%s)",
                (MERGE_PREFIX + proj,),
            ).fetchone()
            if existing_m:
                try:
                    if json.loads(existing_m[0] or "{}").get("relation") == "child":
                        unmerge_project(conn, source_project=proj)
                except (ValueError, TypeError):
                    pass
        elif parent_clean.lower() != proj.lower():
            merge_project(conn, source_project=proj, target_project=parent_clean, relation="child")

    _record_attr_op(conn, conn.info.dbname, "update_project", proj, meta, now)
    return {"ok": True, **meta}

def batch_update_projects(
    conn: Any,
    *,
    projects: list[str],
    managed: bool | None = None,
    lifecycle: str | None = None,
    category: str | None = None,
) -> dict[str, Any]:
    clean = []
    seen: set[str] = set()
    for raw in projects or []:
        p = str(raw or "").strip()
        if p and p.lower() not in seen:
            seen.add(p.lower())
            clean.append(p)
    if not clean:
        raise ValueError("empty_projects")
    results = [
        update_project(conn, project=p, managed=managed, lifecycle=lifecycle, category=category)
        for p in clean
    ]
    return {"ok": True, "count": len(results), "projects": clean, "results": results}

def set_project_fingerprints(
    conn: Any,
    *,
    project: str,
    keywords: list[str],
) -> dict[str, Any]:
    state = load_attribution_state(conn)
    tgt = resolve_alias(_valid_project(project), state)
    clean_kws: list[str] = []
    seen: set[str] = set()
    for raw in keywords or []:
        kw = str(raw or "").strip()
        if len(kw) < 2 or len(kw) > 120:
            continue
        low = kw.lower()
        if low not in seen:
            seen.add(low)
            clean_kws.append(kw)
    now = _utc_now()
    ensure_project_registered(conn, tgt, now_iso=now)
    payload = {"project": tgt, "keywords": clean_kws, "updated_at": now}
    _put_meta(conn, FINGERPRINT_PREFIX + tgt, payload)
    _record_attr_op(conn, conn.info.dbname, "set_fingerprints", tgt, payload, now)
    return {"ok": True, **payload}
