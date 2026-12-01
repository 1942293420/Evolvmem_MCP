"""Destructive DB/CAS project purge and orphan physical archive cleanup."""
from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Any

from evolvmem.history_pg.archive_native import data_directory
from evolvmem.history_pg.project_attribution_purge_plan import _plan_project_purge
from evolvmem.history_pg.project_attribution_state import (
    BLOCK_OVR_PREFIX,
    FINGERPRINT_PREFIX,
    MERGE_PREFIX,
    PROJ_META_PREFIX,
    REPO_BIND_PREFIX,
    SPLIT_EXCL_PREFIX,
    WS_BIND_PREFIX,
    _record_attr_op,
    _utc_now,
)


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
