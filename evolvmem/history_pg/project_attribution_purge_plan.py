"""Dry-run planning for project history purge and archive path resolution."""
from __future__ import annotations

import json
from pathlib import Path
import re
from typing import Any

from evolvmem.history_pg.archive_native import ArchiveReadError, ArchiveSource, archive_path, data_directory
from evolvmem.history_pg.project_attribution_state import (
    _valid_project,
    aliases_by_target,
    children_map,
    display_name_for,
    load_attribution_state,
    resolve_alias,
)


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
