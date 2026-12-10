"""PG-backed candidate history reader, hybrid FTS+trigram+vector search, and delete/restore state."""
from __future__ import annotations

from datetime import datetime, timezone
import hashlib
import json
import mimetypes
import os
from pathlib import Path
import time
from typing import Any
from urllib.parse import unquote
import uuid

from evolvmem.history_pg.config import PgHistoryConfig, load_pg_history_config

_TRASH_PROJ_SQL = "COALESCE(NULLIF(tp.project, ''), tp.key)"
_LEGACY_VISIBLE_BLOCK_SQL = (
    "NOT EXISTS (SELECT 1 FROM em_history.candidate_meta agent WHERE agent.key = 'workspace_projection:v1:agent:' || b.block_id "
    "AND agent.value = b.block_sha256 || ':' || b.source_archive_ids) "
    "AND NOT EXISTS (SELECT 1 FROM em_history.management_trash t WHERE t.kind = 'block' AND t.key = b.block_id) "
    "AND NOT ("
    "  EXISTS (SELECT 1 FROM em_history.block_projects bp WHERE bp.block_id = b.block_id) "
    "  AND NOT EXISTS ("
    "    SELECT 1 FROM em_history.block_projects bp "
    "    WHERE bp.block_id = b.block_id "
    "      AND NOT EXISTS (SELECT 1 FROM em_history.management_trash tp WHERE tp.kind = 'project' AND " + _TRASH_PROJ_SQL + " = bp.project) "
    "      AND NOT EXISTS (SELECT 1 FROM em_history.management_trash tpb WHERE tpb.kind = 'project_block' AND tpb.project = bp.project AND tpb.key = b.block_id)"
    "  )"
    ")"
)
_VISIBLE_BLOCK_SQL = (
    _LEGACY_VISIBLE_BLOCK_SQL +
    " AND NOT EXISTS (SELECT 1 FROM em_history.candidate_meta wf "
    "JOIN em_history.management_trash wt ON wt.kind = 'workspace' "
    "AND wt.key = wf.value WHERE wf.key = 'workspace_projection:v1:folder:' || b.block_id "
    "AND wf.value <> '')"
)


def _vec_literal(vec: list[float] | tuple[float, ...]) -> str:
    return "[" + ",".join(f"{float(x):.6f}" for x in vec) + "]"


def _escape_like(q: str) -> str:
    return q.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


_SMALL_BLOCK_FILTER_LIMIT = 100
_BLOCK_VEC_MIN_SIM = 0.33
_MSG_VEC_MIN_SIM = 0.36
_VEC_RELATIVE_MARGIN = 0.14


def _extract_snippet(text: str, terms: list[str], *, max_len: int = 200) -> str:
    raw = " ".join(str(text or "").split()).strip()
    if not raw or len(raw) <= max_len:
        return raw[:max_len]
    low = raw.lower()
    pos = -1
    for term in terms:
        if not term:
            continue
        idx = low.find(term.lower())
        if idx >= 0 and (pos < 0 or idx < pos):
            pos = idx
    if pos < 0:
        return raw[:max_len]
    half = max(32, (max_len - 20) // 2)
    start = max(0, pos - half)
    end = min(len(raw), start + max_len)
    if end - start < max_len:
        start = max(0, end - max_len)
    prefix = "…" if start > 0 else ""
    suffix = "…" if end < len(raw) else ""
    return f"{prefix}{raw[start:end]}{suffix}"


class PgHistoryCandidateReader:
    """Drop-in PostgreSQL replacement for SQLite HistoryCandidateReader & ManagedReader."""

    def __init__(
        self,
        pg_config: PgHistoryConfig | None = None,
        *,
        dbname: str | None = None,
        user_id: str = "",
        embedder: Any = None,
        attachments_dir: Path | str | None = None,
    ) -> None:
        self._cfg = pg_config if pg_config is not None else load_pg_history_config()
        self._dbname = dbname or self._cfg.resolve_user_history_db(user_id)
        self._embedder = embedder
        self._last_search_meta: dict[str, Any] = {}
        self._last_query_vec: list[float] | None = None
        env_att = os.environ.get("EVOLVMEM_HISTORY_ATTACHMENTS_DIR", "").strip()
        raw_att = attachments_dir or (Path(env_att) if env_att else (self._cfg.cas_root / "attachments"))
        self._attachments_dir = Path(raw_att).expanduser()

    def __enter__(self) -> PgHistoryCandidateReader:
        return self

    def __exit__(self, *args: Any) -> None:
        self.close()

    def close(self) -> None:
        return None

    def block_visible(self, block_id: str) -> bool:
        with self._cfg.connect(self._dbname, role_kind="reader") as conn:
            row = conn.execute(
                f"SELECT 1 FROM em_history.blocks b WHERE b.block_id = %s AND {_VISIBLE_BLOCK_SQL} LIMIT 1",
                (block_id,),
            ).fetchone()
            return row is not None

    def resolve_session(self, session_id: str) -> dict[str, Any]:
        sid = str(session_id or "").strip()
        if not sid or len(sid) > 128:
            return {"ok": True, "found": False, "session_id": sid}
        with self._cfg.connect(self._dbname, role_kind="reader") as conn:
            row = conn.execute(
                f"""
                SELECT b.block_id, b.title, b.native_session_id, b.observed_first_at, b.observed_last_at,
                       b.turn_count, b.message_count, b.adapter
                FROM em_history.blocks b
                WHERE {_VISIBLE_BLOCK_SQL}
                  AND (
                    b.native_session_id = %s
                    OR EXISTS (
                      SELECT 1 FROM em_history.sources s
                      WHERE s.block_id = b.block_id
                        AND (s.native_session_id = %s OR s.external_session_id = %s)
                    )
                  )
                ORDER BY b.observed_last_at DESC NULLS LAST, b.block_id DESC
                LIMIT 1
                """,
                (sid, sid, sid),
            ).fetchone()
            if not row:
                return {"ok": True, "found": False, "session_id": sid}
            bid = str(row[0])
            projs = [
                str(r[0])
                for r in conn.execute(
                    "SELECT bp.project FROM em_history.block_projects bp "
                    "WHERE bp.block_id = %s "
                    f"AND NOT EXISTS (SELECT 1 FROM em_history.management_trash tp WHERE tp.kind = 'project' AND {_TRASH_PROJ_SQL} = bp.project) "
                    "AND NOT EXISTS (SELECT 1 FROM em_history.management_trash tpb WHERE tpb.kind = 'project_block' AND tpb.project = bp.project AND tpb.key = bp.block_id) "
                    "ORDER BY bp.project",
                    (bid,),
                ).fetchall()
            ]
            wf_row = conn.execute(
                "SELECT value FROM em_history.candidate_meta WHERE key = %s LIMIT 1",
                ("workspace_projection:v1:folder:" + bid,),
            ).fetchone()
            ws_key = str(wf_row[0] or "") if wf_row else ""
        return {
            "ok": True,
            "found": True,
            "session_id": sid,
            "block": {
                "block_id": bid,
                "title": str(row[1] or bid),
                "native_session_id": str(row[2] or sid),
                "observed_first_at": row[3],
                "observed_last_at": row[4],
                "turn_count": int(row[5] or 0),
                "message_count": int(row[6] or 0),
                "adapter": str(row[7] or ""),
                "project": projs[0] if projs else None,
                "projects": projs,
                "workspace_key": ws_key,
            },
        }

    def visible_block_count(self) -> int:
        with self._cfg.connect(self._dbname, role_kind="reader") as conn:
            row = conn.execute(
                f"SELECT COUNT(*) FROM em_history.blocks b WHERE b.message_count > 0 AND {_VISIBLE_BLOCK_SQL}"
            ).fetchone()
            return int(row[0] or 0) if row else 0

    def projects(self) -> dict[str, Any]:
        with self._cfg.connect(self._dbname, role_kind="reader") as conn:
            rows = conn.execute(
                "SELECT p.project, p.display_name, p.status, p.attachment_count, p.first_at, p.last_at, p.summary "
                "FROM em_history.projects p "
                f"WHERE NOT EXISTS (SELECT 1 FROM em_history.management_trash tp WHERE tp.kind = 'project' AND {_TRASH_PROJ_SQL} = p.project) "
                "ORDER BY p.last_at DESC, p.project"
            ).fetchall()
            vis_rows = conn.execute(
                "SELECT bp.project, COUNT(*), COALESCE(SUM(b.message_count), 0), COALESCE(SUM(b.turn_count), 0) "
                "FROM em_history.block_projects bp JOIN em_history.blocks b ON b.block_id = bp.block_id "
                f"WHERE {_VISIBLE_BLOCK_SQL} "
                "AND NOT EXISTS (SELECT 1 FROM em_history.management_trash tpb WHERE tpb.kind = 'project_block' AND tpb.project = bp.project AND tpb.key = b.block_id) "
                "GROUP BY bp.project"
            ).fetchall()

        vis_by_proj = {str(r[0]): (int(r[1] or 0), int(r[2] or 0), int(r[3] or 0)) for r in vis_rows}
        out = []
        for r in rows:
            proj = str(r[0])
            bcnt, mcnt, tcnt = vis_by_proj.get(proj, (0, 0, 0))
            out.append({
                "project": proj,
                "display_name": r[1] or proj,
                "status": r[2],
                "block_count": bcnt,
                "message_count": mcnt,
                "turn_count": tcnt,
                "attachment_count": int(r[3] or 0),
                "first_at": r[4],
                "last_at": r[5],
                "summary": r[6],
            })
        return {"ok": True, "projects": out}

    def unassigned(self) -> dict[str, Any]:
        with self._cfg.connect(self._dbname, role_kind="reader") as conn:
            rows = conn.execute(
                "SELECT b.block_id, b.title, b.adapter, b.message_count, b.observed_first_at, b.observed_last_at, b.native_session_id "
                "FROM em_history.blocks b WHERE NOT EXISTS ("
                "SELECT 1 FROM em_history.block_projects bp WHERE bp.block_id = b.block_id) "
                f"AND {_VISIBLE_BLOCK_SQL} "
                "ORDER BY b.observed_last_at DESC LIMIT 200"
            ).fetchall()
        blocks = [
            {
                "block_id": r[0], "title": r[1], "adapter": r[2],
                "message_count": int(r[3] or 0), "observed_first_at": r[4], "observed_last_at": r[5],
                "native_session_id": str(r[6] or ""),
            }
            for r in rows
        ]
        return {"ok": True, "blocks": blocks}

    def project_overview(self, project: str) -> dict[str, Any]:
        proj = unquote(project)
        with self._cfg.connect(self._dbname, role_kind="reader") as conn:
            prow = conn.execute(
                "SELECT p.project, p.display_name, p.status, p.summary, p.first_at, p.last_at "
                "FROM em_history.projects p WHERE p.project = %s "
                f"AND NOT EXISTS (SELECT 1 FROM em_history.management_trash tp WHERE tp.kind = 'project' AND {_TRASH_PROJ_SQL} = p.project)",
                (proj,),
            ).fetchone()
            if not prow:
                return {"ok": False, "error": "project_not_found"}
            brows = conn.execute(
                "SELECT b.block_id, b.title, b.adapter, b.message_count, b.turn_count, b.observed_first_at, b.observed_last_at, b.native_session_id "
                "FROM em_history.blocks b JOIN em_history.block_projects bp ON bp.block_id = b.block_id "
                "WHERE bp.project = %s "
                f"AND {_VISIBLE_BLOCK_SQL} "
                "AND NOT EXISTS (SELECT 1 FROM em_history.management_trash tpb WHERE tpb.kind = 'project_block' AND tpb.project = bp.project AND tpb.key = b.block_id) "
                "ORDER BY b.observed_last_at DESC LIMIT 500",
                (proj,),
            ).fetchall()
        return {
            "ok": True,
            "project": prow[0],
            "display_name": prow[1] or prow[0],
            "status": prow[2],
            "summary": prow[3],
            "first_at": prow[4],
            "last_at": prow[5],
            "blocks": [
                {
                    "block_id": r[0], "title": r[1], "adapter": r[2],
                    "message_count": int(r[3] or 0), "turn_count": int(r[4] or 0),
                    "observed_first_at": r[5], "observed_last_at": r[6],
                    "native_session_id": str(r[7] or ""),
                }
                for r in brows
            ],
        }

    def block_page(self, block_id: str) -> dict[str, Any]:
        bid = unquote(block_id)
        if not self.block_visible(bid):
            return {"ok": False, "error": "block_not_found"}
        with self._cfg.connect(self._dbname, role_kind="reader") as conn:
            row = conn.execute(
                "SELECT block_id, adapter, kind, title, message_count, turn_count, "
                "observed_first_at, observed_last_at, projects "
                "FROM em_history.blocks WHERE block_id = %s",
                (bid,),
            ).fetchone()
            if not row:
                return {"ok": False, "error": "block_not_found"}
            total_messages = int(
                conn.execute("SELECT COUNT(*) FROM em_history.messages WHERE block_id = %s", (bid,)).fetchone()[0] or 0
            )
            msgs = conn.execute(
                "SELECT ordinal, role, content, recorded_at, attachments "
                "FROM em_history.messages WHERE block_id = %s ORDER BY ordinal LIMIT 200",
                (bid,),
            ).fetchall()
        return {
            "ok": True,
            "block": {
                "block_id": row[0], "adapter": row[1], "kind": row[2], "title": row[3],
                "message_count": int(row[4] or 0), "turn_count": int(row[5] or 0),
                "observed_first_at": row[6], "observed_last_at": row[7],
                "projects": json.loads(row[8] or "[]"),
            },
            "total_messages": total_messages,
            "has_more": total_messages > len(msgs),
            "messages": [
                {
                    "ordinal": m[0], "role": m[1], "content": m[2],
                    "recorded_at": m[3], "attachments": json.loads(m[4] or "[]"),
                }
                for m in msgs
            ],
        }

    def block_turn_page(self, block_id: str, *, offset: int = 0, limit: int = 50,
                        tail: bool = False, expected_revision: str | None = None) -> dict[str, Any]:
        bid = unquote(block_id)
        size, start = min(200, max(1, int(limit))), max(0, int(offset))
        # Visibility, count, version and rows must describe the same snapshot.
        with self._cfg.connect(self._dbname, role_kind="reader") as conn:
            conn.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY")
            meta = conn.execute(
                f"SELECT b.block_sha256, b.source_archive_ids, b.native_session_id, "
                "(SELECT count(*) FROM em_history.messages m WHERE m.block_id=b.block_id) "
                f"FROM em_history.blocks b WHERE b.block_id=%s AND {_VISIBLE_BLOCK_SQL}", (bid,),
            ).fetchone()
            if not meta:
                return {"ok": False, "error": "block_not_found"}
            revision, archives, native_sid, total = meta
            if expected_revision is not None and expected_revision != (revision or ""):
                return {"ok": False, "error": "history_revision_changed"}
            if tail:
                start = max(0, total - size)
            msgs = conn.execute(
                "SELECT ordinal, role, content, recorded_at, attachments, archive_id "
                "FROM em_history.messages WHERE block_id=%s ORDER BY ordinal LIMIT %s OFFSET %s",
                (bid, size, start),
            ).fetchall()
            src_rows = conn.execute(
                "SELECT native_session_id, external_session_id FROM em_history.sources WHERE block_id=%s",
                (bid,),
            ).fetchall()
        sids: list[str] = []
        for raw_sid in (native_sid, *(col for sr in src_rows for col in sr)):
            val = str(raw_sid or "").strip()
            if val and val not in sids:
                sids.append(val)
        end = start + len(msgs)
        return {
            "ok": True, "block_id": bid, "indexed_revision": revision or "",
            "indexed_archive_ids": json.loads(archives or "[]"), "total_messages": total,
            "native_session_id": str(native_sid or ""), "session_ids": sids,
            "offset": start, "next_offset": end, "next_cursor": end if end < total else None,
            "previous_offset": max(0, start - size) if start else None, "has_more": end < total,
            "messages": [
                {"ordinal": m[0], "role": m[1], "content": m[2], "recorded_at": m[3],
                 "attachments": json.loads(m[4] or "[]"), "archive_id": m[5]}
                for m in msgs
            ],
        }

    def _resolve_attachment_file(self, raw_path: str | None) -> Path | None:
        if not raw_path:
            return None
        p = Path(raw_path)
        if ".." in p.parts:
            return None
        try:
            if p.is_absolute():
                cand = p.resolve()
                return cand if cand.is_file() and ".secrets" not in cand.parts else None
            root = self._attachments_dir.resolve()
            cand = (root / p).resolve()
            return cand if cand.is_relative_to(root) and cand.is_file() else None
        except OSError:
            return None

    def attachment(self, sha256: str) -> dict[str, Any] | None:
        if not isinstance(sha256, str) or not (16 <= len(sha256) <= 128) or not all(c in "0123456789abcdef" for c in sha256):
            return None
        with self._cfg.connect(self._dbname, role_kind="reader") as conn:
            row = conn.execute(
                "SELECT sha256, mime_type, bytes, path, format_ok, width, height FROM em_history.attachments WHERE sha256 = %s",
                (sha256,),
            ).fetchone()
            if not row:
                return None
            msg_rows = conn.execute(
                "SELECT m.block_id, m.attachments, (" + _VISIBLE_BLOCK_SQL + ") AS vis "
                "FROM em_history.messages m JOIN em_history.blocks b ON b.block_id = m.block_id "
                "WHERE m.attachments LIKE %s ESCAPE '\\'",
                ("%" + _escape_like(sha256) + "%",),
            ).fetchall()
        matching = []
        for mr in msg_rows:
            try:
                parsed = json.loads(mr[1] or "[]")
            except (TypeError, ValueError):
                parsed = []
            if isinstance(parsed, list) and any(
                (a == sha256 or (isinstance(a, dict) and a.get("sha256") == sha256))
                for a in parsed
            ):
                matching.append(mr)
        if not any(bool(mr[2]) for mr in matching):
            return None
        resolved = self._resolve_attachment_file(row[3])
        if resolved is None:
            return None
        digest = hashlib.sha256()
        size = 0
        with resolved.open("rb") as stream:
            for chunk in iter(lambda: stream.read(1 << 20), b""):
                digest.update(chunk)
                size += len(chunk)
        if digest.hexdigest() != row[0] or (row[2] and size != int(row[2])):
            raise ValueError("attachment_conflict")
        mime = row[1] or (mimetypes.guess_type(str(resolved))[0] or "application/octet-stream")
        return {"sha256": row[0], "mime_type": mime, "bytes": size, "path": str(resolved)}

    def coverage_report(self, report_key: str) -> dict[str, Any]:
        with self._cfg.connect(self._dbname, role_kind="reader") as conn:
            row = conn.execute(
                "SELECT payload FROM em_history.coverage_reports WHERE report_key = %s",
                (report_key,),
            ).fetchone()
        if not row:
            return {"ok": False, "error": "coverage_report_not_found"}
        payload = row[0] if isinstance(row[0], dict) else json.loads(str(row[0]))
        return {"ok": True, **payload} if "ok" not in payload else payload

    @property
    def last_search_meta(self) -> dict[str, Any]:
        return dict(self._last_search_meta)

    def hybrid_search(
        self,
        query: str,
        *,
        query_vec: list[float] | None = None,
        project: str | None = None,
        limit: int = 20,
        block_ids: list[str] | None = None,
        order: str = "relevance", since: datetime | None = None, until: datetime | None = None,
    ) -> list[dict[str, Any]]:
        """Hybrid search fusing fast indexed lexical + PG HNSW pgvector cosine via RRF."""
        t0 = time.perf_counter()
        q = (query or "").strip()
        if block_ids is not None and not block_ids:
            self._last_search_meta = {"mode": "empty", "vector_used": False, "elapsed_ms": 0.0}
            return []
        embed_ms = 0.0
        if query_vec is None and q and self._embedder is not None and order != "latest":
            t_emb = time.perf_counter()
            try:
                query_vec = self._embedder.encode_query(q)
            except Exception:
                query_vec = None
            embed_ms = round((time.perf_counter() - t_emb) * 1000.0, 1)
        if not q and not query_vec and order != "latest":
            self._last_query_vec = None
            self._last_search_meta = {"mode": "empty", "vector_used": False, "elapsed_ms": 0.0}
            return []
        self._last_query_vec = list(query_vec) if query_vec else None
        top_n = max(1, min(100, int(limit)))
        scores: dict[str, dict[str, Any]] = {}
        terms = [t for t in q.split() if t][:4] if q else []
        allowed_ids = set(block_ids) if block_ids is not None else None
        use_sql_block_filter = block_ids is not None and len(block_ids) <= _SMALL_BLOCK_FILTER_LIMIT
        lex_hit_count = 0
        vec_hit_count = 0

        def _acc(
            bid: str,
            title: str,
            snippet: str,
            projects_json: str,
            rank_idx: int,
            *,
            weight: float = 1.0,
            mode: str = "lexical",
            vsim: float | None = None,
        ) -> None:
            entry = scores.setdefault(bid, {
                "block_id": bid, "title": title, "snippet": snippet,
                "projects": json.loads(projects_json or "[]"), "score": 0.0,
                "_modes": set(), "vector_score": None,
            })
            entry["score"] += weight / (60.0 + rank_idx)
            entry["_modes"].add(mode)
            if vsim is not None:
                prev = entry["vector_score"]
                if prev is None or vsim > prev:
                    entry["vector_score"] = round(float(vsim), 3)
            if snippet and not entry["snippet"]:
                entry["snippet"] = snippet

        with self._cfg.connect(self._dbname, role_kind="reader") as conn:
            full_block_sql = "AND b.block_id = ANY(%s) " if block_ids is not None else ""
            full_block_params: tuple[Any, ...] = (block_ids,) if block_ids is not None else ()
            scoped_block_sql = "AND b.block_id = ANY(%s) " if use_sql_block_filter else ""
            scoped_block_params: tuple[Any, ...] = (block_ids,) if use_sql_block_filter else ()
            proj_sql = (
                "AND EXISTS (SELECT 1 FROM em_history.block_projects bp WHERE bp.block_id = b.block_id AND bp.project = %s "
                f"AND NOT EXISTS (SELECT 1 FROM em_history.management_trash tp WHERE tp.kind = 'project' AND {_TRASH_PROJ_SQL} = bp.project) "
                "AND NOT EXISTS (SELECT 1 FROM em_history.management_trash tpb WHERE tpb.kind = 'project_block' AND tpb.project = bp.project AND tpb.key = b.block_id)) "
                if project else ""
            )
            proj_params: tuple[Any, ...] = (project,) if project else ()
            # Legacy imports may have unknown or invalid timestamps. They sort last
            # and cannot qualify for a bounded interval. PostgreSQL 17 validates the cast.
            activity = ("CASE WHEN pg_input_is_valid(b.observed_last_at, 'timestamptz') "
                        "THEN b.observed_last_at::timestamptz END")
            date_sql = ""
            date_params: tuple[Any, ...] = ()
            for operator, bound in ((">=", since), ("<", until)):
                if bound is not None:
                    date_sql += f"AND ({activity}) {operator} %s "
                    date_params += (bound,)
            if order == "latest":
                # Pick the most recent matching message for the excerpt; rank all
                # qualifying blocks by activity before applying the result limit.
                rows = conn.execute(
                    "SELECT b.block_id, b.title, b.projects, b.observed_last_at, sample.content "
                    "FROM em_history.blocks b LEFT JOIN LATERAL ("
                    "SELECT m.content FROM em_history.messages m WHERE m.block_id=b.block_id "
                    "AND (%s='' OR m.content ILIKE %s OR m.search_tsv @@ plainto_tsquery('simple',%s)) "
                    "ORDER BY m.ordinal DESC LIMIT 1) sample ON true "
                    f"WHERE {_VISIBLE_BLOCK_SQL} AND (%s='' OR sample.content IS NOT NULL OR "
                    "b.title ILIKE %s OR b.search_tsv @@ plainto_tsquery('simple',%s)) "
                    + proj_sql + full_block_sql + date_sql + f"ORDER BY ({activity}) DESC NULLS LAST, b.block_id LIMIT %s",
                    (q, f"%{_escape_like(q)}%", q) * 2 + proj_params + full_block_params + date_params + (top_n,),
                ).fetchall()
                self._last_search_meta = {
                    "mode": "latest", "vector_used": False,
                    "elapsed_ms": round((time.perf_counter() - t0) * 1000.0, 1),
                }
                return [{"block_id": bid, "title": title, "projects": json.loads(projects or "[]"),
                         "last_at": stamp, "snippet": (snippet or title or "")[:200]}
                        for bid, title, projects, stamp, snippet in rows]

            if q:
                like_pat = f"%{_escape_like(q)}%"
                # 1. Fast block-title lexical search (~2ms on em_history.blocks)
                if len(terms) > 1:
                    title_and = " AND ".join("b.title ILIKE %s ESCAPE '\\'" for _ in terms)
                    title_cond = f"({title_and} OR b.search_tsv @@ plainto_tsquery('simple', %s))"
                    title_cond_params: tuple[Any, ...] = tuple(f"%{_escape_like(t)}%" for t in terms) + (q,)
                else:
                    title_cond = "(b.title ILIKE %s ESCAPE '\\' OR b.title %% %s OR b.search_tsv @@ plainto_tsquery('simple', %s))"
                    title_cond_params = (like_pat, q, q)
                title_limit = max(top_n * 3, 60)
                title_rows = conn.execute(
                    "SELECT b.block_id, b.title, b.projects, "
                    "CASE WHEN b.title ILIKE %s ESCAPE '\\' THEN 2.0 ELSE 0.0 END "
                    "+ similarity(b.title, %s) + ts_rank(b.search_tsv, plainto_tsquery('simple', %s)) AS tscore "
                    "FROM em_history.blocks b "
                    f"WHERE {_VISIBLE_BLOCK_SQL} AND {title_cond} "
                    + proj_sql + scoped_block_sql + date_sql
                    + "ORDER BY tscore DESC, b.observed_last_at DESC NULLS LAST LIMIT %s",
                    (like_pat, q, q) + title_cond_params + proj_params + scoped_block_params + date_params + (title_limit,),
                ).fetchall()
                r_idx = 0
                for bid, title, pjson, _ in title_rows:
                    bid_s = str(bid)
                    if allowed_ids is not None and bid_s not in allowed_ids:
                        continue
                    r_idx += 1
                    lex_hit_count += 1
                    _acc(bid_s, str(title or ""), str(title or "")[:200], str(pjson or "[]"), r_idx, weight=1.35, mode="lexical")

                # 2. Fast GIN-indexed message content lexical search (no full-table similarity() scan!)
                if len(terms) > 1:
                    msg_cond = " AND ".join("m.content ILIKE %s ESCAPE '\\'" for _ in terms)
                    msg_cond_params: tuple[Any, ...] = tuple(f"%{_escape_like(t)}%" for t in terms)
                else:
                    msg_cond = "m.content ILIKE %s ESCAPE '\\'"
                    msg_cond_params = (like_pat,)
                msg_block_sql = "AND m.block_id = ANY(%s) " if use_sql_block_filter else ""
                msg_limit = max(top_n * 3, 60)
                msg_rows = conn.execute(
                    "WITH hit_blocks AS ("
                    "  SELECT DISTINCT ON (m.block_id) m.block_id, m.content "
                    "  FROM em_history.messages m "
                    f"  WHERE {msg_cond} {msg_block_sql}"
                    "  ORDER BY m.block_id, m.ordinal DESC"
                    ") "
                    "SELECT b.block_id, b.title, h.content, b.projects "
                    "FROM hit_blocks h JOIN em_history.blocks b ON b.block_id = h.block_id "
                    f"WHERE {_VISIBLE_BLOCK_SQL} "
                    + proj_sql + date_sql
                    + f"ORDER BY ({activity}) DESC NULLS LAST, b.block_id LIMIT %s",
                    msg_cond_params + scoped_block_params + proj_params + date_params + (msg_limit,),
                ).fetchall()
                r_idx = 0
                for bid, title, content, pjson in msg_rows:
                    bid_s = str(bid)
                    if allowed_ids is not None and bid_s not in allowed_ids:
                        continue
                    r_idx += 1
                    lex_hit_count += 1
                    snip = _extract_snippet(str(content or ""), terms or [q], max_len=200)
                    _acc(bid_s, str(title or ""), snip, str(pjson or "[]"), r_idx, weight=1.15, mode="lexical")

            if query_vec:
                vlit = _vec_literal(query_vec)
                has_filters = bool(project or use_sql_block_filter or date_sql)
                # 3. Block-level HNSW vector search (~3-5ms via idx_em_hist_blocks_hnsw)
                bvec_limit = max(top_n * 4, 80) if (allowed_ids is not None and not use_sql_block_filter) else max(top_n * 3, 60)
                vec_params: tuple[Any, ...] = (vlit,) + proj_params + scoped_block_params + date_params + (vlit, bvec_limit)
                vec_rows = conn.execute(
                    "SELECT b.block_id, b.title, b.projects, 1.0 - (b.embedding <=> %s::vector) AS vsim "
                    "FROM em_history.blocks b "
                    f"WHERE b.embedding IS NOT NULL AND {_VISIBLE_BLOCK_SQL} "
                    + proj_sql + scoped_block_sql + date_sql
                    + "ORDER BY b.embedding <=> %s::vector LIMIT %s",
                    vec_params,
                ).fetchall()
                filtered_bvec: list[tuple[str, str, str, float]] = []
                for bid, title, pjson, vsim in vec_rows:
                    bid_s = str(bid)
                    if allowed_ids is not None and bid_s not in allowed_ids:
                        continue
                    filtered_bvec.append((bid_s, str(title or ""), str(pjson or "[]"), float(vsim or 0.0)))
                top_bsim = filtered_bvec[0][3] if filtered_bvec else 0.0
                b_floor = max(_BLOCK_VEC_MIN_SIM, top_bsim - _VEC_RELATIVE_MARGIN) if q else 0.0
                r_idx = 0
                for bid_s, title, pjson, sim in filtered_bvec:
                    if sim < b_floor and bid_s not in scores:
                        continue
                    if sim <= 0.0 and not q:
                        continue
                    r_idx += 1
                    vec_hit_count += 1
                    w = 1.45 if sim >= 0.45 else 1.2
                    _acc(bid_s, title, "", pjson, r_idx, weight=w, mode="vector", vsim=sim)

                # 4. Message-level HNSW vector search (~4ms via inner ORDER BY HNSW CTE!)
                if not has_filters:
                    mvec_inner_limit = max(top_n * 8, 160)
                    mvec_rows = conn.execute(
                        "WITH top_m AS ("
                        "  SELECT m.block_id, m.content, 1.0 - (m.embedding <=> %s::vector) AS vsim "
                        "  FROM em_history.messages m "
                        "  WHERE m.embedding IS NOT NULL "
                        "  ORDER BY m.embedding <=> %s::vector "
                        "  LIMIT %s"
                        ") "
                        "SELECT t.block_id, b.title, t.content, b.projects, t.vsim "
                        "FROM top_m t JOIN em_history.blocks b ON b.block_id = t.block_id "
                        f"WHERE {_VISIBLE_BLOCK_SQL} "
                        "ORDER BY t.vsim DESC",
                        (vlit, vlit, mvec_inner_limit),
                    ).fetchall()
                else:
                    mvec_limit = max(top_n * 3, 60)
                    mvec_params: tuple[Any, ...] = (vlit,) + proj_params + scoped_block_params + date_params + (vlit, mvec_limit)
                    mvec_rows = conn.execute(
                        "SELECT sub.block_id, sub.title, sub.content, sub.projects, sub.vsim FROM ("
                        "SELECT DISTINCT ON (b.block_id) b.block_id, b.title, m.content, b.projects, 1.0 - (m.embedding <=> %s::vector) AS vsim "
                        "FROM em_history.messages m JOIN em_history.blocks b ON b.block_id = m.block_id "
                        f"WHERE m.embedding IS NOT NULL AND {_VISIBLE_BLOCK_SQL} "
                        + proj_sql + scoped_block_sql + date_sql
                        + "ORDER BY b.block_id, m.embedding <=> %s::vector"
                        ") sub ORDER BY sub.vsim DESC LIMIT %s",
                        mvec_params,
                    ).fetchall()
                seen_mvec_blocks: set[str] = set()
                filtered_mvec: list[tuple[str, str, str, str, float]] = []
                for bid, title, content, pjson, vsim in mvec_rows:
                    bid_s = str(bid)
                    if bid_s in seen_mvec_blocks:
                        continue
                    if allowed_ids is not None and bid_s not in allowed_ids:
                        continue
                    seen_mvec_blocks.add(bid_s)
                    filtered_mvec.append((bid_s, str(title or ""), str(content or ""), str(pjson or "[]"), float(vsim or 0.0)))
                top_msim = filtered_mvec[0][4] if filtered_mvec else 0.0
                m_floor = max(_MSG_VEC_MIN_SIM, top_msim - _VEC_RELATIVE_MARGIN) if q else 0.0
                r_idx = 0
                for bid_s, title, content, pjson, sim in filtered_mvec:
                    if sim < m_floor and bid_s not in scores:
                        continue
                    if sim <= 0.0 and not q:
                        continue
                    r_idx += 1
                    vec_hit_count += 1
                    snip = _extract_snippet(content, terms or [q], max_len=200)
                    _acc(bid_s, title, snip, pjson, r_idx, weight=1.1, mode="vector", vsim=sim)

        ranked = sorted(scores.values(), key=lambda x: (-x["score"], x["block_id"]))[:top_n]
        for entry in ranked:
            modes = sorted(entry.pop("_modes", set()))
            entry["match_modes"] = modes
            if entry.get("vector_score") is None:
                entry.pop("vector_score", None)
        elapsed_ms = round((time.perf_counter() - t0) * 1000.0, 1)
        self._last_search_meta = {
            "mode": "hybrid" if (q and query_vec) else ("vector" if query_vec else "lexical_only"),
            "vector_used": bool(query_vec),
            "embed_ms": embed_ms,
            "elapsed_ms": elapsed_ms,
            "lexical_hits": lex_hit_count,
            "vector_hits": vec_hit_count,
        }
        return ranked

    def manage(
        self,
        action: str,
        *,
        kind: str = "block",
        project: str = "",
        key: str = "",
        title: str = "",
        request_id: str = "",
    ) -> dict[str, Any]:
        act = action.strip().lower()
        if act == "trash":
            with self._cfg.connect(self._dbname, role_kind="reader") as conn:
                rows = conn.execute(
                    "SELECT kind, project, key, title, deleted_at FROM em_history.management_trash ORDER BY deleted_at DESC"
                ).fetchall()
            return {
                "ok": True,
                "enabled": True,
                "items": [{"kind": r[0], "project": r[1], "key": r[2], "title": r[3], "deleted_at": r[4]} for r in rows],
            }
        if act not in ("delete", "restore"):
            raise ValueError(f"unsupported_manage_action:{action!r}")

        req_id = request_id.strip() if request_id and request_id.strip() else f"mgmt-{uuid.uuid4().hex}"
        fp = hashlib.sha256(json.dumps({"action": act, "kind": kind, "project": project, "key": key}, sort_keys=True).encode()).hexdigest()
        now_iso = datetime.now(timezone.utc).isoformat()
        with self._cfg.connect(self._dbname, role_kind="writer") as conn:
            prev = conn.execute(
                "SELECT fingerprint, result FROM em_history.management_operations WHERE request_id = %s",
                (req_id,),
            ).fetchone()
            if prev:
                if prev[0] != fp:
                    raise ValueError("management_request_id_conflict")
                return json.loads(prev[1])

            if act == "delete":
                conn.execute(
                    "INSERT INTO em_history.management_trash(kind, project, key, title, deleted_at) "
                    "VALUES (%s, %s, %s, %s, %s) ON CONFLICT (kind, project, key) DO NOTHING",
                    (kind, project, key, title, now_iso),
                )
            else:
                conn.execute(
                    "DELETE FROM em_history.management_trash WHERE kind = %s AND project = %s AND key = %s",
                    (kind, project, key),
                )
            res = {"ok": True, "action": act, "kind": kind, "project": project, "key": key, "request_id": req_id}
            res_json = json.dumps(res, ensure_ascii=False)
            conn.execute(
                "INSERT INTO em_history.management_operations(request_id, fingerprint, result, created_at) "
                "VALUES (%s, %s, %s, %s)",
                (req_id, fp, res_json, now_iso),
            )
            conn.execute(
                "INSERT INTO em_runtime.cutover_write_journal(library_key, request_id, actor_id, op_type, target_table, target_key, payload) "
                "VALUES (%s, %s, 'console', %s, 'management_trash', %s, %s::jsonb) ON CONFLICT DO NOTHING",
                (
                    self._dbname, req_id, f"history_manage_{act}",
                    f"{kind}:{project}:{key}",
                    json.dumps({"kind": kind, "project": project, "key": key, "title": title, "deleted_at": now_iso}),
                ),
            )
            conn.commit()
        return res
