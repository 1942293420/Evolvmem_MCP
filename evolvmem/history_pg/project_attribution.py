"""Unified logical project attribution layer over immutable physical history evidence."""
from __future__ import annotations

from datetime import datetime, timezone
import hashlib
import json
import re
from typing import Any
import uuid

from pathlib import Path
from evolvmem.history_pg.archive_native import ArchiveReadError, ArchiveSource, archive_path, data_directory
from evolvmem.history_pg.workspace_paths import normalize_workspace_path, workspace_key, workspace_name

ATTR_PREFIX = "project_attribution:v1:"
WS_BIND_PREFIX = "project_attribution:v1:workspace:"
MERGE_PREFIX = "project_attribution:v1:merge:"
BLOCK_OVR_PREFIX = "project_attribution:v1:block:"
REPO_BIND_PREFIX = "project_attribution:v1:repo:"
PROJ_META_PREFIX = "project_attribution:v1:project_meta:"
FINGERPRINT_PREFIX = "project_attribution:v1:fingerprints:"
DB_MOVE_PREFIX = "project_attribution:v1:db_move:"
SPLIT_EXCL_PREFIX = "project_attribution:v1:split_excluded:"
GENERIC_WS_KEY = "project_attribution:v1:generic_workspaces"
VALID_LIFECYCLES = ("active", "maintenance", "archived", "ignored")

DEFAULT_GENERIC_NAMES = frozenset({
    "", "jiangli", "asus", "users", "desktop", "documents", "downloads",
    "chatgpt", "temp", "tmp", "system32", "work", "work1", "new-chat",
    "scratch", "home",
})
DEFAULT_GENERIC_PATHS = (
    "/home/jiangli",
    "C:\\Users\\ASUS",
)

_WS_KEY_RE = re.compile(r"^workspace-[0-9a-f]{32}$")
_SHA_HEX_RE = re.compile(r"^[0-9a-f]{40}(?:[0-9a-f]{24})?$")
_NEW_CHAT_PATH_RE = re.compile(r"/Codex/\d{4}-\d{2}-\d{2}/new-chat(?:/|$)", re.IGNORECASE)
_GENERIC_BUCKET_PROJECTS = frozenset({"codex", "jiangli", "new-chat", "new-chat-2", "new-chat-3", "tmp"})


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _valid_project(project: str) -> str:
    cleaned = str(project or "").strip()
    if not cleaned or len(cleaned) > 128 or "/" in cleaned or "\\" in cleaned or ".." in cleaned or "\x00" in cleaned:
        raise ValueError("invalid_project_key")
    return cleaned


def _norm_path_cmp(path: str) -> str:
    norm = normalize_workspace_path(path)
    if not norm:
        return ""
    if len(norm) >= 2 and norm[1] == ":":
        return norm.lower()
    return norm


def is_generic_workspace(workspace_path: str, state: dict[str, Any] | None = None) -> bool:
    """Return True if workspace_path is a shared/scratch directory that must never auto-bind."""
    norm = normalize_workspace_path(workspace_path)
    if not norm:
        return True
    posix_like = norm.replace("\\", "/")
    if _NEW_CHAT_PATH_RE.search(posix_like + "/"):
        return True
    names = set(DEFAULT_GENERIC_NAMES)
    paths = {_norm_path_cmp(p) for p in DEFAULT_GENERIC_PATHS if _norm_path_cmp(p)}
    if state:
        gw = state.get("generic_workspaces") or {}
        names.update(str(x).strip().lower() for x in (gw.get("names") or ()) if str(x).strip())
        paths.update(_norm_path_cmp(str(x)) for x in (gw.get("paths") or ()) if _norm_path_cmp(str(x)))
    if _norm_path_cmp(norm) in paths:
        return True
    base = workspace_name(norm).strip().lower()
    return base in names


def load_attribution_state(conn: Any) -> dict[str, Any]:
    """Load all project_attribution:v1 rules, aliases, and project metadata."""
    meta_rows = conn.execute(
        "SELECT key, value FROM em_history.candidate_meta WHERE key LIKE %s",
        (ATTR_PREFIX + "%",),
    ).fetchall()
    alias_rows = conn.execute(
        "SELECT alias, project FROM em_runtime.context_project_aliases"
    ).fetchall()
    proj_rows = conn.execute(
        "SELECT project, display_name, status, summary FROM em_history.projects"
    ).fetchall()

    workspace_bindings: dict[str, dict[str, Any]] = {}
    merges: dict[str, dict[str, Any]] = {}
    block_overrides: dict[str, dict[str, Any]] = {}
    repo_bindings: dict[str, dict[str, Any]] = {}
    project_meta: dict[str, dict[str, Any]] = {}
    fingerprints: dict[str, list[str]] = {}
    db_moves: list[dict[str, Any]] = []
    generic_names = set(DEFAULT_GENERIC_NAMES)
    generic_paths = list(DEFAULT_GENERIC_PATHS)

    for _r in meta_rows:
        key, raw_val = (_r["key"], _r["value"]) if isinstance(_r, dict) else (_r[0], _r[1])
        try:
            data = json.loads(raw_val or "{}")
        except (ValueError, TypeError):
            data = {}
        if not isinstance(data, dict):
            data = {}
        if key.startswith(WS_BIND_PREFIX):
            wk = key[len(WS_BIND_PREFIX):]
            if wk:
                workspace_bindings[wk] = {"workspace_key": wk, **data}
        elif key.startswith(MERGE_PREFIX):
            src = str(data.get("source_project") or key[len(MERGE_PREFIX):]).strip()
            if src:
                merges[src.lower()] = {"source_project": src, **data}
        elif key.startswith(BLOCK_OVR_PREFIX):
            bid = str(data.get("block_id") or key[len(BLOCK_OVR_PREFIX):]).strip()
            if bid:
                block_overrides[bid] = {"block_id": bid, **data}
        elif key.startswith(REPO_BIND_PREFIX):
            rc = str(data.get("root_commit") or key[len(REPO_BIND_PREFIX):]).strip().lower()
            if rc:
                repo_bindings[rc] = {"root_commit": rc, **data}
        elif key.startswith(PROJ_META_PREFIX):
            pk = str(data.get("project") or key[len(PROJ_META_PREFIX):]).strip()
            if pk:
                project_meta[pk] = {"project": pk, **data}
        elif key.startswith(FINGERPRINT_PREFIX):
            pk = str(data.get("project") or key[len(FINGERPRINT_PREFIX):]).strip()
            kws = data.get("keywords") if isinstance(data.get("keywords"), list) else []
            if pk:
                fingerprints[pk] = [str(x).strip() for x in kws if str(x).strip()]
        elif key.startswith(DB_MOVE_PREFIX):
            mid = str(data.get("move_id") or key[len(DB_MOVE_PREFIX):]).strip()
            if mid:
                db_moves.append({"move_id": mid, **data})
        elif key == GENERIC_WS_KEY:
            if isinstance(data.get("names"), list):
                generic_names.update(str(x).strip().lower() for x in data["names"] if str(x).strip())
            if isinstance(data.get("paths"), list):
                for p in data["paths"]:
                    sp = str(p).strip()
                    if sp and sp not in generic_paths:
                        generic_paths.append(sp)

    aliases: dict[str, str] = {}
    for _r in alias_rows:
        alias, target = (_r["alias"], _r["project"]) if isinstance(_r, dict) else (_r[0], _r[1])
        a = str(alias or "").strip()
        t = str(target or "").strip()
        if a and t and a.lower() != t.lower():
            aliases[a.lower()] = t

    projects: dict[str, dict[str, Any]] = {}
    for _r in proj_rows:
        proj, dname, status, summary = (_r["project"], _r["display_name"], _r["status"], _r["summary"]) if isinstance(_r, dict) else (_r[0], _r[1], _r[2], _r[3])
        p = str(proj or "").strip()
        if not p:
            continue
        projects[p] = {
            "project": p,
            "display_name": str(dname or ""),
            "status": str(status or "active"),
            "summary": str(summary or ""),
        }

    db_moves.sort(key=lambda x: (str(x.get("created_at") or ""), str(x.get("move_id") or "")), reverse=True)
    return {
        "workspace_bindings": workspace_bindings,
        "merges": merges,
        "aliases": aliases,
        "block_overrides": block_overrides,
        "repo_bindings": repo_bindings,
        "project_meta": project_meta,
        "fingerprints": fingerprints,
        "db_moves": db_moves,
        "projects": projects,
        "generic_workspaces": {
            "names": sorted(n for n in generic_names if n),
            "paths": generic_paths,
        },
    }


def resolve_alias(project: str, state: dict[str, Any]) -> str:
    """Resolve alias merges and context_project_aliases to the canonical project key."""
    cur = str(project or "").strip()
    if not cur:
        return ""
    merges = state.get("merges") or {}
    aliases = state.get("aliases") or {}
    seen: set[str] = set()
    for _ in range(8):
        low = cur.lower()
        if low in seen:
            break
        seen.add(low)
        m = merges.get(low)
        if m and m.get("relation", "alias") == "alias" and str(m.get("target_project") or "").strip():
            nxt = str(m["target_project"]).strip()
            if nxt.lower() != low:
                cur = nxt
                continue
        a = aliases.get(low)
        if a and a.lower() != low:
            cur = a
            continue
        break
    return cur


def children_map(state: dict[str, Any]) -> dict[str, list[str]]:
    """Return mapping parent_project -> sorted list of direct child project keys."""
    out: dict[str, list[str]] = {}
    for m in (state.get("merges") or {}).values():
        if m.get("relation") != "child":
            continue
        src = resolve_alias(str(m.get("source_project") or ""), state)
        tgt = resolve_alias(str(m.get("target_project") or ""), state)
        if src and tgt and src != tgt:
            arr = out.setdefault(tgt, [])
            if src not in arr:
                arr.append(src)
    for arr in out.values():
        arr.sort()
    return out


def aliases_by_target(state: dict[str, Any]) -> dict[str, list[str]]:
    """Return mapping canonical_project -> sorted list of explicit alias source keys."""
    out: dict[str, list[str]] = {}
    for m in (state.get("merges") or {}).values():
        if m.get("relation", "alias") != "alias":
            continue
        src = str(m.get("source_project") or "").strip()
        tgt = resolve_alias(str(m.get("target_project") or ""), state)
        if src and tgt and src != tgt:
            arr = out.setdefault(tgt, [])
            if src not in arr:
                arr.append(src)
    for arr in out.values():
        arr.sort()
    return out


def display_name_for(project: str, state: dict[str, Any]) -> str:
    meta = (state.get("project_meta") or {}).get(project) or {}
    if str(meta.get("display_name") or "").strip():
        return str(meta["display_name"]).strip()
    row = (state.get("projects") or {}).get(project) or {}
    if str(row.get("display_name") or "").strip():
        return str(row["display_name"]).strip()
    return project


def _is_generic_legacy_project(name: str) -> bool:
    low = name.strip().lower()
    return low in _GENERIC_BUCKET_PROJECTS or low.startswith("archive-topic-")


def resolve_block_attribution(
    block: dict[str, Any],
    legacy_projects: list[str],
    state: dict[str, Any],
) -> tuple[list[str], str]:
    """Resolve canonical project keys and attribution source without mutating physical evidence."""
    bid = str(block.get("block_id") or "")
    overrides = state.get("block_overrides") or {}
    if bid in overrides:
        tgt = resolve_alias(str(overrides[bid].get("project") or ""), state)
        if tgt:
            return [tgt], "block_override"

    ws_path = str(block.get("workspace_path") or "")
    ws_keys = [k for k in (block.get("projects") or []) if _WS_KEY_RE.fullmatch(str(k))]
    if ws_path and not is_generic_workspace(ws_path, state):
        wk = ws_keys[0] if ws_keys else workspace_key(ws_path)
        bind = (state.get("workspace_bindings") or {}).get(wk)
        if bind and str(bind.get("project") or "").strip():
            tgt = resolve_alias(str(bind["project"]), state)
            if tgt:
                return [tgt], "workspace_binding"

    raw_list = [str(p or "").strip() for p in (legacy_projects or []) if str(p or "").strip()]
    if raw_list:
        concrete_raw = [p for p in raw_list if not _is_generic_legacy_project(p)]
        chosen_raw = concrete_raw or raw_list
        resolved: list[str] = []
        aliased = False
        for rp in chosen_raw:
            cp = resolve_alias(rp, state)
            if cp:
                if cp != rp:
                    aliased = True
                if cp not in resolved:
                    resolved.append(cp)
        if resolved:
            return resolved, ("project_alias" if aliased else "direct_project")

    return [], "unassigned"


def ensure_project_registered(
    conn: Any,
    project: str,
    *,
    display_name: str = "",
    now_iso: str | None = None,
) -> str:
    """Idempotently ensure canonical project exists in registry and em_history.projects."""
    proj = _valid_project(project)
    now = now_iso or _utc_now()
    dname = str(display_name or "").strip()
    conn.execute(
        "INSERT INTO em_runtime.context_project_registry (project, status, revision, created_at, updated_at, display_name) "
        "VALUES (%s, 'active', 1, %s, %s, %s) "
        "ON CONFLICT (project) DO UPDATE SET "
        "status = 'active', updated_at = EXCLUDED.updated_at, "
        "display_name = CASE WHEN EXCLUDED.display_name <> '' THEN EXCLUDED.display_name ELSE em_runtime.context_project_registry.display_name END",
        (proj, now, now, dname or proj),
    )
    conn.execute(
        "INSERT INTO em_history.projects (project, display_name, status, revision, created_at, updated_at) "
        "VALUES (%s, %s, 'active', 1, %s, %s) "
        "ON CONFLICT (project) DO UPDATE SET "
        "status = 'active', updated_at = EXCLUDED.updated_at, "
        "display_name = CASE WHEN %s <> '' THEN %s ELSE em_history.projects.display_name END",
        (proj, dname, now, now, dname, dname),
    )
    return proj


def _record_attr_op(conn: Any, dbname: str, action: str, target_key: str, payload: dict[str, Any], now: str) -> str:
    req_id = f"attr-{uuid.uuid4().hex}"
    fp = hashlib.sha256(json.dumps({"action": action, "target": target_key, **payload}, sort_keys=True, ensure_ascii=False).encode()).hexdigest()
    res_json = json.dumps({"ok": True, "action": action, "target": target_key, **payload}, ensure_ascii=False)
    conn.execute(
        "INSERT INTO em_history.management_operations (request_id, fingerprint, result, created_at) VALUES (%s, %s, %s, %s)",
        (req_id, fp, res_json, now),
    )
    conn.execute(
        "INSERT INTO em_runtime.cutover_write_journal (library_key, request_id, actor_id, op_type, target_table, target_key, payload) "
        "VALUES (%s, %s, 'console', %s, 'candidate_meta', %s, %s::jsonb) ON CONFLICT DO NOTHING",
        (dbname, req_id, f"project_attr_{action}", target_key, json.dumps(payload, ensure_ascii=False)),
    )
    return req_id


def _put_meta(conn: Any, key: str, payload: dict[str, Any]) -> None:
    conn.execute(
        "INSERT INTO em_history.candidate_meta (key, value) VALUES (%s, %s) "
        "ON CONFLICT (key) DO UPDATE SET value = EXCLUDED.value",
        (key, json.dumps(payload, ensure_ascii=False, sort_keys=True)),
    )


def ensure_generic_workspaces(
    conn: Any,
    *,
    names: list[str] | None = None,
    paths: list[str] | None = None,
) -> dict[str, Any]:
    state = load_attribution_state(conn)
    cur = state["generic_workspaces"]
    merged_names = sorted({n.strip().lower() for n in ([*cur["names"], *(names or [])]) if n and n.strip()})
    merged_paths: list[str] = []
    seen_p: set[str] = set()
    for p in [*cur["paths"], *(paths or [])]:
        sp = str(p).strip()
        cmp_p = _norm_path_cmp(sp)
        if sp and cmp_p and cmp_p not in seen_p:
            seen_p.add(cmp_p)
            merged_paths.append(sp)
    payload = {"names": merged_names, "paths": merged_paths, "updated_at": _utc_now()}
    _put_meta(conn, GENERIC_WS_KEY, payload)
    return {"ok": True, **payload}




def _valid_lifecycle(lifecycle: str | None, default: str = "active") -> str:
    val = str(lifecycle or default).strip().lower()
    if val not in VALID_LIFECYCLES:
        raise ValueError("invalid_project_lifecycle")
    return val


def _db_status_for_lifecycle(lifecycle: str) -> str:
    return "archived" if lifecycle in ("archived", "ignored") else "active"


def _load_proj_meta(conn: Any, project: str) -> dict[str, Any]:
    row = conn.execute(
        "SELECT value FROM em_history.candidate_meta WHERE key = %s",
        (PROJ_META_PREFIX + project,),
    ).fetchone()
    if not row:
        return {}
    try:
        data = json.loads(row[0] or "{}")
        return data if isinstance(data, dict) else {}
    except (ValueError, TypeError):
        return {}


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




def _resolve_archive_disk_path(
    *,
    aid: int,
    payload_path: str,
    payload_sha: str,
    cas_sha: str,
    manifest_sha: str,
    content_sha: str,
    logical_bytes: int | None,
    cas_root: Path | str | None,
    data_dir: Path | str | None,
    namespace: str,
) -> Path | None:
    """Resolve a physical archive blob path strictly confined under cas_root or data_dir/session_archives."""
    if not cas_root and not data_dir:
        return None
    cas_p = Path(cas_root).expanduser().resolve() if cas_root else None
    ddir = data_directory(data_dir)
    if payload_path and cas_p is not None:
        try:
            probe = ArchiveSource(
                aid,
                payload_path,
                payload_sha or cas_sha or content_sha,
                manifest_sha256=manifest_sha or "",
                content_sha256=content_sha or (Path(payload_path).stem if Path(payload_path).suffix == ".evm3" else ""),
                logical_bytes=logical_bytes,
            )
            resolved = archive_path(probe, cas_root=cas_p, data_dir=ddir, namespace=namespace)
            if resolved.is_file():
                return resolved
        except ArchiveReadError:
            pass
    # Fallback confined check for legacy cas_blob_sha256 or session_archives/<path>
    if payload_path:
        raw_p = Path(payload_path)
        for root_dir, allow_sub in ((ddir / "session_archives", False), (cas_p, True)):
            if root_dir is None:
                continue
            try:
                cand = (raw_p if raw_p.is_absolute() else (ddir / raw_p if not allow_sub else root_dir / raw_p)).resolve()
                if cand.is_relative_to(root_dir.resolve()) and cand.is_file():
                    return cand
            except OSError:
                continue
    sha = (cas_sha or "").lower()
    if cas_p is not None and re.fullmatch(r"[0-9a-f]{64}", sha):
        for parent in (Path(sha[:2]) / sha[2:4], Path(sha[:2])):
            for suffix in (".jsonl", ".jsonl.gz", "", ".gz"):
                cand = (cas_p / parent / (sha + suffix)).resolve()
                if cand.is_relative_to(cas_p) and cand.is_file():
                    return cand
    return None


def _plan_project_purge(
    conn: Any,
    *,
    projects: list[str],
    cas_root: Path | str | None = None,
    data_dir: Path | str | None = None,
    namespace: str = "",
) -> dict[str, Any]:
    """Compute exact exclusive vs shared blast radius for permanently purging one or more projects."""
    clean_projs: list[str] = []
    seen_p: set[str] = set()
    for raw in projects or []:
        p = _valid_project(raw)
        if p.lower() not in seen_p:
            seen_p.add(p.lower())
            clean_projs.append(p)
    if not clean_projs:
        raise ValueError("empty_projects")

    state = load_attribution_state(conn)
    amap = aliases_by_target(state)
    cmap = children_map(state)

    # HARD SAFETY GUARD 1: Never silently expand a merged alias into its target project during purge!
    canonical_targets: list[str] = []
    canon_seen: set[str] = set()
    for p in clean_projs:
        cp = resolve_alias(p, state)
        if cp.lower() != p.lower():
            raise ValueError(f"cannot_purge_merged_alias:{p}->{cp}")
        if cp.lower() not in canon_seen:
            canon_seen.add(cp.lower())
            canonical_targets.append(cp)

    # HARD SAFETY GUARD 2: Never allow batch-purging a formal (managed) project alongside other projects!
    pmeta_low = {str(k).strip().lower(): v for k, v in (state.get("project_meta") or {}).items() if isinstance(v, dict)}
    formal_targets = [cp for cp in canonical_targets if bool((pmeta_low.get(cp.lower()) or {}).get("managed"))]
    if len(canonical_targets) > 1 and formal_targets:
        raise ValueError("cannot_batch_purge_formal_project:" + ",".join(formal_targets))

    blocking_children: dict[str, list[str]] = {}
    for cp in canonical_targets:
        kids = [c for c in cmap.get(cp, []) if c.lower() not in canon_seen]
        if kids:
            blocking_children[cp] = kids

    all_keys_set: set[str] = set()
    for p in clean_projs:
        all_keys_set.add(p)
    for cp in canonical_targets:
        all_keys_set.add(cp)
        for al in amap.get(cp, []):
            all_keys_set.add(al)
    target_lows = sorted({k.lower() for k in all_keys_set if k})
    target_low_set = set(target_lows)

    # Bound workspaces that point exclusively to target_lows
    bound_ws_keys = sorted({
        wk for wk, bind in (state.get("workspace_bindings") or {}).items()
        if resolve_alias(str(bind.get("project") or ""), state).lower() in target_low_set
    })
    bound_repo_keys = sorted({
        rc for rc, bind in (state.get("repo_bindings") or {}).items()
        if resolve_alias(str(bind.get("project") or ""), state).lower() in target_low_set
    })

    # Candidate blocks: from block_projects + block_overrides + bound workspaces
    cand_bids: set[str] = set()
    for r in conn.execute("SELECT DISTINCT block_id FROM em_history.block_projects WHERE lower(project) = ANY(%s)", (target_lows,)).fetchall():
        cand_bids.add(str(r[0]))
    for bid, ovr in (state.get("block_overrides") or {}).items():
        if resolve_alias(str(ovr.get("project") or ""), state).lower() in target_low_set:
            cand_bids.add(str(bid))
    if bound_ws_keys:
        for r in conn.execute(
            "SELECT substring(key FROM 32) FROM em_history.candidate_meta WHERE key LIKE %s AND value = ANY(%s)",
            ("workspace_projection:v1:folder:%", bound_ws_keys),
        ).fetchall():
            if r[0]:
                cand_bids.add(str(r[0]))

    # Keep only blocks that actually exist in em_history.blocks
    existing_bids = sorted({
        str(r[0])
        for r in conn.execute("SELECT block_id FROM em_history.blocks WHERE block_id = ANY(%s)", (sorted(cand_bids),)).fetchall()
    }) if cand_bids else []

    exclusive_bids: list[str] = []
    shared_bids: list[str] = []
    if existing_bids:
        other_bp = {
            str(r[0])
            for r in conn.execute(
                "SELECT DISTINCT block_id FROM em_history.block_projects WHERE block_id = ANY(%s) AND lower(project) <> ALL(%s)",
                (existing_bids, target_lows),
            ).fetchall()
        }
        for bid in existing_bids:
            # If block has an explicit override to another surviving project, treat as shared/not ours
            ovr = (state.get("block_overrides") or {}).get(bid)
            if ovr and resolve_alias(str(ovr.get("project") or ""), state).lower() not in target_low_set:
                shared_bids.append(bid)
            elif bid in other_bp:
                shared_bids.append(bid)
            else:
                exclusive_bids.append(bid)

    msg_count = int(
        conn.execute("SELECT COUNT(*) FROM em_history.messages WHERE block_id = ANY(%s)", (exclusive_bids,)).fetchone()[0]
    ) if exclusive_bids else 0

    # Context items: exclusive vs shared
    like_pats = [f"%{t}%" for t in target_lows]
    ci_rows = conn.execute(
        "SELECT ci.id, ci.project, ci.projects, COALESCE(r.resolved_project, '') "
        "FROM em_runtime.context_items ci "
        "LEFT JOIN em_runtime.context_project_resolutions r ON r.item_id = ci.id "
        "WHERE lower(COALESCE(ci.project, '')) = ANY(%s) "
        "   OR lower(COALESCE(r.resolved_project, '')) = ANY(%s) "
        "   OR (COALESCE(ci.projects, '') <> '' AND COALESCE(ci.projects, '') <> '[]' AND lower(ci.projects) LIKE ANY(%s))",
        (target_lows, target_lows, like_pats),
    ).fetchall()
    exclusive_item_ids: list[int] = []
    shared_item_ids: list[int] = []
    for iid, cp_val, ps_val, rp_val in ci_rows:
        cp_l = str(cp_val or "").strip().lower()
        rp_l = str(rp_val or "").strip().lower()
        if (cp_l in target_low_set or not cp_l) and (rp_l in target_low_set or not rp_l):
            exclusive_item_ids.append(int(iid))
        else:
            shared_item_ids.append(int(iid))

    # Continuity workstreams
    ws_ids = [
        str(r[0])
        for r in conn.execute(
            "SELECT id FROM em_runtime.continuity_workstreams WHERE lower(COALESCE(project, '')) = ANY(%s)",
            (target_lows,),
        ).fetchall()
    ]

    # Candidate archive IDs: from exclusive blocks + session_archives directly tagged with target_lows
    cand_aids: set[int] = set()
    if exclusive_bids:
        for r in conn.execute(
            "SELECT DISTINCT archive_id FROM em_history.messages WHERE block_id = ANY(%s) AND archive_id IS NOT NULL",
            (exclusive_bids,),
        ).fetchall():
            cand_aids.add(int(r[0]))
        for r in conn.execute(
            "SELECT DISTINCT archive_id FROM em_history.sources WHERE block_id = ANY(%s)",
            (exclusive_bids,),
        ).fetchall():
            cand_aids.add(int(r[0]))
        for r in conn.execute(
            "SELECT source_archive_ids FROM em_history.blocks WHERE block_id = ANY(%s)",
            (exclusive_bids,),
        ).fetchall():
            try:
                for x in json.loads(r[0] or "[]"):
                    cand_aids.add(int(x))
            except (ValueError, TypeError):
                pass
    for r in conn.execute(
        "SELECT id FROM em_runtime.session_archives WHERE lower(COALESCE(project, '')) = ANY(%s)",
        (target_lows,),
    ).fetchall():
        cand_aids.add(int(r[0]))

    # Exclude any archive_id still referenced by surviving blocks, surviving messages, or surviving context_sources
    exclusive_aids: list[int] = []
    if cand_aids:
        cand_aid_list = sorted(cand_aids)
        kept_by_msgs = {
            int(r[0])
            for r in conn.execute(
                "SELECT DISTINCT archive_id FROM em_history.messages WHERE archive_id = ANY(%s) AND NOT (block_id = ANY(%s))",
                (cand_aid_list, exclusive_bids or [""]),
            ).fetchall()
        }
        kept_by_srcs = {
            int(r[0])
            for r in conn.execute(
                "SELECT DISTINCT archive_id FROM em_history.sources WHERE archive_id = ANY(%s) AND NOT (block_id = ANY(%s))",
                (cand_aid_list, exclusive_bids or [""]),
            ).fetchall()
        }
        kept_by_ctx = {
            int(r[0])
            for r in conn.execute(
                "SELECT DISTINCT archive_id FROM em_runtime.context_sources WHERE archive_id = ANY(%s) AND NOT (item_id = ANY(%s))",
                (cand_aid_list, exclusive_item_ids or [-1]),
            ).fetchall()
        }
        protected_aids = kept_by_msgs | kept_by_srcs | kept_by_ctx
        exclusive_aids = [aid for aid in cand_aid_list if aid not in protected_aids]

    # Collect physical archive file candidates for preview & post-commit orphan deletion
    phys_candidates: list[dict[str, Any]] = []
    phys_seen_paths: set[str] = set()
    phys_bytes = 0
    if exclusive_aids:
        sa_rows = conn.execute(
            "SELECT a.id, COALESCE(a.payload_path,''), COALESCE(a.payload_sha256,''), COALESCE(a.cas_blob_sha256,''), "
            "       COALESCE(st.manifest_sha256,''), COALESCE(st.content_sha256,''), st.logical_bytes "
            "FROM em_runtime.session_archives a "
            "LEFT JOIN em_runtime.session_archive_storage st ON st.archive_id = a.id "
            "WHERE a.id = ANY(%s)",
            (exclusive_aids,),
        ).fetchall()
        for aid, ppath, psha, csha, msha, cntsha, lbytes in sa_rows:
            resolved = _resolve_archive_disk_path(
                aid=int(aid),
                payload_path=str(ppath),
                payload_sha=str(psha),
                cas_sha=str(csha),
                manifest_sha=str(msha),
                content_sha=str(cntsha),
                logical_bytes=int(lbytes) if lbytes is not None else None,
                cas_root=cas_root,
                data_dir=data_dir,
                namespace=namespace,
            )
            if resolved is not None:
                s_path = str(resolved)
                if s_path not in phys_seen_paths:
                    phys_seen_paths.add(s_path)
                    try:
                        fsize = int(resolved.stat().st_size)
                    except OSError:
                        fsize = 0
                    phys_bytes += fsize
                    phys_candidates.append({
                        "path": s_path,
                        "payload_path": str(ppath),
                        "cas_sha": str(csha),
                        "content_sha": str(cntsha),
                        "manifest_sha": str(msha),
                        "bytes": fsize,
                    })

    # Determine whether high-risk typing confirmation is required (managed formal project or >=10 blocks or >=20 memories)
    is_high_risk = False
    for cp in canonical_targets:
        pm = pmeta_low.get(cp.lower()) or {}
        if pm.get("managed") or pm.get("explicit"):
            is_high_risk = True
    if len(exclusive_bids) >= 10 or len(exclusive_item_ids) >= 20:
        is_high_risk = True

    return {
        "projects": canonical_targets,
        "display_names": [display_name_for(cp, state) for cp in canonical_targets],
        "target_keys": sorted(all_keys_set),
        "target_lows": target_lows,
        "blocking_children": blocking_children,
        "bound_ws_keys": bound_ws_keys,
        "bound_repo_keys": bound_repo_keys,
        "exclusive_block_ids": exclusive_bids,
        "shared_block_ids": shared_bids,
        "exclusive_item_ids": exclusive_item_ids,
        "shared_item_ids": shared_item_ids,
        "workstream_ids": ws_ids,
        "exclusive_archive_ids": exclusive_aids,
        "physical_candidates": phys_candidates,
        "is_high_risk": is_high_risk,
        "counts": {
            "projects": len(canonical_targets),
            "aliases": max(0, len(all_keys_set) - len(canonical_targets)),
            "exclusive_blocks": len(exclusive_bids),
            "shared_blocks_unlinked": len(shared_bids),
            "messages": msg_count,
            "context_items": len(exclusive_item_ids),
            "workstreams": len(ws_ids),
            "session_archives": len(exclusive_aids),
            "workspace_bindings": len(bound_ws_keys),
            "repo_bindings": len(bound_repo_keys),
            "physical_files": len(phys_candidates),
            "physical_bytes": phys_bytes,
        },
    }


def purge_project_preview(
    conn: Any,
    *,
    projects: list[str],
    cas_root: Path | str | None = None,
    data_dir: Path | str | None = None,
    namespace: str = "",
) -> dict[str, Any]:
    """Read-only dry-run preview of permanently deleting one or more projects and their exclusive source data."""
    plan = _plan_project_purge(conn, projects=projects, cas_root=cas_root, data_dir=data_dir, namespace=namespace)
    return {
        "ok": True,
        "projects": plan["projects"],
        "display_names": plan["display_names"],
        "target_keys": plan["target_keys"],
        "blocking_children": plan["blocking_children"],
        "can_purge": not bool(plan["blocking_children"]),
        "is_high_risk": plan["is_high_risk"],
        "counts": plan["counts"],
    }


def purge_project_db(
    conn: Any,
    *,
    projects: list[str],
    confirm_token: str = "",
    cas_root: Path | str | None = None,
    data_dir: Path | str | None = None,
    namespace: str = "",
) -> dict[str, Any]:
    """Permanently delete one or more projects and all exclusive DB source data in one atomic transaction.

    Shared blocks and archives referenced by other surviving projects are strictly preserved (only unlinked).
    Returns physical_candidates for safe post-commit orphan file cleanup.
    """
    plan = _plan_project_purge(conn, projects=projects, cas_root=cas_root, data_dir=data_dir, namespace=namespace)
    if plan["blocking_children"]:
        raise ValueError("project_has_child_projects")
    tok = str(confirm_token or "").strip()
    if plan["is_high_risk"]:
        expected = plan["projects"][0] if len(plan["projects"]) == 1 else "DELETE"
        if tok != expected:
            raise ValueError("confirm_token_mismatch")
    else:
        if tok not in ("CONFIRM_PURGE", "DELETE", *plan["projects"]):
            raise ValueError("confirm_token_required")

    now = _utc_now()
    target_lows = plan["target_lows"]
    target_low_set = set(target_lows)
    excl_bids = plan["exclusive_block_ids"]
    shared_bids = plan["shared_block_ids"]
    excl_items = plan["exclusive_item_ids"]
    ws_ids = plan["workstream_ids"]
    excl_aids = plan["exclusive_archive_ids"]

    # 1. Continuity workstreams & FK-dependent tables (continuity_focus has NO cascade!)
    conn.execute("DELETE FROM em_runtime.continuity_focus WHERE lower(COALESCE(project,'')) = ANY(%s)", (target_lows,))
    if ws_ids:
        conn.execute("DELETE FROM em_runtime.continuity_focus WHERE workstream_id = ANY(%s)", (ws_ids,))
        conn.execute("DELETE FROM em_runtime.continuity_events WHERE workstream_id = ANY(%s)", (ws_ids,))
        conn.execute("DELETE FROM em_runtime.lan_session_backfills WHERE workstream_id = ANY(%s)", (ws_ids,))
        conn.execute("DELETE FROM em_runtime.lan_workspace_bindings WHERE workstream_id = ANY(%s)", (ws_ids,))
        conn.execute("DELETE FROM em_history.project_board_sync_state WHERE workstream_id = ANY(%s)", (ws_ids,))
        conn.execute("DELETE FROM em_runtime.continuity_workstreams WHERE id = ANY(%s)", (ws_ids,))
    conn.execute("DELETE FROM em_history.project_board_sync_state WHERE lower(COALESCE(project,'')) = ANY(%s)", (target_lows,))

    # 2. Context items (cascades context_layers, context_project_resolutions, context_sources, lan_publications)
    if excl_items:
        conn.execute("DELETE FROM em_runtime.context_items WHERE id = ANY(%s)", (excl_items,))
    # Scrub deleted project keys from shared context_items.projects JSON arrays
    if plan["shared_item_ids"]:
        for iid, ps_raw in conn.execute(
            "SELECT id, projects FROM em_runtime.context_items WHERE id = ANY(%s)",
            (plan["shared_item_ids"],),
        ).fetchall():
            try:
                arr = json.loads(ps_raw or "[]")
            except (ValueError, TypeError):
                arr = None
            if isinstance(arr, list):
                cleaned = [x for x in arr if str(x or "").strip().lower() not in target_low_set]
                conn.execute(
                    "UPDATE em_runtime.context_items SET projects = %s, updated_at = %s WHERE id = %s",
                    (json.dumps(cleaned, ensure_ascii=False), now, int(iid)),
                )

    # 3. Exclusive history blocks & messages; unlink shared blocks only
    if excl_bids:
        conn.execute("DELETE FROM em_history.messages WHERE block_id = ANY(%s)", (excl_bids,))
        conn.execute("DELETE FROM em_history.sources WHERE block_id = ANY(%s)", (excl_bids,))
        conn.execute("DELETE FROM em_history.recovery_sources WHERE block_id = ANY(%s)", (excl_bids,))
        conn.execute("DELETE FROM em_history.blocks WHERE block_id = ANY(%s)", (excl_bids,))
        meta_del_keys = []
        for bid in excl_bids:
            meta_del_keys.extend([
                BLOCK_OVR_PREFIX + bid,
                SPLIT_EXCL_PREFIX + bid,
                "workspace_projection:v1:block:" + bid,
                "workspace_projection:v1:folder:" + bid,
            ])
        conn.execute("DELETE FROM em_history.candidate_meta WHERE key = ANY(%s)", (meta_del_keys,))
    if shared_bids:
        conn.execute(
            "DELETE FROM em_history.block_projects WHERE block_id = ANY(%s) AND lower(project) = ANY(%s)",
            (shared_bids, target_lows),
        )

    # 4. Exclusive source session_archives & uploads (cascades conversation_history, storage, holds, exclusions)
    conn.execute("DELETE FROM em_runtime.task_history_grants WHERE lower(COALESCE(project,'')) = ANY(%s)", (target_lows,))
    if excl_aids:
        conn.execute("DELETE FROM em_history.exceptions WHERE archive_id = ANY(%s)", (excl_aids,))
        conn.execute("DELETE FROM em_runtime.task_history_grants WHERE archive_id = ANY(%s)", (excl_aids,))
        # Capture (device_id, session_id, sha256) from uploads to be deleted so orphaned heads can be cleaned
        head_keys = conn.execute(
            "SELECT DISTINCT device_id, session_id, sha256 FROM em_runtime.lan_session_uploads "
            "WHERE archive_id = ANY(%s) OR lower(COALESCE(project,'')) = ANY(%s)",
            (excl_aids, target_lows),
        ).fetchall()
        conn.execute(
            "DELETE FROM em_runtime.lan_session_uploads WHERE archive_id = ANY(%s) OR lower(COALESCE(project,'')) = ANY(%s)",
            (excl_aids, target_lows),
        )
        for dev_id, sess_id, sha in head_keys:
            still_up = conn.execute(
                "SELECT 1 FROM em_runtime.lan_session_uploads WHERE device_id = %s AND session_id = %s AND sha256 = %s LIMIT 1",
                (dev_id, sess_id, sha),
            ).fetchone()
            if not still_up:
                conn.execute(
                    "DELETE FROM em_runtime.lan_session_heads WHERE device_id = %s AND session_id = %s AND sha256 = %s",
                    (dev_id, sess_id, sha),
                )
        conn.execute("DELETE FROM em_runtime.session_archives WHERE id = ANY(%s)", (excl_aids,))
    else:
        conn.execute("DELETE FROM em_runtime.lan_session_uploads WHERE lower(COALESCE(project,'')) = ANY(%s)", (target_lows,))

    # 5. Project registry, aliases, workspace bindings, trash & attribution metadata
    conn.execute(
        "DELETE FROM em_runtime.context_project_aliases WHERE lower(project) = ANY(%s) OR lower(alias) = ANY(%s)",
        (target_lows, target_lows),
    )
    conn.execute("DELETE FROM em_runtime.context_project_workspace_bindings WHERE lower(project) = ANY(%s)", (target_lows,))
    conn.execute("DELETE FROM em_runtime.context_project_registry WHERE lower(project) = ANY(%s)", (target_lows,))
    conn.execute("DELETE FROM em_history.projects WHERE lower(project) = ANY(%s)", (target_lows,))
    conn.execute("DELETE FROM em_history.recovery_reconciliation WHERE lower(project) = ANY(%s)", (target_lows,))
    conn.execute(
        "DELETE FROM em_history.management_trash WHERE lower(COALESCE(project,'')) = ANY(%s) "
        "OR (kind = 'project' AND lower(key) = ANY(%s))",
        (target_lows, target_lows),
    )
    # Clean attribution rules in candidate_meta
    proj_meta_keys: list[str] = []
    for k in plan["target_keys"]:
        proj_meta_keys.extend([PROJ_META_PREFIX + k, FINGERPRINT_PREFIX + k, MERGE_PREFIX + k])
    for wk in plan["bound_ws_keys"]:
        proj_meta_keys.append(WS_BIND_PREFIX + wk)
    for rc in plan["bound_repo_keys"]:
        proj_meta_keys.append(REPO_BIND_PREFIX + rc)
    if proj_meta_keys:
        conn.execute("DELETE FROM em_history.candidate_meta WHERE lower(key) = ANY(%s)", ([x.lower() for x in proj_meta_keys],))

    summary = {
        "projects": plan["projects"],
        "display_names": plan["display_names"],
        "deleted_counts": plan["counts"],
    }
    _record_attr_op(conn, conn.info.dbname, "purge_project", ",".join(plan["projects"])[:120], summary, now)
    return {
        "ok": True,
        **summary,
        "physical_candidates": plan["physical_candidates"],
    }


def unlink_orphan_physical_archives(
    cfg: Any,
    primary_dbname: str,
    candidates: list[dict[str, Any]],
    *,
    data_dir: Path | str | None = None,
) -> dict[str, int]:
    """After DB commit, unlink physical blob files ONLY if zero references remain across ALL configured user DBs."""
    if not candidates:
        return {"files_deleted": 0, "bytes_freed": 0, "files_skipped": 0}
    cas_root = Path(cfg.cas_root).expanduser().resolve() if getattr(cfg, "cas_root", None) else None
    ddir = data_directory(data_dir)
    sa_dir = (ddir / "session_archives").resolve()

    # Check ALL configured history DBs so cross-user shared CAS blobs are NEVER unlinked!
    dbs_to_check = [primary_dbname]
    for db in (getattr(cfg, "user_history_dbs", None) or {}).values():
        if db and db not in dbs_to_check:
            dbs_to_check.append(db)

    p_paths = sorted({c["payload_path"] for c in candidates if c.get("payload_path")})
    shas = sorted({s for c in candidates for s in (c.get("cas_sha"), c.get("content_sha"), c.get("manifest_sha")) if s})

    still_ref_paths: set[str] = set()
    still_ref_shas: set[str] = set()
    for db in dbs_to_check:
        try:
            with cfg.connect(db, role_kind="reader") as rconn:
                if p_paths:
                    for r in rconn.execute("SELECT DISTINCT payload_path FROM em_runtime.session_archives WHERE payload_path = ANY(%s)", (p_paths,)).fetchall():
                        if r[0]:
                            still_ref_paths.add(str(r[0]))
                if shas:
                    for r in rconn.execute(
                        "SELECT DISTINCT cas_blob_sha256 FROM em_runtime.session_archives WHERE cas_blob_sha256 = ANY(%s)",
                        (shas,),
                    ).fetchall():
                        if r[0]:
                            still_ref_shas.add(str(r[0]))
                    for r in rconn.execute(
                        "SELECT DISTINCT content_sha256, manifest_sha256 FROM em_runtime.session_archive_storage "
                        "WHERE content_sha256 = ANY(%s) OR manifest_sha256 = ANY(%s)",
                        (shas, shas),
                    ).fetchall():
                        if r[0]:
                            still_ref_shas.add(str(r[0]))
                        if r[1]:
                            still_ref_shas.add(str(r[1]))
        except Exception:
            # Fail-safe: if another DB can't be checked, skip unlinking shared legacy blobs!
            return {"files_deleted": 0, "bytes_freed": 0, "files_skipped": len(candidates)}

    deleted = 0
    freed = 0
    skipped = 0
    for c in candidates:
        if c.get("payload_path") and c["payload_path"] in still_ref_paths:
            skipped += 1
            continue
        if any(c.get(k) and c[k] in still_ref_shas for k in ("cas_sha", "content_sha", "manifest_sha")):
            skipped += 1
            continue
        try:
            fpath = Path(c["path"]).resolve()
            allowed = (cas_root is not None and fpath.is_relative_to(cas_root)) or fpath.is_relative_to(sa_dir)
            if not allowed or not fpath.is_file():
                skipped += 1
                continue
            fsize = int(fpath.stat().st_size)
            fpath.unlink()
            deleted += 1
            freed += fsize
        except OSError:
            skipped += 1
    return {"files_deleted": deleted, "bytes_freed": freed, "files_skipped": skipped}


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
