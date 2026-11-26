"""Unified logical business-project projection over immutable physical history."""
from __future__ import annotations

import json
import re
from typing import Any
from urllib.parse import unquote

from evolvmem.history_pg.project_attribution import (
    aliases_by_target,
    assign_blocks,
    bind_workspace,
    children_map,
    create_project,
    display_name_for,
    is_generic_workspace,
    load_attribution_state,
    merge_project,
    purge_project_db,
    purge_project_preview,
    rename_project,
    batch_update_projects,
    count_pending_db_sync,
    resolve_alias,
    resolve_block_attribution,
    rollback_db_move,
    set_project_fingerprints,
    batch_split_block_messages,
    batch_triage_blocks,
    batch_triage_memories,
    retire_empty_project,
    split_block_messages,
    sync_existing_merges,
    unassign_blocks,
    unbind_workspace,
    unlink_orphan_physical_archives,
    unmerge_project,
    update_project,
)
from evolvmem.history_pg.ai_session_classifier import (
    classify_project_blocks_snapshot,
    classify_project_memories_snapshot,
    classify_session_block_snapshot,
    load_block_classification_context,
    load_blocks_classification_context,
    load_memories_classification_context,
)
from evolvmem.history_pg.workspace_paths import workspace_name
from evolvmem.history_pg.workspace_views import WorkspaceHistoryReader, _THREAD_FIELDS

_ADAPTER_ORIGIN_LABELS = {
    "kimi": "Kimi 会话",
    "dsh": "DSH 会话",
    "claude": "Claude 会话",
}


class UnifiedProjectHistoryReader(WorkspaceHistoryReader):
    """Aggregate scattered folders, aliases, and overrides into canonical business projects."""

    def __init__(self, *args: Any, include_children: bool = False, **kwargs: Any) -> None:
        self._include_children = bool(include_children)
        self._owner_user_id = str(kwargs.get("user_id") or "").strip()
        super().__init__(*args, **kwargs)

    def _load_state_and_trashed(self, conn: Any) -> tuple[dict[str, Any], set[str]]:
        state = load_attribution_state(conn)
        trashed = {
            str(r[0])
            for r in conn.execute(
                "SELECT COALESCE(NULLIF(project, ''), key) FROM em_history.management_trash WHERE kind = 'project'"
            ).fetchall()
            if r and r[0]
        }
        return state, trashed

    @staticmethod
    def _origin_name(block: dict[str, Any]) -> str:
        ws_path = str(block.get("workspace_path") or "")
        if ws_path:
            return workspace_name(ws_path) or ws_path
        adapter = str(block.get("adapter") or "").strip().lower()
        if adapter in _ADAPTER_ORIGIN_LABELS:
            return _ADAPTER_ORIGIN_LABELS[adapter]
        return "无可靠目录"

    def _attributed_blocks(
        self,
        *,
        apply_dates: bool = True,
        include_all_trash: bool = False,
        focus_block: str | None = None,
    ) -> tuple[list[dict[str, Any]], dict[str, Any], set[str]]:
        raw_blocks = self._blocks(
            include_workspace_trash=include_all_trash,
            include_all_trash=include_all_trash,
            include_memberships=True,
            apply_dates=False,
            focus_block=focus_block,
        )
        with self._cfg.connect(self._dbname, role_kind="reader") as conn:
            state, trashed = self._load_state_and_trashed(conn)

        out: list[dict[str, Any]] = []
        for b in raw_blocks:
            blk = dict(b)
            origin_ws_keys = list(blk.get("projects") or [])
            origin_ws_key = origin_ws_keys[0] if origin_ws_keys else ""
            origin_ws_path = str(blk.get("workspace_path") or "")
            origin_ws_name = self._origin_name(blk)
            legacy_projs = list(blk.get("legacy_projects") or [])
            canonical_projs, attr_source = resolve_block_attribution(blk, legacy_projs, state)
            if not include_all_trash and canonical_projs:
                visible_projs = [p for p in canonical_projs if p not in trashed]
                if not visible_projs:
                    continue
                canonical_projs = visible_projs

            blk["origin_workspace_key"] = origin_ws_key
            blk["origin_workspace_path"] = origin_ws_path
            blk["origin_workspace_name"] = origin_ws_name
            blk["attribution_source"] = attr_source
            blk["canonical_projects"] = canonical_projs
            blk["projects"] = list(canonical_projs)
            if apply_dates and not self._dates.includes(blk.get("observed_last_at") or ""):
                continue
            out.append(blk)
        return out, state, trashed

    def _memory_counts(self, conn: Any, state: dict[str, Any]) -> dict[str, int]:
        rows = conn.execute(
            "SELECT project, COUNT(*)::int FROM em_runtime.context_items "
            "WHERE status = 'active' AND content_type <> 'session_backfill' AND project <> '' "
            "GROUP BY project"
        ).fetchall()
        counts: dict[str, int] = {}
        for proj, cnt in rows:
            cp = resolve_alias(str(proj or ""), state)
            if cp:
                counts[cp] = counts.get(cp, 0) + int(cnt or 0)
        return counts

    def _bound_workspaces_by_project(
        self,
        state: dict[str, Any],
        ws_paths_by_key: dict[str, str],
    ) -> dict[str, list[dict[str, str]]]:
        out: dict[str, list[dict[str, str]]] = {}
        for wk, bind in sorted((state.get("workspace_bindings") or {}).items()):
            tgt = resolve_alias(str(bind.get("project") or ""), state)
            if not tgt:
                continue
            wpath = str(bind.get("workspace_path") or ws_paths_by_key.get(wk) or "")
            out.setdefault(tgt, []).append({
                "workspace_key": wk,
                "workspace_path": wpath,
                "name": workspace_name(wpath) if wpath else wk,
            })
        return out

    def _parent_of(self, state: dict[str, Any]) -> dict[str, str]:
        out: dict[str, str] = {}
        for m in (state.get("merges") or {}).values():
            if m.get("relation") != "child":
                continue
            src = resolve_alias(str(m.get("source_project") or ""), state)
            tgt = resolve_alias(str(m.get("target_project") or ""), state)
            if src and tgt and src != tgt:
                out[src] = tgt
        return out

    def _project_blocks_for(
        self,
        key: str,
        all_blocks: list[dict[str, Any]],
        state: dict[str, Any],
    ) -> list[dict[str, Any]]:
        cmap = children_map(state)
        children = cmap.get(key, []) if self._include_children else []
        seen: set[str] = set()
        matched: list[dict[str, Any]] = []
        for b in all_blocks:
            if key in b["canonical_projects"]:
                seen.add(b["block_id"])
                matched.append(b)
        if children:
            for c in children:
                cdname = display_name_for(c, state)
                for b in all_blocks:
                    if b["block_id"] in seen:
                        continue
                    if c in b["canonical_projects"]:
                        seen.add(b["block_id"])
                        copy_b = dict(b)
                        copy_b["via_child_project"] = c
                        copy_b["via_child_display_name"] = cdname
                        matched.append(copy_b)
            matched.sort(key=lambda b: (str(b.get("observed_last_at") or ""), b["block_id"]), reverse=True)
        return matched

    def projects(self) -> dict[str, Any]:
        all_blocks, state, trashed = self._attributed_blocks(apply_dates=False)
        with self._cfg.connect(self._dbname, role_kind="reader") as conn:
            mem_counts = self._memory_counts(conn, state)

        ws_paths_by_key = {
            b["origin_workspace_key"]: b["origin_workspace_path"]
            for b in all_blocks
            if b.get("origin_workspace_key") and b.get("origin_workspace_path")
        }
        bound_by_proj = self._bound_workspaces_by_project(state, ws_paths_by_key)
        cmap = children_map(state)
        amap = aliases_by_target(state)
        pmap = self._parent_of(state)

        direct_blocks: dict[str, list[dict[str, Any]]] = {}
        for b in all_blocks:
            for p in b["canonical_projects"]:
                direct_blocks.setdefault(p, []).append(b)

        alias_sources = {
            str(m.get("source_project") or "").lower()
            for m in (state.get("merges") or {}).values()
            if m.get("relation", "alias") == "alias"
        }
        candidate_projects: set[str] = set(direct_blocks.keys())
        candidate_projects.update(bound_by_proj.keys())
        candidate_projects.update(amap.keys())
        candidate_projects.update(cmap.keys())
        candidate_projects.update(
            pk for pk, meta in (state.get("project_meta") or {}).items()
            if (meta.get("explicit") or meta.get("managed")) and pk.lower() not in alias_sources
        )
        candidate_projects.difference_update(trashed)

        groups: list[dict[str, Any]] = []
        for proj in sorted(candidate_projects):
            proj_blocks = self._project_blocks_for(proj, all_blocks, state)
            date_blocks = [b for b in proj_blocks if self._dates.includes(b.get("observed_last_at") or "")]
            children = cmap.get(proj, [])
            mem_cnt = mem_counts.get(proj, 0)
            if self._include_children:
                mem_cnt += sum(mem_counts.get(c, 0) for c in children)
            origin_folders: list[str] = []
            for b in proj_blocks:
                oname = str(b.get("origin_workspace_name") or "").strip()
                if oname and oname not in origin_folders:
                    origin_folders.append(oname)
            first_vals = [b["observed_first_at"] for b in proj_blocks if b.get("observed_first_at")]
            last_vals = [b["observed_last_at"] for b in proj_blocks if b.get("observed_last_at")]
            proj_row = (state.get("projects") or {}).get(proj) or {}
            pmeta = (state.get("project_meta") or {}).get(proj) or {}
            has_r = bool(bound_by_proj.get(proj) or amap.get(proj) or children)
            is_mgd = bool(pmeta.get("managed")) if "managed" in pmeta else bool(pmeta.get("explicit") or has_r)
            lc = str(pmeta.get("lifecycle") or ("archived" if proj_row.get("status") == "archived" else "active"))
            groups.append({
                "project": proj,
                "display_name": display_name_for(proj, state),
                "status": str(proj_row.get("status") or "active"),
                "lifecycle": lc,
                "managed": is_mgd,
                "category": str(pmeta.get("category") or ""),
                "summary": str(pmeta.get("description") or proj_row.get("summary") or ""),
                "total_block_count": len(proj_blocks),
                "block_count": len(date_blocks),
                "total_message_count": sum(int(b.get("message_count") or 0) for b in proj_blocks),
                "message_count": sum(int(b.get("message_count") or 0) for b in date_blocks),
                "total_turn_count": sum(int(b.get("turn_count") or 0) for b in proj_blocks),
                "turn_count": sum(int(b.get("turn_count") or 0) for b in date_blocks),
                "total_attachment_count": sum(int(b.get("attachment_count") or 0) for b in proj_blocks),
                "attachment_count": sum(int(b.get("attachment_count") or 0) for b in date_blocks),
                "first_at": min(first_vals) if first_vals else "",
                "last_at": max(last_vals) if last_vals else "",
                "memory_count": mem_cnt,
                "bound_workspaces": bound_by_proj.get(proj, []),
                "aliases": amap.get(proj, []),
                "child_projects": children,
                "parent_project": pmap.get(proj, ""),
                "origin_folders": origin_folders,
            })

        groups.sort(key=lambda g: (str(g.get("last_at") or ""), g["total_block_count"], g["project"]), reverse=True)
        date_all_blocks = [b for b in all_blocks if self._dates.includes(b.get("observed_last_at") or "")]
        return {
            "ok": True,
            "grouping": "project",
            "include_children": self._include_children,
            "projects": groups,
            "unassigned_count": sum(1 for b in date_all_blocks if not b["canonical_projects"]),
            "total_unassigned_count": sum(1 for b in all_blocks if not b["canonical_projects"]),
        }

    def unassigned(self) -> dict[str, Any]:
        blocks, _, _ = self._attributed_blocks(apply_dates=True)
        return {
            "ok": True,
            "grouping": "project",
            "blocks": [b for b in blocks if not b["canonical_projects"]],
        }

    def project_overview(self, project: str) -> dict[str, Any]:
        raw_key = unquote(str(project or "")).strip()
        all_blocks, state, trashed = self._attributed_blocks(apply_dates=False)
        key = resolve_alias(raw_key, state)
        if not key or key in trashed:
            return {"ok": False, "error": "project_not_found"}

        proj_blocks_all = self._project_blocks_for(key, all_blocks, state)
        if not proj_blocks_all and key not in (state.get("projects") or {}):
            # Also check if bound_workspaces target this key
            has_bind = any(
                resolve_alias(str(b.get("project") or ""), state) == key
                for b in (state.get("workspace_bindings") or {}).values()
            )
            if not has_bind:
                return {"ok": False, "error": "project_not_found"}

        date_blocks = [b for b in proj_blocks_all if self._dates.includes(b.get("observed_last_at") or "")]
        with self._cfg.connect(self._dbname, role_kind="reader") as conn:
            mem_counts = self._memory_counts(conn, state)

        ws_paths_by_key = {
            b["origin_workspace_key"]: b["origin_workspace_path"]
            for b in all_blocks
            if b.get("origin_workspace_key") and b.get("origin_workspace_path")
        }
        bound_by_proj = self._bound_workspaces_by_project(state, ws_paths_by_key)
        cmap = children_map(state)
        amap = aliases_by_target(state)
        children = cmap.get(key, [])
        mem_cnt = mem_counts.get(key, 0) + (sum(mem_counts.get(c, 0) for c in children) if self._include_children else 0)
        origin_folders: list[str] = []
        for b in proj_blocks_all:
            oname = str(b.get("origin_workspace_name") or "").strip()
            if oname and oname not in origin_folders:
                origin_folders.append(oname)
        first_vals = [b["observed_first_at"] for b in proj_blocks_all if b.get("observed_first_at")]
        last_vals = [b["observed_last_at"] for b in proj_blocks_all if b.get("observed_last_at")]
        proj_row = (state.get("projects") or {}).get(key) or {}
        summary = {
            "project": key,
            "display_name": display_name_for(key, state),
            "status": "active",
            "summary": str(proj_row.get("summary") or ""),
            "total_block_count": len(proj_blocks_all),
            "block_count": len(date_blocks),
            "first_at": min(first_vals) if first_vals else "",
            "last_at": max(last_vals) if last_vals else "",
            "memory_count": mem_cnt,
            "bound_workspaces": bound_by_proj.get(key, []),
            "aliases": amap.get(key, []),
            "child_projects": children,
            "origin_folders": origin_folders,
        }
        return {
            "ok": True,
            "grouping": "project",
            "include_children": self._include_children,
            "project": summary,
            "blocks": date_blocks,
        }

    def block_page(self, block_id: str) -> dict[str, Any]:
        result = super().block_page(block_id)
        if result.get("ok"):
            bid = unquote(block_id)
            blocks, _, _ = self._attributed_blocks(apply_dates=False, focus_block=bid)
            blk = next((b for b in blocks if b["block_id"] == bid), None)
            if blk is None:
                return {"ok": False, "error": "block_not_found"}
            result["block"].update({
                "projects": blk["projects"],
                "origin_workspace_key": blk["origin_workspace_key"],
                "origin_workspace_name": blk["origin_workspace_name"],
                "origin_workspace_path": blk["origin_workspace_path"],
                "attribution_source": blk["attribution_source"],
            })
        return result

    def hybrid_search(self, query: str, *, query_vec=None, project=None, limit=20, scope=""):
        blocks, state, _ = self._attributed_blocks(apply_dates=True)
        if scope == "unassigned":
            blocks = [b for b in blocks if not b["canonical_projects"]]
        elif scope not in ("", "projects"):
            raise ValueError("invalid_project_search_scope")
        if project:
            key = resolve_alias(unquote(str(project)), state)
            blocks = self._project_blocks_for(key, blocks, state)
        by_id = {b["block_id"]: b for b in blocks}
        hits = super(WorkspaceHistoryReader, self).hybrid_search(query, query_vec=query_vec, limit=limit, block_ids=list(by_id))
        for hit in hits:
            block = by_id[hit["block_id"]]
            hit.update({
                field: block[field]
                for field in (*_THREAD_FIELDS, "projects", "workspace_path", "workspace_reason",
                              "observed_first_at", "observed_last_at", "turn_count", "message_count", "time_basis",
                              "origin_workspace_key", "origin_workspace_name", "origin_workspace_path", "attribution_source")
            })
            if "via_child_project" in block:
                hit["via_child_project"] = block["via_child_project"]
                hit["via_child_display_name"] = block.get("via_child_display_name", "")
        return hits

    def attribution_rules(self) -> dict[str, Any]:
        all_blocks, state, trashed = self._attributed_blocks(apply_dates=False)
        with self._cfg.connect(self._dbname, role_kind="reader") as conn:
            mem_counts = self._memory_counts(conn, state)
            pending_db_sync = count_pending_db_sync(conn, state)

        ws_groups: dict[str, dict[str, Any]] = {}
        for b in all_blocks:
            wk = b.get("origin_workspace_key") or ""
            wpath = b.get("origin_workspace_path") or ""
            if not wk or not wpath:
                continue
            item = ws_groups.setdefault(wk, {
                "workspace_key": wk,
                "name": workspace_name(wpath) or wk,
                "workspace_path": wpath,
                "is_generic": is_generic_workspace(wpath, state),
                "block_count": 0,
                "bound_project": "",
                "bound_project_display_name": "",
            })
            item["block_count"] += 1

        ws_paths_by_key = {wk: g["workspace_path"] for wk, g in ws_groups.items() if g.get("workspace_path")}
        bound_by_proj = self._bound_workspaces_by_project(state, ws_paths_by_key)
        cmap = children_map(state)
        amap = aliases_by_target(state)
        pmap = self._parent_of(state)

        ws_bindings = []
        for wk, bind in sorted((state.get("workspace_bindings") or {}).items()):
            tgt = resolve_alias(str(bind.get("project") or ""), state)
            tgt_name = display_name_for(tgt, state)
            wpath = str(bind.get("workspace_path") or (ws_groups.get(wk) or {}).get("workspace_path") or "")
            if wk in ws_groups:
                ws_groups[wk]["bound_project"] = tgt
                ws_groups[wk]["bound_project_display_name"] = tgt_name
            ws_bindings.append({
                "workspace_key": wk,
                "name": workspace_name(wpath) if wpath else wk,
                "workspace_path": wpath,
                "project": tgt,
                "project_display_name": tgt_name,
                "source": str(bind.get("source") or "manual"),
                "updated_at": str(bind.get("updated_at") or ""),
            })

        merges = []
        for m in sorted((state.get("merges") or {}).values(), key=lambda x: str(x.get("source_project") or "").lower()):
            src = str(m.get("source_project") or "")
            tgt = resolve_alias(str(m.get("target_project") or ""), state)
            merges.append({
                "source_project": src,
                "source_display_name": display_name_for(src, state),
                "target_project": tgt,
                "target_display_name": display_name_for(tgt, state),
                "relation": str(m.get("relation") or "alias"),
                "updated_at": str(m.get("updated_at") or ""),
            })

        alias_sources = {
            str(m.get("source_project") or "").lower()
            for m in (state.get("merges") or {}).values()
            if m.get("relation", "alias") == "alias"
        }
        direct_counts: dict[str, int] = {}
        first_by_proj: dict[str, str] = {}
        last_by_proj: dict[str, str] = {}
        orig_folders_by_proj: dict[str, list[str]] = {}
        for b in all_blocks:
            f_at = str(b.get("observed_first_at") or "")
            l_at = str(b.get("observed_last_at") or "")
            oname = str(b.get("origin_workspace_name") or "").strip()
            for p in b["canonical_projects"]:
                direct_counts[p] = direct_counts.get(p, 0) + 1
                if f_at and (p not in first_by_proj or f_at < first_by_proj[p]):
                    first_by_proj[p] = f_at
                if l_at and (p not in last_by_proj or l_at > last_by_proj[p]):
                    last_by_proj[p] = l_at
                if oname:
                    fl = orig_folders_by_proj.setdefault(p, [])
                    if oname not in fl:
                        fl.append(oname)

        explicit_projects = {
            pk for pk, meta in (state.get("project_meta") or {}).items()
            if meta.get("explicit") or meta.get("managed")
        }
        repos_by_proj: dict[str, list[dict[str, Any]]] = {}
        for rb in sorted((state.get("repo_bindings") or {}).values(), key=lambda x: str(x.get("root_commit") or "")):
            rtgt = resolve_alias(str(rb.get("project") or ""), state)
            if rtgt:
                repos_by_proj.setdefault(rtgt, []).append({
                    "root_commit": str(rb.get("root_commit") or ""),
                    "remote_hint": str(rb.get("remote_hint") or ""),
                })
        all_project_keys = (
            set((state.get("projects") or {}).keys())
            | set(direct_counts.keys())
            | set(bound_by_proj.keys())
            | set(amap.keys())
            | set(cmap.keys())
            | explicit_projects
        )
        blocks_by_id = {b["block_id"]: b for b in all_blocks}
        claimed_by_proj: dict[str, list[dict[str, Any]]] = {}
        for bid, ovr in sorted((state.get("block_overrides") or {}).items()):
            tgt = resolve_alias(str(ovr.get("project") or ""), state)
            blk_info = blocks_by_id.get(bid)
            if not tgt or not blk_info:
                continue
            claimed_by_proj.setdefault(tgt, []).append({
                "block_id": bid,
                "title": str(blk_info.get("title") or bid),
                "origin_workspace_name": str(blk_info.get("origin_workspace_name") or ""),
                "observed_last_at": str(blk_info.get("observed_last_at") or ""),
                "reason": str(ovr.get("reason") or "manual"),
            })
        for lst in claimed_by_proj.values():
            lst.sort(key=lambda x: (x["observed_last_at"], x["block_id"]), reverse=True)

        all_projects = []
        for pk in sorted(all_project_keys):
            if pk in trashed or pk.lower() in alias_sources:
                continue
            row = (state.get("projects") or {}).get(pk) or {}
            bws = bound_by_proj.get(pk, [])
            als = amap.get(pk, [])
            chs = cmap.get(pk, [])
            clm = claimed_by_proj.get(pk, [])
            pmeta = (state.get("project_meta") or {}).get(pk) or {}
            is_exp = pk in explicit_projects
            rbs = repos_by_proj.get(pk, [])
            has_rules = bool(bws or als or chs or clm or rbs)
            is_managed = bool(pmeta.get("managed")) if "managed" in pmeta else bool(is_exp or has_rules)
            lifecycle = str(pmeta.get("lifecycle") or ("archived" if row.get("status") == "archived" else "active")).strip().lower()
            if lifecycle not in ("active", "maintenance", "archived", "ignored"):
                lifecycle = "active"
            if lifecycle == "archived" and not is_managed and direct_counts.get(pk, 0) == 0 and mem_counts.get(pk, 0) == 0 and not has_rules:
                continue
            parent_key = pmap.get(pk, "")
            all_projects.append({
                "project": pk,
                "display_name": display_name_for(pk, state),
                "description": str(pmeta.get("description") or row.get("summary") or "").strip(),
                "category": str(pmeta.get("category") or "").strip(),
                "block_count": direct_counts.get(pk, 0),
                "memory_count": mem_counts.get(pk, 0),
                "status": str(row.get("status") or "active"),
                "lifecycle": lifecycle,
                "managed": is_managed,
                "parent_project": parent_key,
                "parent_display_name": display_name_for(parent_key, state) if parent_key else "",
                "bound_workspaces": bws,
                "repo_bindings": rbs,
                "aliases": als,
                "child_projects": [
                    {
                        "project": c,
                        "display_name": display_name_for(c, state),
                        "block_count": direct_counts.get(c, 0),
                    }
                    for c in chs
                ],
                "claimed_blocks": clm,
                "origin_folders": orig_folders_by_proj.get(pk, []),
                "first_at": first_by_proj.get(pk, ""),
                "last_at": last_by_proj.get(pk, ""),
                "is_explicit": is_exp,
                "has_rules": has_rules,
            })
        all_projects.sort(key=lambda x: (-x["block_count"], -len(x["bound_workspaces"]) - len(x["aliases"]) - len(x["child_projects"]), x["project"]))

        all_workspaces = sorted(
            ws_groups.values(),
            key=lambda w: (w["is_generic"], -w["block_count"], w["name"].lower()),
        )
        db_moves_summary = [
            {
                "move_id": str(mv.get("move_id") or ""),
                "action": str(mv.get("action") or ""),
                "source_project": str(mv.get("source_project") or ""),
                "source_block_id": str(mv.get("source_block_id") or ""),
                "source_block_title": str(mv.get("source_block_title") or ""),
                "new_block_id": str(mv.get("new_block_id") or ""),
                "new_block_title": str(mv.get("new_block_title") or ""),
                "target_project": str(mv.get("target_project") or ""),
                "target_display_name": display_name_for(str(mv.get("target_project") or ""), state),
                "workspace_key": str(mv.get("workspace_key") or ""),
                "created_at": str(mv.get("created_at") or ""),
                "rolled_back_at": str(mv.get("rolled_back_at") or ""),
                "counts": mv.get("counts") or {},
            }
            for mv in (state.get("db_moves") or [])[:60]
        ]
        return {
            "ok": True,
            "workspace_bindings": ws_bindings,
            "merges": merges,
            "repo_bindings": sorted((state.get("repo_bindings") or {}).values(), key=lambda x: str(x.get("root_commit") or "")),
            "generic_workspaces": state.get("generic_workspaces") or {},
            "block_overrides_count": len(state.get("block_overrides") or {}),
            "all_projects": all_projects,
            "all_workspaces": all_workspaces,
            "db_moves": db_moves_summary,
            "pending_db_sync": pending_db_sync,
        }

    @staticmethod
    def _parse_str_list(raw: Any) -> list[str]:
        if isinstance(raw, str):
            text = raw.strip()
            if text.startswith("["):
                try:
                    raw = json.loads(text)
                except ValueError:
                    raw = [x for x in text.split(",")]
            else:
                raw = [x for x in text.split(",")]
        if not isinstance(raw, (list, tuple, set)):
            return []
        seen: set[str] = set()
        out: list[str] = []
        for item in raw:
            val = str(item or "").strip()
            if val and val not in seen:
                seen.add(val)
                out.append(val)
        return out

    def mutate_attribution(self, action: str, params: dict[str, Any]) -> dict[str, Any]:
        act = str(action or "").strip().lower()
        if act == "ai_classify_block":
            block_id = str(params.get("block_id") or params.get("source_block_id") or "").strip()
            source_project = str(params.get("source_project") or params.get("project") or "").strip()
            user_hint = str(params.get("hint") or params.get("user_hint") or "").strip()[:500]
            with self._cfg.connect(self._dbname, role_kind="reader") as conn:
                snapshot = load_block_classification_context(
                    conn,
                    block_id=block_id,
                    source_project=source_project,
                    owner_id=self._owner_user_id,
                )
            model_mode = str(params.get("model_mode") or "accurate").strip().lower()
            return classify_session_block_snapshot(snapshot, user_hint=user_hint, model_mode=model_mode)
        if act == "ai_classify_memories":
            source_project = str(params.get("source_project") or params.get("project") or "").strip()
            user_hint = str(params.get("hint") or params.get("user_hint") or "").strip()[:500]
            raw_iids = params.get("item_ids")
            if isinstance(raw_iids, str):
                raw_iids = self._parse_str_list(raw_iids)
            iid_list = [int(x) for x in (raw_iids or []) if str(x).strip().isdigit()] or None
            with self._cfg.connect(self._dbname, role_kind="reader") as conn:
                snapshot = load_memories_classification_context(
                    conn,
                    source_project=source_project,
                    item_ids=iid_list,
                    owner_id=self._owner_user_id,
                )
            model_mode = str(params.get("model_mode") or "accurate").strip().lower()
            return classify_project_memories_snapshot(snapshot, user_hint=user_hint, model_mode=model_mode)
        if act == "ai_classify_blocks":
            source_project = str(params.get("source_project") or params.get("project") or "").strip()
            user_hint = str(params.get("hint") or params.get("user_hint") or "").strip()[:500]
            raw_bids = self._parse_str_list(params.get("block_ids"))
            all_blocks, state, _trashed = self._attributed_blocks(apply_dates=False)
            src = resolve_alias(source_project, state) if source_project else ""
            by_bid = {str(b.get("block_id") or ""): b for b in all_blocks if b.get("block_id")}
            if raw_bids:
                target_blocks = [by_bid[bid] for bid in raw_bids if bid in by_bid]
            elif src:
                target_blocks = [b for b in all_blocks if src in (b.get("canonical_projects") or [])]
                target_blocks.sort(key=lambda b: (str(b.get("observed_last_at") or ""), str(b.get("block_id") or "")), reverse=True)
            else:
                target_blocks = []
            with self._cfg.connect(self._dbname, role_kind="reader") as conn:
                snapshot = load_blocks_classification_context(
                    conn,
                    source_project=src,
                    blocks=target_blocks,
                    block_ids=raw_bids or None,
                    owner_id=self._owner_user_id,
                )
            model_mode = str(params.get("model_mode") or "accurate").strip().lower()
            return classify_project_blocks_snapshot(snapshot, user_hint=user_hint, model_mode=model_mode)
        with self._cfg.connect(self._dbname, role_kind="writer") as conn:
            if act == "bind_workspace":
                res = bind_workspace(
                    conn,
                    workspace_key_str=str(params.get("workspace_key") or params.get("key") or ""),
                    target_project=str(params.get("target_project") or params.get("project") or ""),
                    workspace_path=str(params.get("workspace_path") or ""),
                    source=str(params.get("source") or "manual"),
                    allow_generic=str(params.get("allow_generic") or "").lower() in ("1", "true"),
                )
            elif act == "batch_bind_workspaces":
                keys = self._parse_str_list(params.get("workspace_keys") or params.get("keys"))
                if not keys:
                    raise ValueError("empty_workspace_keys")
                tgt = str(params.get("target_project") or params.get("project") or "").strip()
                raw_paths = params.get("workspace_paths")
                path_map = raw_paths if isinstance(raw_paths, dict) else {}
                allow_gen = str(params.get("allow_generic") or "").lower() in ("1", "true")
                src_tag = str(params.get("source") or "dnd_workbench")
                results = []
                for wk in keys:
                    results.append(
                        bind_workspace(
                            conn,
                            workspace_key_str=wk,
                            target_project=tgt,
                            workspace_path=str(path_map.get(wk) or ""),
                            source=src_tag,
                            allow_generic=allow_gen,
                        )
                    )
                res = {"ok": True, "count": len(results), "target_project": results[-1]["project"], "results": results}
            elif act == "unbind_workspace":
                res = unbind_workspace(
                    conn,
                    workspace_key_str=str(params.get("workspace_key") or params.get("key") or ""),
                )
            elif act == "merge_project":
                res = merge_project(
                    conn,
                    source_project=str(params.get("source_project") or params.get("source") or ""),
                    target_project=str(params.get("target_project") or params.get("project") or ""),
                    relation=str(params.get("relation") or "alias"),
                )
            elif act == "batch_merge_projects":
                sources = self._parse_str_list(params.get("source_projects") or params.get("sources"))
                tgt = str(params.get("target_project") or params.get("project") or "").strip()
                rel = str(params.get("relation") or "alias").strip().lower()
                filtered = [s for s in sources if s.lower() != tgt.lower()]
                if not filtered:
                    raise ValueError("empty_source_projects")
                results = []
                for src in filtered:
                    results.append(
                        merge_project(
                            conn,
                            source_project=src,
                            target_project=tgt,
                            relation=rel,
                        )
                    )
                agg = {"block_projects_moved": 0, "context_items_moved": 0, "resolutions_moved": 0, "workstreams_moved": 0, "physical_files_touched": 0}
                for item in results:
                    ds = item.get("db_sync") or {}
                    for k in ("block_projects_moved", "context_items_moved", "resolutions_moved", "workstreams_moved"):
                        agg[k] += int(ds.get(k) or 0)
                res = {
                    "ok": True,
                    "count": len(results),
                    "target_project": results[-1]["target_project"],
                    "relation": rel,
                    "db_sync": agg,
                    "results": results,
                }
            elif act == "unmerge_project":
                res = unmerge_project(
                    conn,
                    source_project=str(params.get("source_project") or params.get("source") or params.get("key") or ""),
                )
            elif act == "assign_blocks":
                raw_ids = self._parse_str_list(params.get("block_ids"))
                res = assign_blocks(
                    conn,
                    block_ids=raw_ids,
                    target_project=str(params.get("target_project") or params.get("project") or ""),
                    reason=str(params.get("reason") or "manual"),
                )
            elif act == "unassign_blocks":
                raw_ids = self._parse_str_list(params.get("block_ids"))
                res = unassign_blocks(conn, block_ids=raw_ids)
            elif act == "split_block_messages":
                raw_ords = params.get("ordinals")
                if isinstance(raw_ords, str):
                    raw_ords = self._parse_str_list(raw_ords)
                ord_list = [int(x) for x in (raw_ords or []) if str(x).strip().isdigit()]
                res = split_block_messages(
                    conn,
                    source_block_id=str(params.get("source_block_id") or params.get("block_id") or ""),
                    ordinals=ord_list,
                    target_project=str(params.get("target_project") or params.get("project") or ""),
                    title=str(params.get("title") or ""),
                )
            elif act == "batch_split_block_messages":
                raw_groups = params.get("groups")
                if not isinstance(raw_groups, list):
                    raise ValueError("invalid_split_groups")
                res = batch_split_block_messages(
                    conn,
                    source_block_id=str(params.get("source_block_id") or params.get("block_id") or ""),
                    groups=raw_groups,
                )
            elif act == "batch_triage_blocks":
                raw_ops = params.get("operations")
                if not isinstance(raw_ops, list):
                    raise ValueError("invalid_block_operations")
                auto_ret = str(params.get("auto_retire_empty", "true")).strip().lower() not in ("0", "false", "no")
                res = batch_triage_blocks(
                    conn,
                    source_project=str(params.get("source_project") or params.get("project") or ""),
                    operations=raw_ops,
                    auto_retire_empty=auto_ret,
                )
            elif act == "batch_triage_memories":
                raw_ops = params.get("operations")
                if not isinstance(raw_ops, list):
                    raise ValueError("invalid_memory_operations")
                auto_ret = str(params.get("auto_retire_empty", "true")).strip().lower() not in ("0", "false", "no")
                res = batch_triage_memories(
                    conn,
                    source_project=str(params.get("source_project") or params.get("project") or ""),
                    operations=raw_ops,
                    auto_retire_empty=auto_ret,
                )
            elif act == "retire_empty_project":
                res = retire_empty_project(
                    conn,
                    project=str(params.get("project") or params.get("source_project") or ""),
                )
            elif act == "rename_project":
                res = rename_project(
                    conn,
                    project=str(params.get("project") or params.get("target_project") or ""),
                    display_name=str(params.get("display_name") or ""),
                )
            elif act == "create_project":
                res = create_project(
                    conn,
                    project=str(params.get("project") or ""),
                    display_name=str(params.get("display_name") or ""),
                    description=str(params.get("description") or ""),
                    category=str(params.get("category") or ""),
                    lifecycle=str(params.get("lifecycle") or "active"),
                    parent_project=str(params.get("parent_project") or ""),
                )
            elif act == "update_project":
                raw_mgd = params.get("managed")
                mgd_val = None if raw_mgd is None else (str(raw_mgd).strip().lower() in ("1", "true", "yes") if isinstance(raw_mgd, str) else bool(raw_mgd))
                res = update_project(
                    conn,
                    project=str(params.get("project") or params.get("target_project") or ""),
                    display_name=params.get("display_name") if "display_name" in params else None,
                    description=params.get("description") if "description" in params else None,
                    category=params.get("category") if "category" in params else None,
                    lifecycle=params.get("lifecycle") if "lifecycle" in params else None,
                    managed=mgd_val,
                    parent_project=params.get("parent_project") if "parent_project" in params else None,
                )
            elif act == "batch_update_projects":
                projs = self._parse_str_list(params.get("projects") or params.get("keys"))
                raw_mgd = params.get("managed")
                mgd_val = None if raw_mgd is None else (str(raw_mgd).strip().lower() in ("1", "true", "yes") if isinstance(raw_mgd, str) else bool(raw_mgd))
                res = batch_update_projects(
                    conn,
                    projects=projs,
                    managed=mgd_val,
                    lifecycle=params.get("lifecycle") if "lifecycle" in params else None,
                    category=params.get("category") if "category" in params else None,
                )
            elif act == "rollback_db_move":
                res = rollback_db_move(
                    conn,
                    move_id=str(params.get("move_id") or ""),
                    cleanup_rule=str(params.get("cleanup_rule", "true")).strip().lower() not in ("0", "false", "no"),
                )
            elif act == "sync_existing_merges":
                res = sync_existing_merges(conn)
            elif act == "purge_project_preview":
                projs = self._parse_str_list(params.get("projects") or params.get("project") or params.get("key"))
                res = purge_project_preview(
                    conn,
                    projects=projs,
                    cas_root=getattr(self._cfg, "cas_root", None),
                    namespace=self._dbname,
                )
                return res
            elif act == "purge_project":
                projs = self._parse_str_list(params.get("projects") or params.get("project") or params.get("key"))
                del_phys = str(params.get("delete_physical_files", "true")).strip().lower() not in ("0", "false", "no")
                res = purge_project_db(
                    conn,
                    projects=projs,
                    confirm_token=str(params.get("confirm_token") or params.get("confirm_project") or ""),
                    cas_root=getattr(self._cfg, "cas_root", None),
                    namespace=self._dbname,
                )
                phys_cands = res.pop("physical_candidates", [])
                conn.commit()
                if del_phys and phys_cands:
                    res["physical_cleanup"] = unlink_orphan_physical_archives(self._cfg, self._dbname, phys_cands)
                else:
                    res["physical_cleanup"] = {"files_deleted": 0, "bytes_freed": 0, "files_skipped": len(phys_cands)}
                return res
            elif act == "set_fingerprints":
                kws = self._parse_str_list(params.get("keywords"))
                res = set_project_fingerprints(
                    conn,
                    project=str(params.get("project") or params.get("target_project") or ""),
                    keywords=kws,
                )
            else:
                raise ValueError(f"unsupported_attribution_action:{action!r}")
            conn.commit()
        return res

    @staticmethod
    def _memory_title(identity_key: str, l0: str, l1: str) -> str:
        ik = str(identity_key or "").strip()
        if ":" in ik:
            tail = ik.rsplit(":", 1)[-1].strip()
            if tail and not re.fullmatch(r"[0-9a-f-]{8,}", tail, re.I):
                return tail[:120]
        raw = str(l0 or l1 or ik).strip()
        raw = re.sub(r"^[a-z_]+:\s*", "", raw, flags=re.I)
        first_line = raw.splitlines()[0].strip() if raw else ik
        return (first_line[:110] + ("…" if len(first_line) > 110 else "")) if first_line else "未命名记忆"

    def _source_names_for_project(self, canonical_key: str, state: dict[str, Any]) -> tuple[set[str], dict[str, str]]:
        """Return (all raw context_items.project names matching target, child_map_by_raw_name)."""
        cmap = children_map(state)
        children = cmap.get(canonical_key, []) if self._include_children else []
        target_canon_set = {canonical_key} | set(children)
        raw_names: set[str] = set(target_canon_set)
        via_child: dict[str, str] = {}
        for c in children:
            via_child[c.lower()] = c

        # Collect every alias that resolves into canonical_key or one of its included children
        for src_low, m in (state.get("merges") or {}).items():
            if m.get("relation", "alias") != "alias":
                continue
            src = str(m.get("source_project") or src_low).strip()
            resolved = resolve_alias(src, state)
            if resolved in target_canon_set:
                raw_names.add(src)
                if resolved != canonical_key:
                    via_child[src.lower()] = resolved
        for a_low, tgt in (state.get("aliases") or {}).items():
            resolved = resolve_alias(tgt, state)
            if resolved in target_canon_set:
                raw_names.add(a_low)
                if resolved != canonical_key:
                    via_child[a_low.lower()] = resolved
        return raw_names, via_child

    def project_memories(
        self,
        project: str,
        *,
        include_history: bool = False,
        content_type: str = "",
        q: str = "",
        order: str = "desc",
        offset: int = 0,
        limit: int = 80,
    ) -> dict[str, Any]:
        raw_key = unquote(str(project or "")).strip()
        with self._cfg.connect(self._dbname, role_kind="reader") as conn:
            state = load_attribution_state(conn)
            key = resolve_alias(raw_key, state)
            if not key:
                return {"ok": False, "error": "project_not_found"}

            raw_names, via_child = self._source_names_for_project(key, state)
            lower_names = sorted({n.lower() for n in raw_names if n})
            if not lower_names:
                return {"ok": False, "error": "project_not_found"}

            rows = conn.execute(
                "SELECT ci.id, ci.identity_key, ci.content_type, ci.project, ci.status, "
                "ci.created_at, ci.updated_at, ci.occurred_at, ci.tags, "
                "l0.content AS l0, l1.content AS l1, l2.content AS l2 "
                "FROM em_runtime.context_items ci "
                "LEFT JOIN em_runtime.context_layers l0 ON l0.item_id = ci.id AND l0.layer = 'l0' "
                "LEFT JOIN em_runtime.context_layers l1 ON l1.item_id = ci.id AND l1.layer = 'l1' "
                "LEFT JOIN em_runtime.context_layers l2 ON l2.item_id = ci.id AND l2.layer = 'l2' "
                "WHERE ci.content_type <> 'session_backfill' AND lower(ci.project) = ANY(%s)",
                (lower_names,),
            ).fetchall()

        active_total = 0
        history_total = 0
        ct_filter = str(content_type or "").strip().lower()
        q_low = str(q or "").strip().lower()
        type_counts: dict[str, int] = {}
        month_counts: dict[str, int] = {}
        matched: list[dict[str, Any]] = []
        all_dates: list[str] = []

        for r in rows:
            item_id, ik, ctype, proj_raw, status, created_at, updated_at, occurred_at, tags_raw, l0, l1, l2 = r
            st = str(status or "active")
            if st not in ("active", "superseded", "archived", "candidate"):
                continue
            eff_ts = str(occurred_at or "").strip() or str(created_at or "").strip() or str(updated_at or "").strip()
            if self._dates.enabled:
                norm_ts = eff_ts.replace(" ", "T")
                if norm_ts and not norm_ts.endswith("Z") and "+" not in norm_ts[10:]:
                    norm_ts += "Z"
                if not norm_ts or not self._dates.includes(norm_ts):
                    continue
            history_total += 1
            if st == "active":
                active_total += 1
            if not include_history and st != "active":
                continue

            ct_norm = str(ctype or "fact").strip()
            type_counts[ct_norm] = type_counts.get(ct_norm, 0) + 1
            if eff_ts:
                all_dates.append(eff_ts)
            month_key = eff_ts[:7] if len(eff_ts) >= 7 else "未知月份"

            if ct_filter and ct_norm.lower() != ct_filter:
                continue

            l0_s = str(l0 or "").strip()
            l1_s = str(l1 or "").strip()
            l2_s = str(l2 or "").strip()
            if q_low:
                hay = f"{ik or ''} {tags_raw or ''} {l0_s} {l1_s} {l2_s}".lower()
                if q_low not in hay:
                    continue

            month_counts[month_key] = month_counts.get(month_key, 0) + 1
            try:
                tags_list = json.loads(tags_raw) if tags_raw else []
                if not isinstance(tags_list, list):
                    tags_list = []
            except (ValueError, TypeError):
                tags_list = []
            child_k = via_child.get(str(proj_raw or "").lower(), "")
            matched.append({
                "id": int(item_id),
                "identity_key": str(ik or ""),
                "title": self._memory_title(str(ik or ""), l0_s, l1_s),
                "content_type": ct_norm,
                "project": str(proj_raw or ""),
                "via_child_project": child_k,
                "via_child_display_name": display_name_for(child_k, state) if child_k else "",
                "status": st,
                "occurred_at": eff_ts,
                "created_at": str(created_at or ""),
                "updated_at": str(updated_at or ""),
                "month": month_key,
                "tags": [str(t) for t in tags_list[:8]],
                "l0": l0_s,
                "l1": l1_s,
                "l2": l2_s,
            })

        asc = str(order or "desc").strip().lower() == "asc"
        matched.sort(key=lambda x: (x["occurred_at"], x["id"]), reverse=not asc)
        off = max(0, int(offset or 0))
        lim = max(1, min(300, int(limit or 80)))
        page = matched[off:off + lim]

        return {
            "ok": True,
            "project": key,
            "display_name": display_name_for(key, state),
            "include_children": self._include_children,
            "include_history": bool(include_history),
            "order": "asc" if asc else "desc",
            "total": len(matched),
            "active_total": active_total,
            "history_total": history_total,
            "offset": off,
            "limit": lim,
            "has_more": (off + len(page)) < len(matched),
            "first_at": min(all_dates) if all_dates else "",
            "last_at": max(all_dates) if all_dates else "",
            "type_counts": type_counts,
            "month_counts": dict(sorted(month_counts.items(), reverse=not asc)),
            "items": page,
        }

    def scan_scattered_suggestions(
        self,
        project: str,
        *,
        q: str = "",
        scope: str = "all",
        limit: int = 60,
    ) -> dict[str, Any]:
        raw_key = unquote(str(project or "")).strip()
        all_blocks, state, _ = self._attributed_blocks(apply_dates=False)
        key = resolve_alias(raw_key, state)
        if not key:
            return {"ok": False, "error": "project_not_found"}

        cmap = children_map(state)
        amap = aliases_by_target(state)
        exclude_projs = {key} | set(cmap.get(key, []))
        dname = display_name_for(key, state)

        # Build deterministic strong vs name fingerprint lists
        stop_words = {"project", "task", "app", "web", "test", "code", "dev", "www", "workspace", "codex", "项目", "任务", "系统"}
        strong_terms: list[str] = []
        name_terms: list[str] = []
        seen_low: set[str] = set()

        def add_term(term: str, target_list: list[str]) -> None:
            t = str(term or "").strip()
            if len(t) < 2 or t.lower() in stop_words or t.lower() in seen_low:
                return
            seen_low.add(t.lower())
            target_list.append(t)

        # 1. Explicit persisted fingerprints & ad-hoc user query q (highest priority)
        for kw in (state.get("fingerprints") or {}).get(key) or []:
            add_term(kw, strong_terms)
        extra_q = str(q or "").strip()
        if extra_q:
            for part in re.split(r"[,，\s]+", extra_q):
                if part.strip():
                    add_term(part.strip(), strong_terms)

        # 2. Key, aliases, bound workspaces
        add_term(key, strong_terms)
        for al in amap.get(key, []):
            add_term(al, strong_terms if len(al) >= 4 else name_terms)
        for wk, bind in (state.get("workspace_bindings") or {}).items():
            if resolve_alias(str(bind.get("project") or ""), state) == key:
                wp = str(bind.get("workspace_path") or "").strip()
                if wp:
                    add_term(workspace_name(wp), strong_terms)
                    if len(wp) >= 6:
                        add_term(wp, strong_terms)

        # 3. Clean tokens from display_name
        clean_dn = re.sub(r"[（）()\[\]]+", " ", dname)
        for part in re.split(r"[\s/·\-_|]+", clean_dn):
            add_term(part, name_terms)

        # Candidates: blocks NOT already directly attributed to target or its children
        candidates = [b for b in all_blocks if not (set(b["canonical_projects"]) & exclude_projs)]
        cand_ids = [b["block_id"] for b in candidates]

        msg_by_id: dict[str, str] = {}
        if cand_ids and (strong_terms or name_terms):
            with self._cfg.connect(self._dbname, role_kind="reader") as conn:
                msg_rows = conn.execute(
                    "SELECT block_id, string_agg(left(content, 900), chr(10) ORDER BY ordinal) "
                    "FROM (SELECT block_id, ordinal, content FROM em_history.messages WHERE block_id = ANY(%s) AND ordinal <= 8) s "
                    "GROUP BY block_id",
                    (cand_ids,),
                ).fetchall()
                msg_by_id = {str(r[0]): str(r[1] or "") for r in msg_rows}

        strong_rxs = [(t, re.compile(re.escape(t), re.I)) for t in strong_terms]
        name_rxs = [(t, re.compile(re.escape(t), re.I)) for t in name_terms]
        overview_rx = re.compile(r"总体摘要|项目清单|98项项目|全量项目", re.I)

        results: list[dict[str, Any]] = []
        scope_norm = str(scope or "all").strip().lower()

        for b in candidates:
            cur_projs = list(b.get("canonical_projects") or [])
            origin_path = str(b.get("origin_workspace_path") or "")
            origin_name = str(b.get("origin_workspace_name") or "")
            is_archive = any(p.startswith("archive-") for p in cur_projs)
            is_unassigned = len(cur_projs) == 0
            is_generic_origin = (not origin_path) or is_generic_workspace(origin_path, state) or origin_name in ("DSH 会话", "Kimi 会话")
            is_scattered_origin = is_archive or is_unassigned or is_generic_origin
            if scope_norm == "generic_archive" and not is_scattered_origin:
                continue

            title = str(b.get("title") or "")
            body = msg_by_id.get(b["block_id"], "")
            title_hits: list[str] = []
            body_hits: list[str] = []
            score = 0
            first_match_pos: tuple[str, int, int] | None = None

            for term, rx in strong_rxs:
                mt = rx.search(title)
                if mt:
                    title_hits.append(term)
                    score += 5
                    if first_match_pos is None:
                        first_match_pos = ("title", mt.start(), mt.end())
                    continue
                mb = rx.search(body)
                if mb:
                    body_hits.append(term)
                    score += 3
                    if first_match_pos is None:
                        first_match_pos = ("body", mb.start(), mb.end())

            for term, rx in name_rxs:
                mt = rx.search(title)
                if mt:
                    title_hits.append(term)
                    score += 4
                    if first_match_pos is None:
                        first_match_pos = ("title", mt.start(), mt.end())
                    continue
                mb = rx.search(body)
                if mb:
                    body_hits.append(term)
                    score += 2
                    if first_match_pos is None:
                        first_match_pos = ("body", mb.start(), mb.end())

            if not title_hits and not body_hits:
                continue

            evidence: list[str] = []
            if title_hits:
                evidence.append("标题命中: " + "、".join(title_hits[:3]))
            if body_hits:
                evidence.append("正文命中: " + "、".join(body_hits[:3]))
            if is_archive:
                score += 2
                evidence.append("归档桶: " + ",".join(p for p in cur_projs if p.startswith("archive-")))
            elif is_unassigned:
                score += 2
                evidence.append("未归属会话")
            elif is_generic_origin:
                score += 1
                evidence.append("公共/无专属目录: " + (origin_name or "未知"))

            if "project-intros" in cur_projs or overview_rx.search(title):
                score -= 3
                evidence.append("疑似多项目汇总文档")

            if score >= 6 or (score >= 4 and bool(title_hits) and is_scattered_origin):
                confidence = "high"
            elif score >= 3:
                confidence = "medium"
            else:
                confidence = "low"

            snippet = ""
            if first_match_pos and first_match_pos[0] == "body" and body:
                s0 = max(0, first_match_pos[1] - 50)
                s1 = min(len(body), first_match_pos[2] + 130)
                snippet = re.sub(r"\s+", " ", body[s0:s1]).strip()
            elif body:
                snippet = re.sub(r"\s+", " ", body[:180]).strip()

            results.append({
                "block_id": b["block_id"],
                "title": title or b["block_id"],
                "observed_first_at": str(b.get("observed_first_at") or ""),
                "observed_last_at": str(b.get("observed_last_at") or ""),
                "turn_count": int(b.get("turn_count") or 0),
                "current_projects": cur_projs,
                "current_project_names": [display_name_for(p, state) for p in cur_projs],
                "origin_workspace_name": origin_name,
                "origin_workspace_path": origin_path,
                "is_scattered_origin": is_scattered_origin,
                "score": score,
                "confidence": confidence,
                "evidence": evidence,
                "snippet": snippet,
            })

        conf_rank = {"high": 0, "medium": 1, "low": 2}
        results.sort(key=lambda x: (conf_rank[x["confidence"]], -x["score"], x["observed_last_at"]), reverse=False)
        lim = max(1, min(200, int(limit or 60)))
        sliced = results[:lim]

        blocks_by_id = {b["block_id"]: b for b in all_blocks}
        claimed_blocks = []
        for bid, ovr in (state.get("block_overrides") or {}).items():
            if resolve_alias(str(ovr.get("project") or ""), state) != key:
                continue
            blk = blocks_by_id.get(bid)
            if not blk:
                continue
            claimed_blocks.append({
                "block_id": bid,
                "title": str(blk.get("title") or bid),
                "observed_last_at": str(blk.get("observed_last_at") or ""),
                "origin_workspace_name": str(blk.get("origin_workspace_name") or ""),
                "reason": str(ovr.get("reason") or "manual"),
            })
        claimed_blocks.sort(key=lambda x: (x["observed_last_at"], x["block_id"]), reverse=True)

        return {
            "ok": True,
            "project": key,
            "display_name": dname,
            "query": extra_q,
            "scope": scope_norm,
            "fingerprints_used": strong_terms + name_terms,
            "total_candidates": len(results),
            "high_count": sum(1 for x in results if x["confidence"] == "high"),
            "medium_count": sum(1 for x in results if x["confidence"] == "medium"),
            "items": sliced,
            "claimed_blocks": claimed_blocks,
        }
