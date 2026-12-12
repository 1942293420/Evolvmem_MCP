"""PostgreSQL-backed HistoryReader and EvidenceVerifier (zero sqlite3 imports)."""
from __future__ import annotations

from dataclasses import replace
from datetime import datetime, timezone
from contextlib import contextmanager
import io
import json
import os
from pathlib import Path
import re
from typing import Any

from evolvmem.experience_v2.pipeline.habit_scope import verified_projects
from evolvmem.experience_v2.pipeline.history_reader import (
    HistoryRawRecord,
    HistorySession,
    HistorySessionSummary,
)
from evolvmem.history_pg.archive_native import ArchiveReadError, ArchiveSource, archive_path, data_directory, open_native_archive
from evolvmem.experience_v2.pipeline.live_sources import MAX_SOURCE_BYTES
from evolvmem.history_pg.config import PgHistoryConfig, load_pg_history_config

_PTR_SRC_RE = re.compile(r"^(archive|session_archive|block):([^\s#]+)(?:#(?:msg|L)=?(\d+))?$")
_HEX64_RE = re.compile(r"^[0-9a-f]{64}$")
_TRASH_PROJ_SQL = "COALESCE(NULLIF(tp.project, ''), tp.key)"
_VISIBLE_BLOCK_SQL = (
    "NOT EXISTS (SELECT 1 FROM em_history.management_trash t WHERE t.kind = 'block' AND t.key = b.block_id) "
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


def _parse_iso(ts: Any) -> datetime | None:
    if not ts:
        return None
    s = str(ts).strip()
    if s.endswith("Z"):
        s = s[:-1] + "+00:00"
    try:
        dt = datetime.fromisoformat(s)
        return dt if dt.tzinfo is not None else dt.replace(tzinfo=timezone.utc)
    except ValueError:
        return None


def _flatten_content(val: Any) -> str:
    if isinstance(val, str):
        return val
    if isinstance(val, list):
        parts: list[str] = []
        for item in val:
            if isinstance(item, dict):
                txt = item.get("text") or item.get("content") or item.get("input_text") or ""
                if txt:
                    parts.append(str(txt))
            elif isinstance(item, str):
                parts.append(item)
        return "\n".join(parts)
    if isinstance(val, dict):
        return str(val.get("text") or val.get("content") or "")
    return "" if val is None else str(val)


def _extract_role_and_text(ev: dict[str, Any]) -> tuple[str, str]:
    role = str(ev.get("role") or "")
    text = _flatten_content(ev.get("content") if ev.get("content") is not None else ev.get("text"))
    payload = ev.get("payload")
    if isinstance(payload, dict):
        msg = payload.get("message") if isinstance(payload.get("message"), dict) else None
        if not role:
            role = str((msg or {}).get("role") or payload.get("role") or payload.get("type") or "")
        if not text:
            src = (msg or {}).get("content") if msg is not None else (
                payload.get("content") if payload.get("content") is not None else (payload.get("text") or payload.get("summary"))
            )
            text = _flatten_content(src)
    for container_key in ("data", "item", "message"):
        sub = ev.get(container_key)
        if isinstance(sub, dict):
            if not role:
                role = str(sub.get("role") or sub.get("type") or "")
            if not text:
                text = _flatten_content(sub.get("content") if sub.get("content") is not None else sub.get("text"))
    if not role:
        role = str(ev.get("type") or "unknown")
    return role, text


def _parse_lines_to_records(stream) -> list[HistoryRawRecord]:
    if isinstance(stream, str):
        stream = stream.encode('utf-8')
    if isinstance(stream, bytes):
        stream = io.BytesIO(stream)
    records: list[HistoryRawRecord] = []
    idx = 0
    for line in stream:
        raw = line.decode('utf-8-sig' if idx == 0 else 'utf-8', errors='replace').strip()
        if not raw:
            continue
        idx += 1
        try:
            ev = json.loads(raw)
        except ValueError:
            ev = {"text": raw}
        if not isinstance(ev, dict):
            ev = {"value": ev}
        role, msg_text = _extract_role_and_text(ev)
        records.append(HistoryRawRecord(event_index=idx, role=role, content=msg_text, raw_event=ev))
    return records


def _load_jsonl_records(source, *, data_dir, cas_root, namespace, session_id='', expected_native_sha=''):
    # The extractor protocol requests both exact native bytes and their decoded
    # events. Its established size limit also applies to direct get_session calls.
    with open_native_archive(source, namespace=namespace, cas_root=cas_root, data_dir=data_dir,
                             session_id=session_id, expected_native_sha=expected_native_sha) as stream:
        size = stream.seek(0, 2)
        if size > MAX_SOURCE_BYTES:
            raise ArchiveReadError('history_analysis_source_too_large')
        stream.seek(0)
        raw = stream.read(size)
        if len(raw) != size:
            raise ArchiveReadError('archive_size_mismatch')
        return _parse_lines_to_records(io.BytesIO(raw)), raw


class PgHistoryReader:
    """HistoryReader Protocol implementation over PG em_runtime + em_history + CAS blobs."""

    requires_known_archive_size = True

    @contextmanager
    def use_loaded_session(self, session):
        previous = getattr(self, '_live_session', None)
        self._live_session = session
        try:
            yield
        finally:
            self._live_session = previous

    def __init__(
        self,
        pg_config: PgHistoryConfig | None = None,
        *,
        dbname: str | None = None,
        user_id: str = "",
        library: str = "personal",
        data_dir: Path | str | None = None,
    ) -> None:
        self._cfg = pg_config if pg_config is not None else load_pg_history_config()
        self._dbname = dbname or self._cfg.resolve_user_history_db(user_id)
        self._library = library
        owners = [uid for uid, db in self._cfg.user_history_dbs.items() if db == self._dbname and uid != "public"]
        if owners:
            self._history_owner = owners[0] if len(owners) == 1 and (not user_id or user_id == owners[0]) else ""
        elif user_id and user_id != "public":
            self._history_owner = user_id
        else:
            self._history_owner = ""
        self._data_dir = data_directory(data_dir)

    def _resolve_blob_path(self, cas_sha, payload_path, source_sha=''):
        # A recorded new-version locator wins over leftover legacy CAS copies.
        if payload_path:
            try:
                probe = ArchiveSource(0, payload_path, source_sha or cas_sha, content_sha256=(
                    Path(payload_path).stem if Path(payload_path).suffix == '.evm3' else ''))
                return archive_path(probe, cas_root=self._cfg.cas_root, data_dir=self._data_dir, namespace=self._dbname)
            except ArchiveReadError as exc:
                if exc.reason != 'missing_cas_payload' or Path(payload_path).suffix == '.evm3':
                    return None
        sha = (cas_sha or '').lower()
        if _HEX64_RE.fullmatch(sha):
            for parent in (Path(sha[:2]) / sha[2:4], Path(sha[:2])):
                for suffix in ('.jsonl', '.jsonl.gz', '', '.gz'):
                    try:
                        candidate = ArchiveSource(0, str(parent / (sha + suffix)), sha)
                        return archive_path(candidate, cas_root=self._cfg.cas_root, data_dir=self._data_dir, namespace=self._dbname)
                    except ArchiveReadError:
                        continue
        return None

    def list_sessions(
        self,
        *,
        project: str | None = None,
        adapter: str | None = None,
        since: str | None = None,
        limit: int = 100,
        offset: int = 0,
        dedupe_logical_sessions: bool = True,
        dedupe_upload_versions: bool = False,
    ) -> list[HistorySessionSummary]:
        clauses = [
            "a.state = 'available'",
            "NOT EXISTS (SELECT 1 FROM em_runtime.archive_source_exclusions x WHERE x.archive_id=a.id)",
            f"NOT EXISTS (SELECT 1 FROM em_history.management_trash tp WHERE tp.kind = 'project' AND {_TRASH_PROJ_SQL} = a.project)",
            "NOT EXISTS (SELECT 1 FROM em_history.management_trash tb WHERE tb.kind = 'block' AND tb.key = ('archive:' || a.id::text))",
        ]
        params: list[Any] = []
        if project:
            clauses.append("a.project = %s")
            params.append(project)
        if adapter:
            clauses.append("a.adapter = %s")
            params.append(adapter)
        since_dt = _parse_iso(since)
        if since_dt is not None:
            clauses.append("(a.created_at <> '' AND a.created_at::timestamptz >= %s)")
            params.append(since_dt)
        where_sql = " AND ".join(clauses)
        base_select = (
            "SELECT a.id, a.project, a.adapter, a.external_session_id, a.created_at, a.payload_path, a.cas_blob_sha256, "
            "COALESCE(u.source_format, CASE WHEN a.adapter='dsh' THEN 'dsh-jsonl' WHEN a.adapter='antigravity' THEN 'antigravity-session-jsonl-v1' ELSE a.adapter || '-jsonl' END) AS src_fmt, u.session_id AS logical_id, a.payload_sha256, COALESCE(u.total_bytes, st.logical_bytes), u.source_order "
            "FROM em_runtime.session_archives a "
            "LEFT JOIN em_runtime.session_archive_storage st ON st.archive_id=a.id "
            "LEFT JOIN LATERAL ("
            "  SELECT lu.source_format, lu.session_id, lu.total_bytes, lu.source_order FROM em_runtime.lan_session_uploads lu "
            "  WHERE lu.archive_id = a.id ORDER BY lu.received_at DESC LIMIT 1"
            ") u ON true "
            f"WHERE {where_sql}"
        )
        if dedupe_logical_sessions:
            conversation_key = (
                "COALESCE(NULLIF(sub.logical_id,''), "
                "CASE WHEN sub.external_session_id ~ '^[0-9a-f]{32,64}:' "
                "THEN split_part(sub.external_session_id, ':', 1) ELSE sub.external_session_id END)"
                if dedupe_upload_versions else "sub.external_session_id"
            )
            dedup_inner = (
                f"SELECT DISTINCT ON (sub.adapter, {conversation_key}) * FROM ("
                + base_select +
                f") sub ORDER BY sub.adapter, {conversation_key}, sub.created_at DESC, sub.id DESC"
            )
            sql_txt = (
                "SELECT * FROM (" + dedup_inner + ") d "
                "ORDER BY d.created_at DESC, d.id DESC LIMIT %s OFFSET %s"
            )
        else:
            sql_txt = base_select + " ORDER BY a.created_at DESC, a.id DESC LIMIT %s OFFSET %s"
        params.extend([max(1, int(limit)), max(0, int(offset))])

        out: list[HistorySessionSummary] = []
        with self._cfg.connect(self._dbname, role_kind="reader") as conn:
            for row in conn.execute(sql_txt, params).fetchall():
                aid, proj, adp, ext_id, created_at, pay_path, cas_sha, src_fmt, logical_id, digest, size, order = row
                has_blob = self._resolve_blob_path(str(cas_sha or ""), str(pay_path or ""), str(digest or "")) is not None
                out.append(HistorySessionSummary(
                    session_id=str(ext_id),
                    adapter=str(adp),
                    source_format=str(src_fmt or "codex-jsonl"),
                    project=str(proj),
                    source_ref=f"archive:{aid}",
                    library=self._library,
                    external_session_id=str(ext_id),
                    created_at=str(created_at),
                    has_raw_bytes=has_blob,
                    logical_session_id=str(logical_id or ""),
                    history_owner_id=self._history_owner,
                    source_digest=str(digest or ''), source_bytes=size, source_order=order,
                ))
        return out

    def list_habit_sessions(self, *, since: str, limit: int, offset: int):
        sessions = self.list_sessions(since=since, limit=limit, offset=offset, dedupe_upload_versions=True)
        if self._library != "personal" or not self._history_owner:
            return sessions
        missing = [int(s.source_ref.split(":")[1]) for s in sessions
                   if not s.project and s.logical_session_id and s.has_raw_bytes]
        if not missing:
            return sessions
        with self._cfg.connect(self._dbname, role_kind="reader") as conn:
            recovered = {f"archive:{aid}": name for aid, name in verified_projects(conn, missing).items()}
        return [replace(s, project=recovered[s.source_ref], habit_scope_recovered=True)
                if not s.project and s.source_ref in recovered else s for s in sessions]

    def get_habit_session(self, summary: HistorySessionSummary) -> HistorySession | None:
        if not summary.habit_scope_recovered:
            return self.get_session(summary.source_ref)
        if (not self._history_owner or self._library != "personal"
                or summary.history_owner_id != self._history_owner
                or not re.fullmatch(r"archive:[0-9]+", summary.source_ref)):
            return None
        aid = int(summary.source_ref.split(":")[1])
        with self._cfg.connect(self._dbname, role_kind="reader") as conn:
            if verified_projects(conn, [aid]).get(aid) != summary.project:
                return None
        session = self.get_session(summary.source_ref)
        if (not session or not session.native_records or session.summary.project
                or session.summary.logical_session_id != summary.logical_session_id
                or session.summary.history_owner_id != self._history_owner):
            return None
        return replace(session, summary=replace(session.summary, project=summary.project, habit_scope_recovered=True))

    def list_live_sessions(self, *, since: str, limit: int, offset: int):
        # Include older in-window versions as metadata only, so pre-existing
        # terminal segments can supply an independently verifiable append prefix.
        return self.list_sessions(since=since, limit=limit, offset=offset)

    def list_sessions_by_refs(self, source_refs: Sequence[str]) -> list[HistorySessionSummary]:
        """Fetch metadata summaries for explicit archive:<id> refs without full-table scans."""
        aids: list[int] = []
        for ref in source_refs:
            s = str(ref or '').strip()
            if s.startswith('archive:'):
                try:
                    aids.append(int(s.split(':', 1)[1].split('#', 1)[0]))
                except ValueError:
                    continue
        if not aids:
            return []
        sql_txt = (
            "SELECT a.id, a.project, a.adapter, a.external_session_id, a.created_at, a.payload_path, a.cas_blob_sha256, "
            "COALESCE(u.source_format, CASE WHEN a.adapter='dsh' THEN 'dsh-jsonl' WHEN a.adapter='antigravity' THEN 'antigravity-session-jsonl-v1' ELSE a.adapter || '-jsonl' END) AS src_fmt, "
            "u.session_id AS logical_id, a.payload_sha256, COALESCE(u.total_bytes, st.logical_bytes), u.source_order "
            "FROM em_runtime.session_archives a "
            "LEFT JOIN em_runtime.session_archive_storage st ON st.archive_id=a.id "
            "LEFT JOIN LATERAL ("
            "  SELECT lu.source_format, lu.session_id, lu.total_bytes, lu.source_order FROM em_runtime.lan_session_uploads lu "
            "  WHERE lu.archive_id = a.id ORDER BY lu.received_at DESC LIMIT 1"
            ") u ON true "
            "WHERE a.id = ANY(%s::bigint[]) AND a.state = 'available' "
            "AND NOT EXISTS (SELECT 1 FROM em_runtime.archive_source_exclusions x WHERE x.archive_id=a.id) "
            f"AND NOT EXISTS (SELECT 1 FROM em_history.management_trash tp WHERE tp.kind = 'project' AND {_TRASH_PROJ_SQL} = a.project) "
            "AND NOT EXISTS (SELECT 1 FROM em_history.management_trash tb WHERE tb.kind = 'block' AND tb.key = ('archive:' || a.id::text)) "
            "ORDER BY a.created_at DESC, a.id DESC"
        )
        out: list[HistorySessionSummary] = []
        with self._cfg.connect(self._dbname, role_kind="reader") as conn:
            for row in conn.execute(sql_txt, (sorted(set(aids)),)).fetchall():
                aid, proj, adp, ext_id, created_at, pay_path, cas_sha, src_fmt, logical_id, digest, size, order = row
                has_blob = self._resolve_blob_path(str(cas_sha or ""), str(pay_path or ""), str(digest or "")) is not None
                out.append(HistorySessionSummary(
                    session_id=str(ext_id),
                    adapter=str(adp),
                    source_format=str(src_fmt or "codex-jsonl"),
                    project=str(proj),
                    source_ref=f"archive:{aid}",
                    library=self._library,
                    external_session_id=str(ext_id),
                    created_at=str(created_at),
                    has_raw_bytes=has_blob,
                    logical_session_id=str(logical_id or ""),
                    history_owner_id=self._history_owner,
                    source_digest=str(digest or ''), source_bytes=size, source_order=order,
                ))
        return out

    def _archive_entry(self, conn, aid):
        row = conn.execute(
            "SELECT a.id, a.project, a.adapter, a.external_session_id, a.payload_path, a.cas_blob_sha256, a.created_at, "
            "u.session_id,a.payload_sha256,st.manifest_sha256,st.content_sha256,st.logical_bytes,u.sha256,u.source_format "
            "FROM em_runtime.session_archives a LEFT JOIN em_runtime.session_archive_storage st ON st.archive_id=a.id "
            "LEFT JOIN LATERAL (SELECT lu.session_id,lu.source_format,CASE WHEN "
            "lu.sha256 IN (a.payload_sha256,a.cas_blob_sha256,st.content_sha256,split_part(a.external_session_id,':',2)) "
            "OR NOT EXISTS (SELECT 1 FROM em_runtime.lan_session_uploads other WHERE other.archive_id=a.id "
            "AND other.sha256<>lu.sha256) THEN lu.sha256 END AS sha256 "
            "FROM em_runtime.lan_session_uploads lu WHERE lu.archive_id=a.id "
            "ORDER BY (lu.sha256 IN (a.payload_sha256,a.cas_blob_sha256,st.content_sha256,split_part(a.external_session_id,':',2))) "
            "DESC NULLS LAST,lu.received_at DESC LIMIT 1) u ON true "
            "WHERE a.id = %s AND a.state = 'available' "
            "AND NOT EXISTS (SELECT 1 FROM em_runtime.archive_source_exclusions x WHERE x.archive_id=a.id) "
            f"AND NOT EXISTS (SELECT 1 FROM em_history.management_trash tp WHERE tp.kind = 'project' AND {_TRASH_PROJ_SQL} = a.project) "
            "AND NOT EXISTS (SELECT 1 FROM em_history.management_trash tb WHERE tb.kind = 'block' AND tb.key = ('archive:' || a.id::text))",
            (aid,),
        ).fetchone()
        if not row:
            return None
        _, _, _, _, location, cas, _, sid, digest, manifest, content, size, upload_sha, _ = row
        blob = self._resolve_blob_path(cas or '', location or '', digest or '')
        source = ArchiveSource(aid, str(blob), digest, manifest or '', content or '', size) if blob is not None else None
        options = dict(namespace=self._dbname, cas_root=self._cfg.cas_root, data_dir=self._data_dir,
                       session_id=sid or '', expected_native_sha=upload_sha or '')
        return row, source, options

    def _archive_pointer(self, src_ref, number):
        try:
            aid = int(src_ref.split(':', 1)[1].split('#', 1)[0])
        except ValueError:
            return False, f'session_not_found:{src_ref}'
        with self._cfg.connect(self._dbname, role_kind='reader') as conn:
            entry = self._archive_entry(conn, aid)
            if not entry:
                return False, f'session_not_found:{src_ref}'
            _, source, options = entry
            if number is None:
                return True, 'ok'
            count = 0
            if source is not None:
                with open_native_archive(source, **options) as stream:
                    # Preserve the extractor's one-based, nonblank event ordinal,
                    # even for a single tool record much larger than its analysis budget.
                    nonempty = False
                    while piece := stream.readline(65536):
                        nonempty = nonempty or bool(piece.strip())
                        if piece.endswith(b'\n'):
                            count += int(nonempty)
                            nonempty = False
                            if count >= number:
                                return True, 'ok'
                    count += int(nonempty)
            if not count:
                cleaned = conn.execute("SELECT CASE WHEN jsonb_typeof(body)='array' THEN jsonb_array_length(body) ELSE 0 END "
                    "FROM (SELECT CASE WHEN pg_input_is_valid(messages,'jsonb') THEN messages::jsonb END AS body "
                    "FROM em_runtime.conversation_history WHERE archive_id=%s) c", (aid,)).fetchone()
                count = cleaned[0] if cleaned else 0
        return (True, 'ok') if number <= count else (False, f'evidence_line_out_of_range:{number}>{count}')

    def get_session(self, source_ref: str) -> HistorySession | None:
        current = getattr(self, '_live_session', None)
        if current is not None and current.summary.source_ref == source_ref:
            return current
        if source_ref.startswith(("archive:", "session_archive:")):
            aid_str = source_ref.split(":", 1)[1].split("#", 1)[0]
            try:
                aid = int(aid_str)
            except ValueError:
                return None
            with self._cfg.connect(self._dbname, role_kind="reader") as conn:
                entry = self._archive_entry(conn, aid)
                if not entry:
                    return None
                row, source, options = entry
                _, proj, adp, ext_id, pay_path, cas_sha, created_at, logical_id, digest, manifest, content, size, upload_sha, fmt = row
                records, raw_bytes = _load_jsonl_records(source, **options) if source is not None else ([], b'')
                native_records = bool(raw_bytes and records and any(
                    r.raw_event and r.raw_event.get('type') for r in records))
                if not records:
                    ch_row = conn.execute(
                        "SELECT messages FROM em_runtime.conversation_history WHERE archive_id = %s",
                        (aid,),
                    ).fetchone()
                    if ch_row and ch_row[0]:
                        try:
                            msgs = json.loads(ch_row[0])
                            if isinstance(msgs, list):
                                records = [
                                    HistoryRawRecord(
                                        event_index=i,
                                        role=str(m.get("role") or "unknown") if isinstance(m, dict) else "unknown",
                                        content=str(m.get("content") or "") if isinstance(m, dict) else str(m),
                                        raw_event=m if isinstance(m, dict) else {"content": m},
                                    )
                                    for i, m in enumerate(msgs, start=1)
                                ]
                        except ValueError:
                            records = []
            summ = HistorySessionSummary(
                session_id=str(ext_id),
                adapter=str(adp),
                source_format=str(fmt or f"{adp}-jsonl"),
                project=str(proj),
                source_ref=f"archive:{aid}",
                library=self._library,
                external_session_id=str(ext_id),
                created_at=str(created_at),
                has_raw_bytes=bool(raw_bytes),
                logical_session_id=str(logical_id or ""),
                history_owner_id=self._history_owner,
            )
            return HistorySession(summary=summ, records=tuple(records), raw_bytes=raw_bytes, native_records=native_records)

        if source_ref.startswith("block:"):
            bid = source_ref.split(":", 1)[1].split("#", 1)[0]
            with self._cfg.connect(self._dbname, role_kind="reader") as conn:
                brow = conn.execute(
                    "SELECT b.block_id, b.adapter, b.native_session_id, b.observed_first_at, b.projects "
                    f"FROM em_history.blocks b WHERE b.block_id = %s AND {_VISIBLE_BLOCK_SQL}",
                    (bid,),
                ).fetchone()
                if not brow:
                    return None
                mrows = conn.execute(
                    "SELECT ordinal, role, content, recorded_at FROM em_history.messages WHERE block_id = %s ORDER BY ordinal",
                    (bid,),
                ).fetchall()
            projs = json.loads(brow[4] or "[]") if brow[4] else []
            records = [
                HistoryRawRecord(
                    event_index=int(ord_i) + 1,
                    role=str(role),
                    content=str(content),
                    raw_event={"ordinal": ord_i, "role": role, "content": content, "recorded_at": rec_at},
                )
                for ord_i, role, content, rec_at in mrows
            ]
            summ = HistorySessionSummary(
                session_id=str(brow[2] or bid),
                adapter=str(brow[1] or ""),
                source_format="candidate-block",
                project=str(projs[0]) if projs else "",
                source_ref=f"block:{bid}",
                library=self._library,
                external_session_id=str(brow[2] or bid),
                created_at=str(brow[3] or ""),
                has_raw_bytes=False,
                history_owner_id=self._history_owner,
            )
            return HistorySession(summary=summ, records=tuple(records), raw_bytes=b"")
        return None

    def check_pointer_with_reason(self, pointer: dict[str, Any]) -> tuple[bool, str]:
        if not isinstance(pointer, dict):
            return False, "invalid_evidence_pointer"
        src_ref = str(pointer.get("source_ref") or "").strip()
        line_no = pointer.get("line_no")
        if not src_ref and pointer.get("source"):
            m = _PTR_SRC_RE.match(str(pointer["source"]).strip())
            if m:
                kind, ident, idx = m.groups()
                src_ref = f"{'archive' if kind in ('archive', 'session_archive') else 'block'}:{ident}"
                if line_no is None and idx is not None:
                    line_no = int(idx)
        if not src_ref:
            return False, "missing_source_ref"
        if src_ref.startswith(('archive:', 'session_archive:')) and getattr(self, '_live_session', None) is None:
            try:
                num = int(line_no) if line_no is not None else None
            except (ValueError, TypeError):
                return False, 'invalid_line_no'
            if num is not None and num < 1:
                return False, f'evidence_line_out_of_range:{num}'
            return self._archive_pointer(src_ref, num)
        sess = self.get_session(src_ref)
        if sess is None:
            return False, f"session_not_found:{src_ref}"
        if line_no is not None:
            try:
                num = int(line_no)
            except (TypeError, ValueError):
                return False, "invalid_line_no"
            if num < 1 or num > len(sess.records):
                return False, f"evidence_line_out_of_range:{num}>{len(sess.records)}"
        return True, "ok"

    def verify_evidence_pointer(self, pointer: dict[str, Any]) -> bool:
        ok, _ = self.check_pointer_with_reason(pointer)
        return ok


class PgHistoryEvidenceVerifier:
    """EvidenceVerifier Protocol over PgHistoryReader with detailed mismatch reasons."""

    def __init__(self, reader: PgHistoryReader | None = None) -> None:
        if reader is not None:
            self._reader = reader
        else:
            dbname = str(os.environ.get("EVOLVMEM_HISTORY_PG_DB") or "").strip() or None
            uid = str(os.environ.get("EVOLVMEM_CONSOLE_OWNER_ID") or "").strip()
            self._reader = PgHistoryReader(dbname=dbname, user_id=uid)

    def verify_all(self, evidence: list[dict[str, Any]]) -> tuple[bool, str]:
        if not isinstance(evidence, list) or not evidence:
            return False, "missing_history_evidence"
        for ptr in evidence:
            ok, reason = self._reader.check_pointer_with_reason(ptr)
            if not ok:
                return False, reason
        return True, "ok"
