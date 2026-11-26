"""Project memory listing and scattered suggestion scan mixin for UnifiedProjectHistoryReader."""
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
    children_map,
    display_name_for,
    is_generic_workspace,
    load_attribution_state,
    resolve_alias,
)
from evolvmem.history_pg.workspace_paths import workspace_name


class _ProjectViewsMemoriesMixin:
    """Provides project_memories and scan_scattered_suggestions handlers."""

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
