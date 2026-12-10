"""Unified logical business-project projection over immutable physical history."""
from __future__ import annotations

from typing import Any
from urllib.parse import unquote

from evolvmem.history_pg.project_attribution import (
    aliases_by_target,
    children_map,
    display_name_for,
    is_generic_workspace,
    load_attribution_state,
    resolve_alias,
    resolve_block_attribution,
)
from evolvmem.history_pg.project_views_memories import _ProjectViewsMemoriesMixin
from evolvmem.history_pg.project_views_mutations import _ProjectViewsMutationsMixin
from evolvmem.history_pg.workspace_paths import workspace_name
from evolvmem.history_pg.workspace_views import WorkspaceHistoryReader, _THREAD_FIELDS

_ADAPTER_ORIGIN_LABELS = {
    "kimi": "Kimi 会话",
    "dsh": "DSH 会话",
    "claude": "Claude 会话",
}


class UnifiedProjectHistoryReader(
    _ProjectViewsMutationsMixin,
    _ProjectViewsMemoriesMixin,
    WorkspaceHistoryReader,
):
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
        only_block_ids: list[str] | None = None,
    ) -> tuple[list[dict[str, Any]], dict[str, Any], set[str]]:
        raw_blocks = self._blocks(
            include_workspace_trash=include_all_trash,
            include_all_trash=include_all_trash,
            include_memberships=True,
            apply_dates=False,
            focus_block=focus_block,
            only_block_ids=only_block_ids,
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
        if scope not in ("", "projects", "unassigned"):
            raise ValueError("invalid_project_search_scope")
        if not project and scope == "" and not self._dates.enabled:
            hits = super(WorkspaceHistoryReader, self).hybrid_search(
                query, query_vec=query_vec, limit=max(limit * 2, 40), block_ids=None,
            )
            if not hits:
                return []
            blocks, state, trashed = self._attributed_blocks(
                apply_dates=False,
                only_block_ids=[h["block_id"] for h in hits],
            )
            by_id = {b["block_id"]: b for b in blocks}
            enriched = []
            proj_facets: dict[str, dict[str, Any]] = {}
            for hit in hits:
                block = by_id.get(hit["block_id"])
                if block is None:
                    continue
                hit.update({
                    field: block[field]
                    for field in (*_THREAD_FIELDS, "session_ids", "projects", "workspace_path", "workspace_reason",
                                  "observed_first_at", "observed_last_at", "turn_count", "message_count", "time_basis",
                                  "origin_workspace_key", "origin_workspace_name", "origin_workspace_path", "attribution_source")
                })
                cprojs = block.get("canonical_projects") or []
                if cprojs:
                    pkey = cprojs[0]
                    ptitle = display_name_for(pkey, state)
                    hit["project_display_name"] = ptitle
                    facet = proj_facets.setdefault(pkey, {
                        "key": pkey, "title": ptitle, "hit_count": 0,
                        "best_score": 0.0, "vector_score": None, "project_matched": False,
                    })
                    facet["hit_count"] += 1
                    facet["best_score"] = max(facet["best_score"], float(hit.get("score") or 0.0))
                    hv = hit.get("vector_score")
                    if isinstance(hv, (int, float)) and (facet["vector_score"] is None or hv > facet["vector_score"]):
                        facet["vector_score"] = round(float(hv), 3)
                enriched.append(hit)
                if len(enriched) >= limit:
                    break

            # Also match business projects directly by title/summary or 768d HNSW project vector (~1-2ms).
            q_clean = (query or "").strip()
            q_vec = self._last_query_vec
            if q_clean or q_vec:
                try:
                    from evolvmem.history_pg.candidate_reader import _escape_like, _vec_literal
                    with self._cfg.connect(self._dbname, role_kind="reader") as conn:
                        if q_clean:
                            like_p = f"%{_escape_like(q_clean)}%"
                            for raw_p, raw_dn in conn.execute(
                                "SELECT project, COALESCE(display_name, '') FROM em_history.projects "
                                "WHERE project ILIKE %s ESCAPE '\\' OR COALESCE(display_name, '') ILIKE %s ESCAPE '\\' "
                                "OR COALESCE(summary, '') ILIKE %s ESCAPE '\\' LIMIT 20",
                                (like_p, like_p, like_p),
                            ).fetchall():
                                pkey = resolve_alias(str(raw_p or ""), state)
                                if not pkey or pkey in trashed:
                                    continue
                                facet = proj_facets.setdefault(pkey, {
                                    "key": pkey, "title": display_name_for(pkey, state) or str(raw_dn or pkey),
                                    "hit_count": 0, "best_score": 0.0, "vector_score": None, "project_matched": True,
                                })
                                facet["project_matched"] = True
                        if q_vec:
                            vlit = _vec_literal(q_vec)
                            pvec_rows = conn.execute(
                                "SELECT project, COALESCE(display_name, ''), 1.0 - (embedding <=> %s::vector) AS vsim "
                                "FROM em_history.projects WHERE embedding IS NOT NULL "
                                "ORDER BY embedding <=> %s::vector LIMIT 12",
                                (vlit, vlit),
                            ).fetchall()
                            for raw_p, raw_dn, vsim in pvec_rows:
                                sim = float(vsim or 0.0)
                                if sim < 0.38:
                                    continue
                                pkey = resolve_alias(str(raw_p or ""), state)
                                if not pkey or pkey in trashed:
                                    continue
                                facet = proj_facets.setdefault(pkey, {
                                    "key": pkey, "title": display_name_for(pkey, state) or str(raw_dn or pkey),
                                    "hit_count": 0, "best_score": 0.0, "vector_score": None, "project_matched": True,
                                })
                                facet["project_matched"] = True
                                if facet["vector_score"] is None or sim > facet["vector_score"]:
                                    facet["vector_score"] = round(sim, 3)
                except Exception:
                    pass

            ranked_projs = sorted(
                proj_facets.values(),
                key=lambda x: (x["hit_count"] > 0, x["hit_count"], x["best_score"], x["vector_score"] or 0.0),
                reverse=True,
            )
            self._last_search_meta["matched_projects"] = ranked_projs
            return enriched
        blocks, state, _ = self._attributed_blocks(apply_dates=True)
        if scope == "unassigned":
            blocks = [b for b in blocks if not b["canonical_projects"]]
        if project:
            key = resolve_alias(unquote(str(project)), state)
            blocks = self._project_blocks_for(key, blocks, state)
        by_id = {b["block_id"]: b for b in blocks}
        hits = super(WorkspaceHistoryReader, self).hybrid_search(query, query_vec=query_vec, limit=limit, block_ids=list(by_id))
        for hit in hits:
            block = by_id[hit["block_id"]]
            hit.update({
                field: block[field]
                for field in (*_THREAD_FIELDS, "session_ids", "projects", "workspace_path", "workspace_reason",
                              "observed_first_at", "observed_last_at", "turn_count", "message_count", "time_basis",
                              "origin_workspace_key", "origin_workspace_name", "origin_workspace_path", "attribution_source")
            })
            cprojs = block.get("canonical_projects") or []
            if cprojs:
                hit["project_display_name"] = display_name_for(cprojs[0], state)
            if "via_child_project" in block:
                hit["via_child_project"] = block["via_child_project"]
                hit["via_child_display_name"] = block.get("via_child_display_name", "")
        return hits
