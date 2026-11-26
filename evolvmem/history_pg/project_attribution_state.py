"""Core constants, state loading, alias resolution, and metadata helpers for project attribution."""
from __future__ import annotations

from datetime import datetime, timezone
import hashlib
import json
import re
from typing import Any
import uuid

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
