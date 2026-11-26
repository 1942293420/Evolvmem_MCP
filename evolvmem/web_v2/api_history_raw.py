"""Stream an owner's authorized native version, resolving every ID through its visible block."""
from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import re

import psycopg

from evolvmem.history_pg.archive_native import ArchiveReadError, ArchiveSource, open_native_archive
from evolvmem.history_pg.candidate_reader import _TRASH_PROJ_SQL, _VISIBLE_BLOCK_SQL
from evolvmem.history_pg.config import load_pg_history_config
from evolvmem.web_v2.common import V2ApiError, parse_bool_flag, resolve_actor_and_library


def _positive_id(value):
    if not re.fullmatch(r"[1-9][0-9]{0,18}", str(value)) or int(value) >= 2**63:
        raise V2ApiError("invalid_archive_id", 400)
    return int(value)


def _sources(cfg, dbname, block_id, *, archive_id=None, before=None):
    with cfg.connect(dbname, role_kind="reader") as conn:
        block = conn.execute(
            "SELECT b.native_session_id,COALESCE(NULLIF(b.native_device_id,''),b.device_id),"
            "b.source_archive_ids,b.adapter,b.block_sha256 FROM em_history.blocks b "
            f"WHERE b.block_id=%s AND {_VISIBLE_BLOCK_SQL}", (block_id,)
        ).fetchone()
        if not block:
            raise V2ApiError("history_source_not_found", 404)
        sid, device, raw_ids, adapter, revision = block
        ids = [n for n in json.loads(raw_ids or "[]") if type(n) is int and n > 0]
        # A logical session can occur on two devices. Historical exports require the
        # archived device/session binding, or an archival source of this exact block.
        query = (
            "WITH allowed(id) AS (SELECT unnest(%s::bigint[]) UNION SELECT xu.archive_id "
            "FROM em_runtime.lan_session_uploads xu WHERE xu.session_id=%s AND xu.device_id=%s "
            "AND xu.device_id<>'' AND xu.archive_id IS NOT NULL AND xu.attribution_reason<>'subagent_session') "
            "SELECT a.id,a.payload_path,a.payload_sha256,s.manifest_sha256,s.content_sha256,s.logical_bytes,"
            "a.created_at,u.source_order,u.sha256 FROM em_runtime.session_archives a "
            "JOIN allowed ON allowed.id=a.id LEFT JOIN em_runtime.session_archive_storage s ON s.archive_id=a.id "
            "LEFT JOIN LATERAL (SELECT count(*) AS hits, "
            "COALESCE(MAX(x.source_order) FILTER (WHERE x.sha256=a.cas_blob_sha256), "
            "CASE WHEN count(DISTINCT x.sha256)=1 THEN MAX(x.source_order) END) AS source_order, "
            "COALESCE(MAX(x.sha256) FILTER (WHERE x.sha256=a.cas_blob_sha256), "
            "MAX(x.sha256) FILTER (WHERE x.sha256=s.content_sha256), "
            "CASE WHEN count(DISTINCT x.sha256)=1 THEN MAX(x.sha256) END) AS sha256 "
            "FROM em_runtime.lan_session_uploads x WHERE x.archive_id=a.id "
            "AND x.session_id=%s AND x.device_id=%s AND x.device_id<>'' AND x.attribution_reason<>'subagent_session') u ON true "
            "WHERE a.state='available' AND a.adapter=%s AND (a.device_id='' OR a.device_id=%s) "
            "AND NOT EXISTS (SELECT 1 FROM em_runtime.archive_source_exclusions ex WHERE ex.archive_id=a.id) "
            f"AND NOT EXISTS (SELECT 1 FROM em_history.management_trash tp WHERE tp.kind='project' AND {_TRASH_PROJ_SQL}=a.project) "
            "AND NOT EXISTS (SELECT 1 FROM em_history.management_trash t WHERE t.kind='block' AND t.key='archive:'||a.id::text) "
        )
        values = [ids,sid or "",device or "",sid or "",device or "",adapter,device or ""]
        if archive_id is not None:
            query += "AND a.id=%s "
            values.append(archive_id)
        if before is not None:
            # An earlier device revision can arrive after a later one. Look up
            # the cursor in exactly this authorized source list before comparing.
            query = ("WITH versions AS MATERIALIZED (" + query + ") "
                     "SELECT v.* FROM versions v WHERE (COALESCE(v.source_order,-1),v.id) < "
                     "(SELECT COALESCE(c.source_order,-1),c.id FROM versions c WHERE c.id=%s) "
                     "ORDER BY v.source_order DESC NULLS LAST,v.id DESC LIMIT 51")
            values.append(before)
        else:
            query += "ORDER BY u.source_order DESC NULLS LAST,a.id DESC LIMIT 51"
        rows = conn.execute(query, values).fetchall()
    return sid or "", revision or "", rows


def serve_history_raw(handler, console, session, params):
    def owner():
        _, uid, is_owner, _, _ = resolve_actor_and_library(
            console, session, params.get("owner_id"), need_history=True, inspect=parse_bool_flag(params.get("inspect"))
        )
        if not is_owner:
            raise V2ApiError("history_raw_owner_required", 403)
        return uid

    uid = owner()
    block = str(params.get("block_id") or "")
    if not re.fullmatch(r"[A-Za-z0-9._:-]{1,256}", block) or set(params) - {
            "owner_id", "inspect", "block_id", "versions", "before", "archive_id"}:
        raise V2ApiError("invalid_history_export", 400)
    listing = params.get("versions") == "1"
    if ("versions" in params and not listing or listing and "archive_id" in params
            or not listing and ("before" in params or "archive_id" not in params)):
        raise V2ApiError("invalid_history_export", 400)
    before = _positive_id(params["before"]) if "before" in params else None
    aid = _positive_id(params["archive_id"]) if not listing else None
    started = False
    try:
        cfg = load_pg_history_config()
        dbname = cfg.resolve_user_history_db(uid)
        sid, _, rows = _sources(cfg, dbname, block, archive_id=aid, before=before)
        if listing:
            shown = rows[:50]
            handler._send_json({"ok": True, "versions": [
                {"archive_id": row[0], "created_at": row[6], "source_order": row[7],
                 "logical_bytes": row[5]} for row in shown],
                "before": shown[-1][0] if len(rows) > len(shown) else None}, 200)
            return
        if len(rows) != 1:
            raise V2ApiError("history_source_not_found", 404)
        row = rows[0]
        source = ArchiveSource(row[0], row[1], row[2], row[3] or "", row[4] or "", row[5])
        native_sha = row[8] or ""
        dd = Path(os.environ.get("EVOLVMEM_DATA_DIR") or "~/.claude/evolvmem").expanduser()
        with open_native_archive(source, namespace=dbname, cas_root=cfg.cas_root, data_dir=dd,
                                 session_id=sid, expected_native_sha=native_sha) as stream:
            # Check integrity before HTTP 200. Read only a bounded buffer, even for
            # a giant single-line tool output. Legacy envelopes may have no native SHA.
            verified = hashlib.sha256()
            size = 0
            while part := stream.read(1024 * 1024):
                verified.update(part)
                size += len(part)
            if native_sha and native_sha != verified.hexdigest():
                raise V2ApiError("history_source_digest_mismatch", 409)
            if owner() != uid or _sources(cfg, dbname, block, archive_id=aid)[2] != rows:
                raise V2ApiError("history_source_changed", 409)
            stream.seek(0)
            handler.send_response(200)
            handler.send_header("Content-Type", "application/x-ndjson")
            handler.send_header("Content-Disposition", f'attachment; filename="archive-{aid}.jsonl"')
            handler.send_header("Content-Length", str(size))
            handler.send_header("X-Archive-SHA256", verified.hexdigest())
            handler.send_header("Cache-Control", "private, no-store")
            handler.send_header("X-Content-Type-Options", "nosniff")
            handler.send_header("Cross-Origin-Resource-Policy", "same-origin")
            handler.end_headers()
            started = True
            while part := stream.read(1024 * 1024):
                handler.wfile.write(part)
    except V2ApiError:
        raise
    except (ArchiveReadError, OSError, ValueError, psycopg.Error):
        if started:
            handler.close_connection = True
            return
        raise V2ApiError("history_export_unavailable", 503) from None
