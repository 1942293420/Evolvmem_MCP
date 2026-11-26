"""Attribution rule listing and project mutation mixin for UnifiedProjectHistoryReader."""
from __future__ import annotations

import json
import re
from typing import Any
from urllib.parse import unquote

from evolvmem.history_pg.ai_session_classifier import (
    classify_project_blocks_snapshot,
    classify_project_memories_snapshot,
    classify_session_block_snapshot,
    load_block_classification_context,
    load_blocks_classification_context,
    load_memories_classification_context,
)
from evolvmem.history_pg.project_attribution import (
    aliases_by_target,
    assign_blocks,
    batch_split_block_messages,
    batch_triage_blocks,
    batch_triage_memories,
    batch_update_projects,
    bind_workspace,
    children_map,
    count_pending_db_sync,
    create_project,
    display_name_for,
    is_generic_workspace,
    load_attribution_state,
    merge_project,
    purge_project_db,
    purge_project_preview,
    rename_project,
    resolve_alias,
    retire_empty_project,
    rollback_db_move,
    set_project_fingerprints,
    split_block_messages,
    sync_existing_merges,
    unassign_blocks,
    unbind_workspace,
    unlink_orphan_physical_archives,
    unmerge_project,
    update_project,
)
from evolvmem.history_pg.workspace_paths import workspace_name


class _ProjectViewsMutationsMixin:
    """Provides attribution_rules and mutate_attribution handlers."""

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
