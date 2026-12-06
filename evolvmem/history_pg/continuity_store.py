"""PG-backed continuity, context_session_start, project recall, and status store."""
from __future__ import annotations

from datetime import datetime, timezone
import hashlib
import json
import re
from typing import Any
import uuid

import psycopg
from psycopg.rows import dict_row

from evolvmem.history_pg.config import PgHistoryConfig, PgHistoryPool
from evolvmem.lan_sharing import LanError, validate_request_id


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _ws_fp(workspace_path: str, device_id: str) -> str:
    base = f"{device_id.strip()}::{workspace_path.strip()}"
    return hashlib.sha256(base.encode("utf-8")).hexdigest()[:32]


def _layer_hash(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _escape_like(q: str) -> str:
    return q.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


_GENERIC_PROJECT_FALLBACK_STOPWORDS = frozenset({
    "修复", "修改", "更新", "优化", "调整", "确认", "提交", "继续",
    "测试", "检查", "问题", "处理", "排查", "分析", "整理", "总结",
    "开始", "执行", "完成", "好的", "收到", "可以", "试试", "看看",
    "查看", "保存", "删除", "新增", "添加",
    "fix", "ok", "yes", "continue", "test", "check", "update",
})


def _format_project_summary(summary: str | None, *, max_len: int = 160) -> str:
    """Extract readable summary text from JSON or plain-text project summaries."""
    raw = str(summary or "").strip()
    if not raw:
        return ""
    text = raw
    if raw.startswith("{"):
        try:
            parsed = json.loads(raw)
        except (ValueError, TypeError):
            parsed = None
        if isinstance(parsed, dict):
            for key in ("purpose", "summary", "description", "headline"):
                val = parsed.get(key)
                if isinstance(val, str) and val.strip():
                    text = val.strip()
                    break
            else:
                text = ""
    text = re.sub(r"\s+", " ", text).strip()
    if max_len > 0 and len(text) > max_len:
        return text[: max_len - 1].rstrip() + "…"
    return text


class PgContinuityStore:
    """PostgreSQL runtime continuity and session-start context operations."""

    def __init__(self, config: PgHistoryConfig, *, pool: PgHistoryPool | None = None) -> None:
        self.config = config
        self.pool = pool or PgHistoryPool(config)

    @staticmethod
    def _resolve_canonical_project(
        conn: psycopg.Connection,
        *,
        project: str = "",
        workspace_path: str = "",
        repo_root_commit: str = "",
        default_if_empty: str = "",
    ) -> tuple[str, list[str]]:
        from evolvmem.history_pg.project_attribution import (
            is_generic_workspace,
            load_attribution_state,
            resolve_alias,
        )
        from evolvmem.history_pg.workspace_paths import normalize_workspace_path, workspace_key

        state = load_attribution_state(conn)
        raw_proj = str(project or "").strip()
        is_placeholder = raw_proj.lower() in ("", "general", "codex")
        canonical = ""

        # 1. Explicit non-placeholder project -> resolve alias chain
        if raw_proj and not is_placeholder:
            canonical = resolve_alias(raw_proj, state)

        # 2. Git root commit binding (survives clones, renames, cross-machine paths)
        rc = str(repo_root_commit or "").strip().lower()
        if not canonical and rc:
            rb = (state.get("repo_bindings") or {}).get(rc)
            if rb and str(rb.get("project") or "").strip():
                canonical = resolve_alias(str(rb["project"]).strip(), state)

        # 3. Bound dedicated workspace folder (skipping generic directories)
        if not canonical and str(workspace_path or "").strip():
            norm_ws = normalize_workspace_path(workspace_path)
            if norm_ws and not is_generic_workspace(norm_ws, state):
                wb = (state.get("workspace_bindings") or {}).get(workspace_key(norm_ws))
                if wb and str(wb.get("project") or "").strip():
                    canonical = resolve_alias(str(wb["project"]).strip(), state)

        if not canonical:
            canonical = resolve_alias(raw_proj, state) if raw_proj else default_if_empty

        if not canonical:
            return "", []

        # Collect canonical + all aliases pointing to canonical for recall queries
        surfaces: set[str] = {canonical.lower()}
        for src_low, m in (state.get("merges") or {}).items():
            if m.get("relation", "alias") != "alias":
                continue
            src = str(m.get("source_project") or src_low).strip()
            if resolve_alias(src, state) == canonical:
                surfaces.add(src.lower())
        for a_low, tgt in (state.get("aliases") or {}).items():
            if resolve_alias(tgt, state) == canonical:
                surfaces.add(a_low.lower())
        return canonical, sorted(surfaces)

    @staticmethod
    def _memory_revision(conn: psycopg.Connection) -> int:
        row = conn.execute("SELECT revision FROM em_runtime.lan_memory_revision WHERE id = 1").fetchone()
        return int(row["revision"]) if row else 0

    @staticmethod
    def _next_item_id(conn: psycopg.Connection) -> int:
        row = conn.execute(
            "SELECT nextval(pg_get_serial_sequence('em_runtime.context_items', 'id')) AS id"
        ).fetchone()
        return int(row["id"])

    @staticmethod
    def _upsert_project(conn: psycopg.Connection, project: str, now_utc: str) -> None:
        if not project:
            return
        conn.execute(
            "INSERT INTO em_runtime.context_project_registry (project, status, revision, created_at, updated_at, display_name) "
            "VALUES (%s, 'active', 1, %s, %s, %s) ON CONFLICT (project) DO NOTHING",
            (project, now_utc, now_utc, project),
        )

    def _upsert_checkpoint_item(
        self,
        conn: psycopg.Connection,
        *,
        project: str,
        ws_id: str,
        l0: str,
        l1: str,
        l2: str,
        now_utc: str,
    ) -> int:
        ident_key = f"continuity:{ws_id}"
        row = conn.execute(
            "SELECT id FROM em_runtime.context_items WHERE identity_key = %s",
            (ident_key,),
        ).fetchone()
        if row is None:
            item_id = int(
                conn.execute(
                    "INSERT INTO em_runtime.context_items "
                    "(identity_key, content_type, project, scope, status, tier, tags, importance, confidence, "
                    "source_state, source_count, created_at, updated_at, experience_payload, projects, personal_general) "
                    "VALUES (%s,'continuity',%s,'project','active','high','[]',8.0,0.9,'verified',1,%s,%s,'','[]',0) "
                    "RETURNING id",
                    (ident_key, project, now_utc, now_utc),
                ).fetchone()["id"]
            )
        else:
            item_id = int(row["id"])
            conn.execute(
                "UPDATE em_runtime.context_items SET updated_at=%s, project=COALESCE(NULLIF(%s,''), project), status='active' WHERE id=%s",
                (now_utc, project, item_id),
            )
        for layer_name, text in (("l0", l0), ("l1", l1), ("l2", l2)):
            if not text:
                continue
            existing = conn.execute(
                "SELECT id FROM em_runtime.context_layers WHERE item_id=%s AND layer=%s LIMIT 1",
                (item_id, layer_name),
            ).fetchone()
            h = _layer_hash(text)
            if existing is None:
                conn.execute(
                    "INSERT INTO em_runtime.context_layers (item_id, layer, content, content_hash, generator, created_at, updated_at) "
                    "VALUES (%s,%s,%s,%s,'pg_continuity',%s,%s)",
                    (item_id, layer_name, text, h, now_utc, now_utc),
                )
            else:
                conn.execute(
                    "UPDATE em_runtime.context_layers SET content=%s, content_hash=%s, updated_at=%s WHERE id=%s",
                    (text, h, now_utc, existing["id"]),
                )
        return item_id

    def memory_status(self, user_id: str, args: dict[str, Any], *, statement_timeout_ms: int | None = None) -> dict[str, Any]:
        dbname = self.config.resolve_user_history_db(user_id)
        with self.pool.connection(dbname, role_kind="reader", statement_timeout_ms=statement_timeout_ms) as conn:
            conn.row_factory = dict_row
            rev = self._memory_revision(conn)
            if args.get("detail") == "revision":
                return {"detail": "revision", "memory_revision": f"{rev}.0", "pg_backed": True}
            ctx_cnt = int(conn.execute("SELECT count(*) AS c FROM em_runtime.context_items WHERE status <> 'deleted'").fetchone()["c"])
            arch_cnt = int(conn.execute("SELECT count(*) AS c FROM em_runtime.session_archives").fetchone()["c"])
            ws_cnt = int(conn.execute("SELECT count(*) AS c FROM em_runtime.continuity_workstreams WHERE status='open'").fetchone()["c"])
            return {
                "available": True,
                "backend": "postgres",
                "memory_revision": f"{rev}.0",
                "active_memories": ctx_cnt,
                "session_archives": arch_cnt,
                "active_workstreams": ws_cnt,
                "context_ready": True,
                "embedding_dim": 768,
            }

    def context_session_start(self, user_id: str, args: dict[str, Any], *, statement_timeout_ms: int | None = None) -> dict[str, Any]:
        project = str(args.get("project") or "").strip()
        ws_path = str(args.get("workspace_path") or "").strip()
        dev_id = str(args.get("device_id") or "").strip()
        query = str(args.get("query") or "").strip()
        try:
            max_chars = max(200, min(int(args.get("max_chars") or 3200), 16000))
        except (TypeError, ValueError) as exc:
            raise LanError("invalid_arguments") from exc
        fp = _ws_fp(ws_path, dev_id) if ws_path and dev_id else ""

        dbname = self.config.resolve_user_history_db(user_id)
        raw_repo = args.get("repo_snapshot") if isinstance(args.get("repo_snapshot"), dict) else {}
        repo_rc = str(raw_repo.get("root_commit") or "").strip()
        with self.pool.connection(dbname, role_kind="reader", statement_timeout_ms=statement_timeout_ms) as conn:
            conn.row_factory = dict_row
            project, project_surfaces = self._resolve_canonical_project(
                conn, project=project, workspace_path=ws_path, repo_root_commit=repo_rc,
            )
            rev = self._memory_revision(conn)
            ws_row = None
            if fp and project_surfaces:
                ws_row = conn.execute(
                    "SELECT w.* FROM em_runtime.continuity_focus f "
                    "JOIN em_runtime.continuity_workstreams w ON w.id = f.workstream_id "
                    "WHERE lower(f.project)=ANY(%s) AND f.workspace_fingerprint=%s "
                    "AND NOT EXISTS (SELECT 1 FROM em_history.management_trash tp WHERE tp.kind='project' AND COALESCE(NULLIF(tp.project,''),tp.key)=w.project) "
                    "LIMIT 1",
                    (project_surfaces, fp),
                ).fetchone()
            if ws_row is None and project_surfaces:
                ws_row = conn.execute(
                    "SELECT * FROM em_runtime.continuity_workstreams w WHERE lower(w.project)=ANY(%s) AND w.status='open' "
                    "AND NOT EXISTS (SELECT 1 FROM em_history.management_trash tp WHERE tp.kind='project' AND COALESCE(NULLIF(tp.project,''),tp.key)=w.project) "
                    "ORDER BY w.updated_at DESC LIMIT 1",
                    (project_surfaces,),
                ).fetchone()

            disclosure = str(args.get("disclosure") or "").strip().lower()
            lines: list[str] = []
            selected_ids: list[int] = []
            if disclosure == "l0":
                if ws_row:
                    summary = ""
                    if ws_row.get("current_context_id"):
                        cid = int(ws_row["current_context_id"])
                        layers = conn.execute(
                            "SELECT layer, content FROM em_runtime.context_layers WHERE item_id=%s ORDER BY layer",
                            (cid,),
                        ).fetchall()
                        layer_text = {r["layer"]: r["content"] for r in layers}
                        raw = (layer_text.get("l0") or "").strip()
                        if not raw:
                            for ln in (layer_text.get("l1") or "").splitlines():
                                if ln.strip():
                                    raw = ln.strip()
                                    break
                        summary = re.sub(r"\s+", " ", raw).strip()
                        selected_ids.append(cid)
                    if not summary:
                        fallback_raw = str(ws_row.get("objective") or ws_row.get("title") or "").strip()
                        summary = re.sub(r"\s+", " ", fallback_raw).strip()
                    if len(summary) > 120:
                        summary = summary[:119].rstrip() + "…"
                    summary_part = f" {summary}" if summary else ""
                    lines.append(
                        f"当前断点：{ws_row['id']} (rev={ws_row['checkpoint_revision']}){summary_part}（续接请调 continuity_resume）"
                    )
                else:
                    lines.append(
                        f"当前项目：{project or 'general'}（暂无活跃断点；查历史决策请调 context_search 或 history_search）"
                    )
                block = "\n".join(lines)[:max_chars]
                return {
                    "project": project,
                    "block": block,
                    "selected_ids": selected_ids,
                    "used_chars": len(block),
                    "memory_revision": f"{rev}.0",
                    "workstream_id": ws_row["id"] if ws_row else "",
                    "checkpoint_revision": int(ws_row["checkpoint_revision"]) if ws_row else 0,
                    "continuation": {"workstream_id": ws_row["id"], "staleness": "fresh"} if ws_row else None,
                    "continuation_code": "ok" if ws_row else "no_active_workstream",
                    "disclosure": "l0",
                }

            if ws_row and ws_row.get("current_context_id"):
                cid = int(ws_row["current_context_id"])
                layers = conn.execute(
                    "SELECT layer, content FROM em_runtime.context_layers WHERE item_id=%s ORDER BY layer",
                    (cid,),
                ).fetchall()
                layer_text = {r["layer"]: r["content"] for r in layers}
                l1 = layer_text.get("l1") or layer_text.get("l0") or ""
                if l1:
                    lines.append(f"[Continuity workstream {ws_row['id']} rev={ws_row['checkpoint_revision']}]\n{l1}")
                    selected_ids.append(cid)

            ctx_rows = conn.execute(
                "SELECT ci.id, ci.project, COALESCE(cl.content, '') AS body "
                "FROM em_runtime.context_items ci "
                "LEFT JOIN em_runtime.context_layers cl ON cl.item_id = ci.id AND cl.layer = 'l1' "
                "WHERE ci.status='active' AND ci.content_type <> 'session_backfill' AND (%s = '' OR lower(ci.project) = ANY(%s)) "
                "AND NOT EXISTS (SELECT 1 FROM em_history.management_trash tp WHERE tp.kind='project' AND COALESCE(NULLIF(tp.project,''),tp.key)=ci.project) "
                "ORDER BY ci.updated_at DESC LIMIT 8",
                (project, project_surfaces or [""]),
            ).fetchall()
            for r in ctx_rows:
                cid = int(r["id"])
                if cid in selected_ids:
                    continue
                body = (r["body"] or "").strip()
                if body:
                    lines.append(f"- [{r['project'] or 'general'}] {body[:280]}")
                    selected_ids.append(cid)

            if not lines and query:
                hits = conn.execute(
                    "SELECT b.block_id, b.title, b.projects FROM em_history.blocks b "
                    "WHERE NOT EXISTS (SELECT 1 FROM em_history.management_trash t WHERE t.kind = 'block' AND t.key = b.block_id) "
                    "AND NOT (EXISTS (SELECT 1 FROM em_history.block_projects bp WHERE bp.block_id = b.block_id) "
                    "AND NOT EXISTS (SELECT 1 FROM em_history.block_projects bp WHERE bp.block_id = b.block_id "
                    "AND NOT EXISTS (SELECT 1 FROM em_history.management_trash tp WHERE tp.kind='project' AND COALESCE(NULLIF(tp.project,''),tp.key)=bp.project))) "
                    "ORDER BY b.observed_last_at DESC LIMIT 3"
                ).fetchall()
                for h in hits:
                    lines.append(f"- [history:{h['block_id']}] {h['title']}")

            block = "\n".join(lines)[:max_chars]
            if not block:
                block = f"[EvolvMem PG ready] project={project or 'general'} revision={rev}"
            return {
                "project": project,
                "block": block,
                "selected_ids": selected_ids,
                "used_chars": len(block),
                "memory_revision": f"{rev}.0",
                "workstream_id": ws_row["id"] if ws_row else "",
                "checkpoint_revision": int(ws_row["checkpoint_revision"]) if ws_row else 0,
                "continuation": {"workstream_id": ws_row["id"], "staleness": "fresh"} if ws_row else None,
                "continuation_code": "ok" if ws_row else "no_active_workstream",
            }

    def context_project_recall(self, user_id: str, args: dict[str, Any], *, statement_timeout_ms: int | None = None) -> dict[str, Any]:
        query = str(args.get("query") or "").strip()
        try:
            max_chars = max(200, min(int(args.get("max_chars") or 1200), 8000))
        except (TypeError, ValueError) as exc:
            raise LanError("invalid_arguments") from exc
        from evolvmem.project_mention_recall import detect_mentioned_projects

        dbname = self.config.resolve_user_history_db(user_id)
        with self.pool.connection(dbname, role_kind="reader", statement_timeout_ms=statement_timeout_ms) as conn:
            conn.row_factory = dict_row
            rows = conn.execute(
                "SELECT p.project, p.display_name, p.summary FROM em_history.projects p "
                "WHERE NOT EXISTS (SELECT 1 FROM em_history.management_trash tp WHERE tp.kind='project' "
                "AND COALESCE(NULLIF(tp.project,''),tp.key)=p.project) ORDER BY p.block_count DESC, p.project"
            ).fetchall()
            registered = conn.execute("SELECT alias, project FROM em_runtime.context_project_aliases").fetchall()
        by_name = {row["project"]: row for row in rows}
        aliases = [(row["alias"], row["project"]) for row in registered]
        aliases.extend((row["display_name"], row["project"]) for row in rows if row["display_name"])
        def normalize(value):
            return re.sub(r"(?<=[A-Za-z0-9])[-／/](?=[A-Za-z0-9])", "/", value)

        aliases.extend((name, name) for name in by_name)
        aliases = [(normalize(surface), name) for surface, name in aliases]
        mentions = detect_mentioned_projects(normalize(query), projects=list(by_name), aliases=aliases)
        matches = [by_name[m.project] for m in mentions]
        if not matches and query:
            # Preserve short partial-name and exact-phrase description searches without generic-word noise.
            needle = query.casefold()
            if len(needle) >= 2 and needle not in _GENERIC_PROJECT_FALLBACK_STOPWORDS:
                name_matches = [
                    r for r in rows
                    if needle in (r.get("project") or "").casefold()
                    or needle in (r.get("display_name") or "").casefold()
                ]
                seen_projects = {r["project"] for r in name_matches}
                summary_matches = []
                if len(needle) >= 3:
                    summary_matches = [
                        r for r in rows
                        if r["project"] not in seen_projects
                        and needle in _format_project_summary(r.get("summary"), max_len=2000).casefold()
                    ]
                matches = [*name_matches, *summary_matches][:5]
        if not query:
            matches = rows[:5]
        lines = []
        for r in matches:
            label = r.get("display_name") or r["project"]
            summary_text = _format_project_summary(r.get("summary"), max_len=160)
            lines.append(f"{r['project']}: {label} - {summary_text}" if summary_text else f"{r['project']}: {label}")
        return {"block": "\n".join(lines)[:max_chars], "matched_projects": [r["project"] for r in matches]}

    def context_search(self, user_id: str, args: dict[str, Any], *, statement_timeout_ms: int | None = None) -> dict[str, Any]:
        query = str(args.get("query") or "").strip()
        project = str(args.get("project") or "").strip()
        try:
            top_k = max(1, min(int(args.get("top_k") or 10), 20))
        except (TypeError, ValueError) as exc:
            raise LanError("invalid_arguments") from exc
        tokens = [t for t in query.split() if t][:8]
        dbname = self.config.resolve_user_history_db(user_id)
        with self.pool.connection(dbname, role_kind="reader", statement_timeout_ms=statement_timeout_ms) as conn:
            conn.row_factory = dict_row
            project, project_surfaces = self._resolve_canonical_project(conn, project=project)
            if len(tokens) <= 1:
                pat = f"%{_escape_like(query)}%"
                rows = conn.execute(
                    "SELECT ci.id, ci.project, ci.content_type, LEFT(cl.content, 300) AS snippet "
                    "FROM em_runtime.context_items ci JOIN em_runtime.context_layers cl ON cl.item_id = ci.id "
                    "WHERE ci.status='active' AND cl.layer='l1' AND (%s='' OR lower(ci.project)=ANY(%s)) AND (%s='' OR cl.content ILIKE %s ESCAPE '\\') "
                    "ORDER BY ci.updated_at DESC LIMIT %s",
                    (project, project_surfaces or [""], query, pat, top_k),
                ).fetchall()
                results = [{"id": int(r["id"]), "project": r["project"], "content_type": r["content_type"], "snippet": r["snippet"], "score": 1.0} for r in rows]
                return {"results": results, "count": len(results)}

            pats = [f"%{_escape_like(tok)}%" for tok in tokens]
            min_hits = 2 if len(tokens) >= 3 else 1
            sum_expr = " + ".join("CASE WHEN cl.content ILIKE %s ESCAPE '\\' THEN 1 ELSE 0 END" for _ in pats)
            or_ilike_expr = " OR ".join("cl.content ILIKE %s ESCAPE '\\'" for _ in pats)
            rows = conn.execute(
                f"WITH scored AS ("
                f" SELECT ci.id, ci.project, ci.content_type, LEFT(cl.content, 300) AS snippet, ci.updated_at,"
                f" ({sum_expr}) AS matched_count"
                f" FROM em_runtime.context_items ci"
                f" JOIN em_runtime.context_layers cl ON cl.item_id = ci.id"
                f" WHERE ci.status='active' AND cl.layer='l1'"
                f" AND (%s='' OR lower(ci.project)=ANY(%s))"
                f" AND ({or_ilike_expr})"
                f") "
                f"SELECT id, project, content_type, snippet, matched_count "
                f"FROM scored "
                f"WHERE matched_count >= %s "
                f"ORDER BY matched_count DESC, updated_at DESC "
                f"LIMIT %s",
                (*pats, project, project_surfaces or [""], *pats, min_hits, top_k),
            ).fetchall()
            results = [
                {
                    "id": int(r["id"]),
                    "project": r["project"],
                    "content_type": r["content_type"],
                    "snippet": r["snippet"],
                    "score": round(int(r["matched_count"]) / len(tokens), 4),
                }
                for r in rows
            ]
            return {"results": results, "count": len(results)}

    def context_read(self, user_id: str, args: dict[str, Any], *, statement_timeout_ms: int | None = None) -> dict[str, Any]:
        try:
            item_id = int(args.get("id") or 0)
        except (TypeError, ValueError) as exc:
            raise LanError("invalid_arguments") from exc
        layer = str(args.get("layer") or "L1").lower()
        if item_id <= 0 or layer not in ("l0", "l1", "l2"):
            raise LanError("invalid_arguments")
        dbname = self.config.resolve_user_history_db(user_id)
        with self.pool.connection(dbname, role_kind="reader", statement_timeout_ms=statement_timeout_ms) as conn:
            conn.row_factory = dict_row
            row = conn.execute(
                "SELECT ci.id, ci.project, cl.layer, cl.content FROM em_runtime.context_items ci "
                "JOIN em_runtime.context_layers cl ON cl.item_id = ci.id "
                "WHERE ci.id=%s AND cl.layer=%s AND ci.status <> 'deleted' LIMIT 1",
                (item_id, layer),
            ).fetchone()
            if row is None:
                raise LanError("context_not_found")
            return {"id": int(row["id"]), "project": row["project"], "layer": row["layer"], "content": row["content"]}

    @staticmethod
    def _parse_optional_nonneg_int(args: dict[str, Any], *keys: str) -> int | None:
        for k in keys:
            if k in args and args[k] is not None:
                val = args[k]
                if isinstance(val, bool) or not isinstance(val, int) or val < 0:
                    raise LanError("invalid_arguments")
                return int(val)
        return None

    @staticmethod
    def _build_checkpoint_layers(args: dict[str, Any], dev_id: str) -> tuple[str, str, str]:
        summary = str(args.get("summary") or args.get("objective") or args.get("state") or "Checkpoint saved").strip()
        next_step = str(args.get("next_step") or args.get("next_action") or "").strip()
        current_step = str(args.get("current_step") or "").strip()
        l0 = summary[:180]
        l1_parts = [summary]
        if current_step:
            l1_parts.append(f"Current: {current_step}")
        if next_step:
            l1_parts.append(f"Next: {next_step}")
        l1 = "\n".join(part for part in l1_parts if part).strip()
        l2_obj: dict[str, Any] = {"summary": summary, "next_step": next_step, "device_id": dev_id}
        for key in (
            "objective", "current_step", "next_action", "accepted_decisions",
            "completed_steps", "blockers", "adopted_experiences", "changes", "pending_checks",
        ):
            if args.get(key) not in (None, "", []):
                l2_obj[key] = args[key]
        l2 = json.dumps(l2_obj, ensure_ascii=False)
        return l0, l1, l2

    def _focus_revision(self, conn: psycopg.Connection, project: str, fp: str) -> tuple[str | None, int]:
        row = conn.execute(
            "SELECT workstream_id, revision FROM em_runtime.continuity_focus WHERE project=%s AND workspace_fingerprint=%s FOR UPDATE",
            (project, fp),
        ).fetchone()
        if not row:
            return None, 0
        return row["workstream_id"], int(row["revision"] or 0)

    def _upsert_focus(self, conn: psycopg.Connection, project: str, fp: str, ws_id: str, now_utc: str) -> int:
        row = conn.execute(
            "INSERT INTO em_runtime.continuity_focus (project, workspace_fingerprint, workstream_id, revision, updated_at) "
            "VALUES (%s,%s,%s,1,%s) "
            "ON CONFLICT (project, workspace_fingerprint) DO UPDATE SET "
            "workstream_id=EXCLUDED.workstream_id, revision=em_runtime.continuity_focus.revision + 1, updated_at=EXCLUDED.updated_at "
            "RETURNING revision",
            (project, fp, ws_id, now_utc),
        ).fetchone()
        return int(row["revision"]) if row else 1

    def continuity_begin(self, user_id: str, args: dict[str, Any], *, statement_timeout_ms: int | None = None) -> dict[str, Any]:
        req_id = str(args.get("request_id") or "")
        validate_request_id(req_id)
        project = str(args.get("project") or "general").strip() or "general"
        alias = str(args.get("alias") or "").strip()
        ws_path = str(args.get("workspace_path") or "").strip()
        dev_id = str(args.get("device_id") or "default").strip() or "default"
        fp = _ws_fp(ws_path or project, dev_id)
        now_utc = _utc_now()
        make_focus = args.get("make_focus")
        want_focus = True if make_focus is None else bool(make_focus)
        payload_hash = hashlib.sha256(json.dumps(args, sort_keys=True, ensure_ascii=False).encode("utf-8")).hexdigest()

        raw_repo = args.get("repo_snapshot")
        if raw_repo is None:
            repo: dict[str, Any] = {}
        elif isinstance(raw_repo, dict):
            repo = raw_repo
        else:
            raise LanError("invalid_arguments")

        dbname = self.config.resolve_user_history_db(user_id)
        with self.pool.connection(dbname, role_kind="writer", statement_timeout_ms=statement_timeout_ms) as conn:
            conn.row_factory = dict_row
            project, _ = self._resolve_canonical_project(
                conn, project=project, workspace_path=ws_path,
                repo_root_commit=str(repo.get("root_commit") or ""), default_if_empty="general",
            )
            if not ws_path:
                fp = _ws_fp(project, dev_id)
            conn.execute("SELECT pg_advisory_xact_lock(hashtext(%s), hashtext(%s))", (project, fp))
            prev = conn.execute(
                "SELECT payload_hash, result FROM em_runtime.lan_write_requests WHERE user_id=%s AND tool=%s AND request_id=%s",
                (user_id, "continuity_begin", req_id),
            ).fetchone()
            if prev is not None:
                if prev["payload_hash"] != payload_hash:
                    raise LanError("request_id_conflict")
                return json.loads(prev["result"])

            self._upsert_project(conn, project, now_utc)
            if alias and alias.lower() != project.lower():
                existing_alias = conn.execute(
                    "SELECT project FROM em_runtime.context_project_aliases WHERE lower(alias)=lower(%s) LIMIT 1",
                    (alias,),
                ).fetchone()
                if existing_alias and str(existing_alias["project"]).lower() != project.lower():
                    raise LanError("alias_conflict")
                if not existing_alias:
                    conn.execute(
                        "INSERT INTO em_runtime.context_project_aliases (alias, project, created_at) VALUES (%s, %s, %s) ON CONFLICT DO NOTHING",
                        (alias, project, now_utc),
                    )

            ws = conn.execute(
                "SELECT * FROM em_runtime.continuity_workstreams WHERE project=%s AND workspace_fingerprint=%s AND status IN ('open','paused','blocked') "
                "ORDER BY updated_at DESC LIMIT 1 FOR UPDATE",
                (project, fp),
            ).fetchone()
            focused_ws_id, focus_rev = self._focus_revision(conn, project, fp)

            if ws is not None:
                # Replay / existing open workstream: preserve existing progress and never steal active focus.
                ws_id = ws["id"]
                if want_focus and not focused_ws_id:
                    focus_rev = self._upsert_focus(conn, project, fp, ws_id, now_utc)
                    focused_ws_id = ws_id
                layers = conn.execute(
                    "SELECT layer, content FROM em_runtime.context_layers WHERE item_id=%s",
                    (ws["current_context_id"],),
                ).fetchall()
                ckpt = {r["layer"].lower(): r["content"] for r in layers}
                result = {
                    "ok": True,
                    "created": False,
                    "workstream_id": ws_id,
                    "project": project,
                    "status": ws["status"],
                    "checkpoint_revision": int(ws["checkpoint_revision"]),
                    "state_version": int(ws["state_version"]),
                    "focus_revision": focus_rev,
                    "focused": focused_ws_id == ws_id,
                    "context_id": int(ws["current_context_id"]),
                    "checkpoint": ckpt,
                }
                conn.execute(
                    "INSERT INTO em_runtime.lan_write_requests (user_id, tool, request_id, payload_hash, result) VALUES (%s,%s,%s,%s,%s) ON CONFLICT DO NOTHING",
                    (user_id, "continuity_begin", req_id, payload_hash, json.dumps(result, ensure_ascii=False)),
                )
                return result

            ws_id = f"ws-{uuid.uuid4().hex[:16]}"
            l0, l1, l2 = self._build_checkpoint_layers(args, dev_id)
            cid = self._upsert_checkpoint_item(conn, project=project, ws_id=ws_id, l0=l0, l1=l1, l2=l2, now_utc=now_utc)
            conn.execute(
                "INSERT INTO em_runtime.continuity_workstreams "
                "(id, project, workspace_fingerprint, current_context_id, checkpoint_revision, state_version, status, "
                "repo_kind, repo_branch, repo_root_commit, repo_head_commit, created_at, updated_at) "
                "VALUES (%s,%s,%s,%s,1,1,'open',%s,%s,%s,%s,%s,%s)",
                (ws_id, project, fp, cid, ("git" if str(repo.get("kind") or "") == "git" else "non_git"),
                 str(repo.get("branch") or ""), str(repo.get("root_commit") or ""), str(repo.get("head_commit") or ""), now_utc, now_utc),
            )
            if want_focus and not focused_ws_id:
                focus_rev = self._upsert_focus(conn, project, fp, ws_id, now_utc)
                focused_ws_id = ws_id
            conn.execute(
                "INSERT INTO em_runtime.continuity_events (workstream_id, event_type, before_revision, after_revision, before_state_version, after_state_version, error_code, created_at) "
                "VALUES (%s,'continuity_begin',0,1,0,1,'',%s)",
                (ws_id, now_utc),
            )
            conn.execute(
                "INSERT INTO em_runtime.lan_memory_revision (id, revision) VALUES (1, 1) "
                "ON CONFLICT (id) DO UPDATE SET revision = em_runtime.lan_memory_revision.revision + 1"
            )
            result = {
                "ok": True,
                "created": True,
                "workstream_id": ws_id,
                "project": project,
                "status": "open",
                "checkpoint_revision": 1,
                "state_version": 1,
                "focus_revision": focus_rev,
                "focused": focused_ws_id == ws_id,
                "context_id": cid,
                "checkpoint": {"l0": l0, "l1": l1, "l2": l2},
            }
            conn.execute(
                "INSERT INTO em_runtime.cutover_write_journal (library_key, request_id, actor_id, op_type, target_table, target_key, payload) "
                "VALUES (%s,%s,%s,'continuity_begin','em_runtime.continuity_workstreams',%s,%s::jsonb) ON CONFLICT DO NOTHING",
                (user_id, req_id, user_id, ws_id, json.dumps({
                    "workstream_id": ws_id, "project": project, "workspace_fingerprint": fp, "context_id": cid,
                    "checkpoint_revision": 1, "l0": l0, "l1": l1, "l2": l2, "now_utc": now_utc,
                }, ensure_ascii=False)),
            )
            conn.execute(
                "INSERT INTO em_runtime.lan_write_requests (user_id, tool, request_id, payload_hash, result) VALUES (%s,%s,%s,%s,%s) ON CONFLICT DO NOTHING",
                (user_id, "continuity_begin", req_id, payload_hash, json.dumps(result, ensure_ascii=False)),
            )
            return result

    def continuity_checkpoint(self, user_id: str, args: dict[str, Any], *, op_name: str = "continuity_checkpoint", statement_timeout_ms: int | None = None) -> dict[str, Any]:
        req_id = str(args.get("request_id") or "")
        validate_request_id(req_id)
        action = str(args.get("action") or "").strip().lower()
        target_ws_id = str(args.get("workstream_id") or "").strip()
        project = str(args.get("project") or args.get("project_hint") or "general").strip() or "general"
        ws_path = str(args.get("workspace_path") or "").strip()
        dev_id = str(args.get("device_id") or "default").strip() or "default"
        exp_rev = self._parse_optional_nonneg_int(args, "expected_checkpoint_revision", "expected_revision")
        exp_sv = self._parse_optional_nonneg_int(args, "expected_state_version")
        exp_focus_rev = self._parse_optional_nonneg_int(args, "expected_focus_revision")
        make_focus = args.get("make_focus")
        want_focus = True if make_focus is None else bool(make_focus)
        fp = _ws_fp(ws_path or project, dev_id)
        now_utc = _utc_now()
        payload_hash = hashlib.sha256(json.dumps(args, sort_keys=True, ensure_ascii=False).encode("utf-8")).hexdigest()

        raw_repo = args.get("repo_snapshot")
        if raw_repo is None:
            repo: dict[str, Any] = {}
        elif isinstance(raw_repo, dict):
            repo = raw_repo
        else:
            raise LanError("invalid_arguments")

        dbname = self.config.resolve_user_history_db(user_id)
        with self.pool.connection(dbname, role_kind="writer", statement_timeout_ms=statement_timeout_ms) as conn:
            conn.row_factory = dict_row
            project, project_surfaces = self._resolve_canonical_project(
                conn,
                project=project,
                workspace_path=ws_path,
                repo_root_commit=str(repo.get("root_commit") or ""),
                default_if_empty="general",
            )
            if not ws_path:
                fp = _ws_fp(project, dev_id)
            conn.execute("SELECT pg_advisory_xact_lock(hashtext(%s), hashtext(%s))", (project, fp))
            prev = conn.execute(
                "SELECT payload_hash, result FROM em_runtime.lan_write_requests WHERE user_id=%s AND tool=%s AND request_id=%s",
                (user_id, op_name, req_id),
            ).fetchone()
            if prev is not None:
                if prev["payload_hash"] != payload_hash:
                    raise LanError("request_id_conflict")
                return json.loads(prev["result"])

            self._upsert_project(conn, project, now_utc)
            if action == "clear_focus":
                _, cur_focus_rev = self._focus_revision(conn, project, fp)
                if exp_focus_rev is not None and exp_focus_rev != cur_focus_rev:
                    raise LanError("focus_conflict")
                conn.execute("DELETE FROM em_runtime.continuity_focus WHERE project=%s AND workspace_fingerprint=%s", (project, fp))
                result = {"ok": True, "project": project, "focus_revision": cur_focus_rev}
                conn.execute(
                    "INSERT INTO em_runtime.lan_write_requests (user_id, tool, request_id, payload_hash, result) VALUES (%s,%s,%s,%s,%s) ON CONFLICT DO NOTHING",
                    (user_id, op_name, req_id, payload_hash, json.dumps(result, ensure_ascii=False)),
                )
                return result

            ws = None
            if target_ws_id:
                ws = conn.execute(
                    "SELECT * FROM em_runtime.continuity_workstreams WHERE id=%s FOR UPDATE",
                    (target_ws_id,),
                ).fetchone()
                if ws is None:
                    raise LanError("workstream_not_found")
                if project_surfaces and ws["project"].lower() not in project_surfaces and str(args.get("project") or args.get("project_hint") or "").strip():
                    raise LanError("workstream_not_found")
                project = ws["project"]
            elif action != "create":
                ws = conn.execute(
                    "SELECT * FROM em_runtime.continuity_workstreams WHERE project=%s AND workspace_fingerprint=%s AND status IN ('open','paused','blocked') "
                    "ORDER BY updated_at DESC LIMIT 1 FOR UPDATE",
                    (project, fp),
                ).fetchone()

            _, cur_focus_rev = self._focus_revision(conn, project, fp)
            if exp_focus_rev is not None and exp_focus_rev != cur_focus_rev:
                raise LanError("focus_conflict")

            if ws is None:
                if exp_rev not in (None, 0) or exp_sv not in (None, 0):
                    raise LanError("revision_conflict")
                if action in ("update", "pause", "resume", "block", "unblock", "complete", "cancel", "switch_focus"):
                    raise LanError("workstream_not_found")
                ws_id = f"ws-{uuid.uuid4().hex[:16]}"
                before_rev, after_rev = 0, 1
                before_sv, after_sv = 0, 1
                next_status = "open"
                l0, l1, l2 = self._build_checkpoint_layers(args, dev_id)
                cid = self._upsert_checkpoint_item(conn, project=project, ws_id=ws_id, l0=l0, l1=l1, l2=l2, now_utc=now_utc)
                conn.execute(
                    "INSERT INTO em_runtime.continuity_workstreams "
                    "(id, project, workspace_fingerprint, current_context_id, checkpoint_revision, state_version, status, "
                    "repo_kind, repo_branch, repo_root_commit, repo_head_commit, created_at, updated_at) "
                    "VALUES (%s,%s,%s,%s,%s,%s,'open',%s,%s,%s,%s,%s,%s)",
                    (ws_id, project, fp, cid, after_rev, after_sv, ("git" if str(repo.get("kind") or "") == "git" else "non_git"),
                     str(repo.get("branch") or ""), str(repo.get("root_commit") or ""), str(repo.get("head_commit") or ""), now_utc, now_utc),
                )
            else:
                ws_id = ws["id"]
                before_rev = int(ws["checkpoint_revision"])
                before_sv = int(ws["state_version"])
                if action == "create":
                    raise LanError("revision_conflict")
                if exp_rev is not None and exp_rev != before_rev:
                    raise LanError("revision_conflict")
                if exp_sv is not None and exp_sv != before_sv:
                    raise LanError("revision_conflict")

                if action == "switch_focus":
                    if ws["status"] in ("completed", "cancelled"):
                        raise LanError("focus_conflict")
                    focus_rev = self._upsert_focus(conn, project, ws["workspace_fingerprint"] or fp, ws_id, now_utc)
                    conn.execute(
                        "INSERT INTO em_runtime.continuity_events (workstream_id, event_type, before_revision, after_revision, before_state_version, after_state_version, error_code, created_at) "
                        "VALUES (%s,'switch_focus',%s,%s,%s,%s,'',%s)",
                        (ws_id, before_rev, before_rev, before_sv, before_sv, now_utc),
                    )
                    result = {
                        "ok": True,
                        "workstream_id": ws_id,
                        "checkpoint_revision": before_rev,
                        "state_version": before_sv,
                        "focus_revision": focus_rev,
                        "context_id": int(ws["current_context_id"]),
                        "project": project,
                        "status": ws["status"],
                    }
                    conn.execute(
                        "INSERT INTO em_runtime.lan_write_requests (user_id, tool, request_id, payload_hash, result) VALUES (%s,%s,%s,%s,%s) ON CONFLICT DO NOTHING",
                        (user_id, op_name, req_id, payload_hash, json.dumps(result, ensure_ascii=False)),
                    )
                    return result

                status_map = {
                    "pause": "paused",
                    "block": "blocked",
                    "resume": "open",
                    "unblock": "open",
                    "complete": "completed",
                    "cancel": "cancelled",
                }
                next_status = status_map.get(action, ws["status"])
                completed_at = now_utc if next_status in ("completed", "cancelled") else ws.get("completed_at")
                after_rev = before_rev + 1
                after_sv = before_sv + 1
                l0, l1, l2 = self._build_checkpoint_layers(args, dev_id)
                cid = self._upsert_checkpoint_item(conn, project=project, ws_id=ws_id, l0=l0, l1=l1, l2=l2, now_utc=now_utc)
                conn.execute(
                    "UPDATE em_runtime.continuity_workstreams SET current_context_id=%s, checkpoint_revision=%s, state_version=%s, status=%s, completed_at=%s, updated_at=%s WHERE id=%s",
                    (cid, after_rev, after_sv, next_status, completed_at, now_utc, ws_id),
                )

            focus_rev = cur_focus_rev
            if want_focus and next_status not in ("completed", "cancelled"):
                focus_rev = self._upsert_focus(conn, project, fp, ws_id, now_utc)
            conn.execute(
                "INSERT INTO em_runtime.continuity_events (workstream_id, event_type, before_revision, after_revision, before_state_version, after_state_version, error_code, created_at) "
                "VALUES (%s,%s,%s,%s,%s,%s,'',%s)",
                (ws_id, action or op_name, before_rev, after_rev, before_sv, after_sv, now_utc),
            )
            conn.execute(
                "INSERT INTO em_runtime.lan_memory_revision (id, revision) VALUES (1, 1) "
                "ON CONFLICT (id) DO UPDATE SET revision = em_runtime.lan_memory_revision.revision + 1"
            )
            result = {
                "ok": True,
                "workstream_id": ws_id,
                "checkpoint_revision": after_rev,
                "state_version": after_sv,
                "focus_revision": focus_rev,
                "status": next_status,
                "context_id": cid,
                "project": project,
            }
            conn.execute(
                "INSERT INTO em_runtime.cutover_write_journal (library_key, request_id, actor_id, op_type, target_table, target_key, payload) "
                "VALUES (%s,%s,%s,%s,'em_runtime.continuity_workstreams',%s,%s::jsonb) ON CONFLICT DO NOTHING",
                (user_id, req_id, user_id, op_name, ws_id, json.dumps({
                    "workstream_id": ws_id, "project": project, "workspace_fingerprint": fp, "context_id": cid,
                    "checkpoint_revision": after_rev, "state_version": after_sv, "l0": l0, "l1": l1, "l2": l2, "now_utc": now_utc,
                }, ensure_ascii=False)),
            )
            conn.execute(
                "INSERT INTO em_runtime.lan_write_requests (user_id, tool, request_id, payload_hash, result) VALUES (%s,%s,%s,%s,%s) ON CONFLICT DO NOTHING",
                (user_id, op_name, req_id, payload_hash, json.dumps(result, ensure_ascii=False)),
            )
            return result

    def continuity_resume(self, user_id: str, args: dict[str, Any], *, statement_timeout_ms: int | None = None) -> dict[str, Any]:
        project = str(args.get("project") or args.get("project_hint") or "").strip()
        ws_path = str(args.get("workspace_path") or "").strip()
        dev_id = str(args.get("device_id") or "").strip()
        fp = _ws_fp(ws_path, dev_id) if ws_path and dev_id else ""
        dbname = self.config.resolve_user_history_db(user_id)
        raw_repo = args.get("repo_snapshot") if isinstance(args.get("repo_snapshot"), dict) else {}
        with self.pool.connection(dbname, role_kind="reader", statement_timeout_ms=statement_timeout_ms) as conn:
            conn.row_factory = dict_row
            project, project_surfaces = self._resolve_canonical_project(
                conn, project=project, workspace_path=ws_path, repo_root_commit=str(raw_repo.get("root_commit") or ""),
            )
            ws = None
            staleness = "fresh"
            focus_rev = 0
            if fp and project_surfaces:
                f_row = conn.execute(
                    "SELECT workstream_id, revision FROM em_runtime.continuity_focus WHERE lower(project)=ANY(%s) AND workspace_fingerprint=%s LIMIT 1",
                    (project_surfaces, fp),
                ).fetchone()
                if f_row:
                    focus_rev = int(f_row["revision"] or 0)
                    if f_row["workstream_id"]:
                        ws = conn.execute(
                            "SELECT * FROM em_runtime.continuity_workstreams WHERE id=%s",
                            (f_row["workstream_id"],),
                        ).fetchone()
            if ws is None and fp and project_surfaces:
                ws = conn.execute(
                    "SELECT * FROM em_runtime.continuity_workstreams WHERE lower(project)=ANY(%s) AND workspace_fingerprint=%s ORDER BY updated_at DESC LIMIT 1",
                    (project_surfaces, fp),
                ).fetchone()
            if ws is None and project_surfaces:
                ws = conn.execute(
                    "SELECT * FROM em_runtime.continuity_workstreams WHERE lower(project)=ANY(%s) ORDER BY updated_at DESC LIMIT 1",
                    (project_surfaces,),
                ).fetchone()
                if ws is not None and fp:
                    staleness = "workspace_mismatch"
            if ws is None:
                return {"found": False, "staleness": "none", "checkpoint": {}}
            layers = conn.execute("SELECT layer, content FROM em_runtime.context_layers WHERE item_id=%s", (ws["current_context_id"],)).fetchall()
            ckpt = {r["layer"].lower(): r["content"] for r in layers}
            return {
                "found": True,
                "workstream_id": ws["id"],
                "project": ws["project"],
                "status": ws["status"],
                "checkpoint_revision": int(ws["checkpoint_revision"]),
                "state_version": int(ws["state_version"]),
                "focus_revision": focus_rev,
                "staleness": staleness,
                "checkpoint": ckpt,
            }

    @staticmethod
    def _tokenize_find_query(query: str) -> list[str]:
        q = query.strip().casefold()
        if not q:
            return []
        tokens = [q]
        for part in re.findall(r"[A-Za-z0-9_./:-]{2,}|[\u4e00-\u9fff]{2,}", q):
            if part not in tokens:
                tokens.append(part)
        return tokens

    def continuity_find(self, user_id: str, args: dict[str, Any], *, statement_timeout_ms: int | None = None) -> dict[str, Any]:
        query = str(args.get("query") or args.get("keyword") or args.get("keywords") or "").strip()
        project_filter = str(args.get("project") or args.get("project_hint") or "").strip()
        ws_path = str(args.get("workspace_path") or "").strip()
        dev_id = str(args.get("device_id") or "").strip()
        status_mode = str(args.get("status") or "unfinished").strip().lower()
        try:
            limit = max(1, min(int(args.get("limit") or 10), 50))
        except (TypeError, ValueError) as exc:
            raise LanError("invalid_arguments") from exc
        if not query and not project_filter:
            return {"found": False, "query": "", "count": 0, "candidates": [], "read_only": True}

        fp = _ws_fp(ws_path, dev_id) if ws_path and dev_id else ""
        tokens = self._tokenize_find_query(query)
        dbname = self.config.resolve_user_history_db(user_id)
        with self.pool.connection(dbname, role_kind="reader", statement_timeout_ms=statement_timeout_ms) as conn:
            conn.row_factory = dict_row
            filter_surfaces: list[str] = []
            if project_filter:
                _, filter_surfaces = self._resolve_canonical_project(conn, project=project_filter)

            if status_mode == "all":
                status_clause = "TRUE"
            elif status_mode in ("open", "paused", "blocked", "completed", "cancelled"):
                status_clause = "w.status = %s"
            else:
                status_clause = "w.status IN ('open', 'paused', 'blocked')"

            sql = (
                "SELECT w.id, w.project, w.workspace_fingerprint, w.current_context_id, "
                "w.checkpoint_revision, w.state_version, w.status, w.updated_at, "
                "COALESCE(p.display_name, '') AS display_name, COALESCE(p.summary, '') AS project_summary "
                "FROM em_runtime.continuity_workstreams w "
                "LEFT JOIN em_history.projects p ON lower(p.project) = lower(w.project) "
                f"WHERE {status_clause} "
                "AND NOT EXISTS (SELECT 1 FROM em_history.management_trash tp WHERE tp.kind='project' AND COALESCE(NULLIF(tp.project,''),tp.key)=w.project) "
                "ORDER BY w.updated_at DESC LIMIT 200"
            )
            params: tuple[Any, ...] = (status_mode,) if status_mode in ("open", "paused", "blocked", "completed", "cancelled") else ()
            ws_rows = conn.execute(sql, params).fetchall()
            if not ws_rows:
                return {"found": False, "query": query, "count": 0, "candidates": [], "read_only": True}

            cids = [int(r["current_context_id"]) for r in ws_rows if r.get("current_context_id")]
            layers_by_cid: dict[int, dict[str, str]] = {}
            if cids:
                for lr in conn.execute(
                    "SELECT item_id, layer, content FROM em_runtime.context_layers WHERE item_id = ANY(%s)",
                    (cids,),
                ).fetchall():
                    layers_by_cid.setdefault(int(lr["item_id"]), {})[str(lr["layer"]).lower()] = str(lr["content"] or "")

            aliases_by_proj: dict[str, list[str]] = {}
            for ar in conn.execute("SELECT alias, project FROM em_runtime.context_project_aliases").fetchall():
                aliases_by_proj.setdefault(str(ar["project"] or "").lower(), []).append(str(ar["alias"] or ""))

            scored: list[dict[str, Any]] = []
            for r in ws_rows:
                proj_name = str(r["project"] or "")
                proj_low = proj_name.casefold()
                if filter_surfaces and proj_low not in filter_surfaces:
                    continue
                ckpt = layers_by_cid.get(int(r["current_context_id"]), {})
                l0 = ckpt.get("l0", "")
                l1 = ckpt.get("l1", "")
                l2 = ckpt.get("l2", "")
                proj_aliases = aliases_by_proj.get(proj_low, [])
                disp = str(r.get("display_name") or "")
                psumm = str(r.get("project_summary") or "")

                score = 0.0
                match_fields: set[str] = set()
                if not tokens:
                    score = 1.0
                    match_fields.add("project")
                else:
                    q_low = tokens[0]
                    if q_low == proj_low or any(q_low == a.casefold() for a in proj_aliases) or (disp and q_low == disp.casefold()):
                        score += 10.0
                        match_fields.add("project")
                    for tok in tokens:
                        weight = 4.0 if tok == q_low else 1.5
                        if tok in proj_low:
                            score += weight * 2.0
                            match_fields.add("project")
                        if disp and tok in disp.casefold():
                            score += weight * 1.8
                            match_fields.add("display_name")
                        if any(tok in a.casefold() for a in proj_aliases):
                            score += weight * 1.8
                            match_fields.add("alias")
                        if tok in str(r["id"]).casefold():
                            score += weight * 1.5
                            match_fields.add("workstream_id")
                        if tok in l0.casefold() or tok in l1.casefold():
                            score += weight * 1.5
                            match_fields.add("checkpoint")
                        elif tok in l2.casefold():
                            score += weight * 1.0
                            match_fields.add("checkpoint_detail")
                        if psumm and tok in psumm.casefold():
                            score += weight * 0.6
                            match_fields.add("project_summary")
                if score <= 0:
                    continue

                if fp:
                    staleness = "fresh" if fp == str(r.get("workspace_fingerprint") or "") else "workspace_mismatch"
                else:
                    staleness = "unverified"

                snippet = (l1 or l0 or psumm or proj_name)[:320]
                scored.append({
                    "workstream_id": r["id"],
                    "project": proj_name,
                    "display_name": disp or proj_name,
                    "status": r["status"],
                    "checkpoint_revision": int(r["checkpoint_revision"]),
                    "state_version": int(r["state_version"]),
                    "updated_at": r["updated_at"],
                    "staleness": staleness,
                    "snippet": snippet,
                    "match_fields": sorted(match_fields),
                    "score": round(score, 3),
                    "_ckpt": ckpt,
                })

            scored.sort(key=lambda item: (item["score"], str(item["updated_at"])), reverse=True)
            top = scored[:limit]
            include_ckpt = len(top) == 1
            candidates = []
            for item in top:
                ckpt_data = item.pop("_ckpt")
                if include_ckpt:
                    item["checkpoint"] = ckpt_data
                candidates.append(item)

            return {
                "found": bool(candidates),
                "query": query,
                "count": len(candidates),
                "candidates": candidates,
                "read_only": True,
            }

    def continuity_list(self, user_id: str, args: dict[str, Any], *, statement_timeout_ms: int | None = None) -> dict[str, Any]:
        project = str(args.get("project") or "").strip()
        dbname = self.config.resolve_user_history_db(user_id)
        with self.pool.connection(dbname, role_kind="reader", statement_timeout_ms=statement_timeout_ms) as conn:
            conn.row_factory = dict_row
            project, project_surfaces = self._resolve_canonical_project(conn, project=project)
            rows = conn.execute(
                "SELECT id, project, checkpoint_revision, state_version, status, updated_at FROM em_runtime.continuity_workstreams "
                "WHERE (%s='' OR lower(project)=ANY(%s)) ORDER BY updated_at DESC LIMIT 20",
                (project, project_surfaces or [""]),
            ).fetchall()
            return {"workstreams": [dict(r) for r in rows]}

    def dispatch(self, user_id: str, name: str, args: dict[str, Any], *, statement_timeout_ms: int | None = None) -> dict[str, Any]:
        if name in ("memory_status", "context_status"):
            return self.memory_status(user_id, args, statement_timeout_ms=statement_timeout_ms)
        if name == "context_session_start":
            return self.context_session_start(user_id, args, statement_timeout_ms=statement_timeout_ms)
        if name == "context_project_recall":
            return self.context_project_recall(user_id, args, statement_timeout_ms=statement_timeout_ms)
        if name == "context_search":
            return self.context_search(user_id, args, statement_timeout_ms=statement_timeout_ms)
        if name == "context_read":
            return self.context_read(user_id, args, statement_timeout_ms=statement_timeout_ms)
        if name == "continuity_begin":
            return self.continuity_begin(user_id, args, statement_timeout_ms=statement_timeout_ms)
        if name == "continuity_checkpoint":
            return self.continuity_checkpoint(user_id, args, op_name=name, statement_timeout_ms=statement_timeout_ms)
        if name == "continuity_resume":
            return self.continuity_resume(user_id, args, statement_timeout_ms=statement_timeout_ms)
        if name == "continuity_find":
            return self.continuity_find(user_id, args, statement_timeout_ms=statement_timeout_ms)
        if name == "continuity_list":
            return self.continuity_list(user_id, args, statement_timeout_ms=statement_timeout_ms)
        raise LanError("unsupported_tool")
