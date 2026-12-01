"""PG-backed chunked capture intake, 0600 atomic CAS storage, and status/assign/retry."""
from __future__ import annotations

import base64
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import time
from types import SimpleNamespace
from typing import Any

import psycopg
from psycopg.rows import dict_row

from evolvmem.archive_storage import ArchiveStorage, MAGIC as ARCHIVE_MAGIC
from evolvmem.history_pg import capture_v3
from evolvmem.history_pg.archive_v3 import VersionStore
from evolvmem.history_pg.capture_support import (
    _EXCLUDED_REASONS,
    _SHA256_RE,
    _PgCaptureSupportMixin,
    _utc_now,
)
from evolvmem.history_pg.config import PgHistoryConfig, PgHistoryPool
from evolvmem.history_pg.session_titles import (
    load_client_session_title,
    normalize_client_session_title,
    save_client_session_title,
)
from evolvmem.lan_sharing import LanError, validate_request_id
from evolvmem.product_policy import load_policy
from evolvmem.transcript_formats import CODEX_FORMAT, adapter_name, source_format


class PgCaptureStore(_PgCaptureSupportMixin):
    """Handles session archive intake and status strictly via PostgreSQL + CAS."""

    def __init__(self, config: PgHistoryConfig, *, pool: PgHistoryPool | None = None, data_dir: Path | str | None = None) -> None:
        self.config = config
        self.pool = pool or PgHistoryPool(config)
        self.cas_root = Path(config.cas_root)
        self.cas_root.mkdir(parents=True, exist_ok=True, mode=0o700)
        raw_dir = str(data_dir).strip() if data_dir is not None else ""
        if not raw_dir:
            raw_dir = str(os.environ.get("EVOLVMEM_DATA_DIR") or "").strip()
        self.data_dir: Path | None = Path(raw_dir).expanduser() if raw_dir else None

    def upload(self, user_id: str, args: dict[str, Any], *, statement_timeout_ms: int | None = None) -> dict[str, Any]:
        dev_id, sess_id = self._identity(args)
        digest = str(args.get("sha256") or "")
        if not _SHA256_RE.fullmatch(digest):
            raise LanError("invalid_transcript_hash")
        fmt = source_format(args.get("source_format", CODEX_FORMAT))
        total = args.get("total_bytes")
        offset = args.get("offset")
        if type(total) is not int or total < 1 or type(offset) is not int or offset < 0:
            raise LanError("invalid_chunk")
        base = capture_v3.declaration(args, sess_id, fmt, total, offset)
        req_id = str(args.get("request_id") or "")
        validate_request_id(req_id)
        order = args.get("source_order")
        decl_curr = args.get("current_sha256")
        if order is None and decl_curr is not None:
            raise LanError("invalid_source_order")
        if order is not None and (type(order) is not int or order < 1):
            raise LanError("invalid_source_order")
        if decl_curr is not None and (not isinstance(decl_curr, str) or not _SHA256_RE.fullmatch(decl_curr)):
            raise LanError("invalid_current_sha256")
        if not isinstance(args.get("content_b64"), str) or len(args["content_b64"]) > 349528:
            raise LanError("invalid_chunk")
        try:
            chunk = base64.b64decode(args.get("content_b64", ""), validate=True)
        except (ValueError, TypeError):
            raise LanError("invalid_chunk") from None
        if not chunk or len(chunk) > 262144 or offset + len(chunk) > total:
            raise LanError("invalid_chunk")

        raw_session_title = args.get("session_title")
        if raw_session_title is not None and (not isinstance(raw_session_title, str) or len(raw_session_title) > 200):
            raise LanError("invalid_arguments")
        clean_title = normalize_client_session_title(raw_session_title)
        payload_hash = hashlib.sha256(json.dumps(args, sort_keys=True, ensure_ascii=False).encode("utf-8")).hexdigest()
        declared_proj = str(args.get("project") or "")
        wire_order = order
        dbname = self.config.resolve_user_history_db(user_id)
        clear_v3_stage: Path | None = None
        with self.pool.connection(dbname, role_kind="writer", statement_timeout_ms=statement_timeout_ms) as conn:
            conn.row_factory = dict_row
            conn.execute("SELECT pg_advisory_xact_lock(hashtext(%s), hashtext(%s))", (dev_id, sess_id))
            # Request IDs are scoped to the user/tool and can collide across two sessions.
            conn.execute("SELECT pg_advisory_xact_lock(hashtextextended(%s, 0))",
                         (json.dumps(["session_archive_upload", user_id, req_id]),))
            prev_req = conn.execute(
                "SELECT payload_hash, result FROM em_runtime.lan_write_requests WHERE user_id=%s AND tool='session_archive_upload' AND request_id=%s",
                (user_id, req_id),
            ).fetchone()
            recovered_archive = None
            if prev_req is not None:
                replay = json.loads(prev_req["result"])
                exact_request = prev_req["payload_hash"] == payload_hash
                durable_terminal = replay.get("status") == "archived" or (
                    replay.get("submitted_status") == "archived" and bool(replay.get("submitted_archive_id")))
                if exact_request and durable_terminal:
                    if ((base is not None or replay.get("storage_format") == "evm3")
                            and (replay.get("status") == "archived" or replay.get("submitted_archive_id"))):
                        ver = VersionStore(self.cas_root, dbname)
                        capture_v3.clear_committed_stage(capture_v3.stage_path(ver.root, dev_id, sess_id, digest))
                    return replay
                # Some older collectors reused an ID across the chunks of ONE
                # snapshot. Preserve those replays without reusing IDs across versions.
                if not exact_request:
                    if base is not None or replay.get("archive_format") == "evm3":
                        raise LanError("request_id_conflict")
                    recovered_archive = self._archive_for_receiving_retry(conn, user_id, args, replay, prev_req["payload_hash"], fmt)
                    if recovered_archive:
                        replay = {**replay, "submitted_archive_id": recovered_archive}
                    if not self._same_legacy_request(conn, replay, dev_id, sess_id, digest, total,
                                                     fmt, declared_proj, order, decl_curr):
                        raise LanError("request_id_conflict")

            row = conn.execute(
                "SELECT * FROM em_runtime.lan_session_uploads WHERE device_id=%s AND session_id=%s AND sha256=%s FOR UPDATE",
                (dev_id, sess_id, digest),
            ).fetchone()
            if recovered_archive and (row is None or row["archive_id"] != recovered_archive or row["received_bytes"] != total):
                raise LanError("request_id_conflict")
            head = conn.execute(
                "SELECT * FROM em_runtime.lan_session_heads WHERE device_id=%s AND session_id=%s FOR UPDATE",
                (dev_id, sess_id),
            ).fetchone()
            if order is not None and conn.execute(
                "SELECT 1 FROM em_runtime.lan_session_uploads WHERE device_id=%s AND session_id=%s "
                "AND source_order=%s AND sha256<>%s LIMIT 1", (dev_id, sess_id, order, digest),
            ).fetchone():
                raise LanError("upload_metadata_conflict")
            if row is not None:
                if (
                    int(row["total_bytes"]) != total
                    or row["declared_project"] != declared_proj
                    or row["source_format"] != fmt
                ):
                    raise LanError("upload_metadata_conflict")
                if order is not None and row.get("source_order") is not None and int(row["source_order"]) != order:
                    floor = int(head["source_order"]) if (head is not None and head.get("source_order") is not None) else None
                    if not (row.get("archive_id") and decl_curr == digest and order > int(row["source_order"])
                            and (floor is None or order > floor)):
                        raise LanError("upload_metadata_conflict")
                if order is None and not row.get("archive_id"):
                    order = row["source_order"]

            stage = self._stage_path(dev_id, sess_id, digest)
            manifest_sha = digest
            parent_info = None
            tail = None
            physical_format = ""
            wire_base = base or capture_v3.Base("", 0)
            library_owners = {user_id}
            library_owners.update(uid for uid, db in getattr(self.config, "user_history_dbs", {}).items() if db == dbname)
            version_store = None
            if base is not None:
                parent_info = capture_v3.parent_record(conn, dev_id, sess_id, base, declared_proj, fmt, sorted(library_owners))
                capture_v3.bind_source(parent_info, self.cas_root, dbname, self.data_dir)
            if row is not None and row.get("archive_id"):
                arch = conn.execute(
                    "SELECT a.id,a.payload_path,a.payload_sha256,s.manifest_sha256,s.content_sha256,s.logical_bytes "
                    "FROM em_runtime.session_archives a "
                    "LEFT JOIN em_runtime.session_archive_storage s ON s.archive_id=a.id WHERE a.id=%s AND a.state='available'",
                    (row["archive_id"],),
                ).fetchone()
                if arch is None or not arch.get("payload_path"):
                    raise LanError("archive_payload_unavailable")
                # Already-owned historical receipts retain their own archive IDs,
                # current project and locator even after assignment or migration.
                capture_v3.bind_source(arch, self.cas_root, dbname, self.data_dir, replay=True)
                # A partial receipt being reconciled against a later completion
                # requires every registered native byte as well as this exact range.
                verify_prefix = capture_v3.Base(digest, total) if recovered_archive else base
                capture_v3.check_range(arch, sess_id, digest, offset, chunk, total, verify_prefix)
                manifest_sha = arch["manifest_sha256"] or digest
                received = total
                if Path(arch["payload_path"]).suffix == ".evm3":
                    physical_format = "evm3"
                    version_store = VersionStore(self.cas_root, dbname)
                    clear_v3_stage = capture_v3.stage_path(version_store.root, dev_id, sess_id, digest)
            else:
                version_store = VersionStore(self.cas_root, dbname, create=True)
                tail = capture_v3.Tail(version_store, dev_id, sess_id, digest, declared_proj, wire_base)
                if row is None and offset != wire_base.size:
                    raise LanError("invalid_chunk")
                received = int(row["received_bytes"]) if row is not None else wire_base.size
                if row is not None:
                    binding = tail.path / "binding"
                    available = False
                    if binding.exists() or binding.is_symlink():
                        tail.prepare(True)
                        available = tail.covers(received)
                    elif not wire_base.size and stage.is_file() and not stage.is_symlink():
                        try:
                            tail.resume_legacy(stage, received)
                            available = True
                        except capture_v3.StagingUnavailable:
                            pass
                    if not available and offset != wire_base.size:
                        return self._resume_receipt(row, head, dev_id, sess_id, wire_base, base is not None)
                    if not available:
                        received = wire_base.size
                        tail.prepare(False)
                elif offset + len(chunk) < total:
                    tail.prepare(False)
                try:
                    received = tail.accept(offset, chunk, received, total)
                except capture_v3.StagingUnavailable:
                    if row is None:
                        raise
                    tail.mark_unavailable()
                    return self._resume_receipt(row, head, dev_id, sess_id, wire_base, base is not None)
            complete = received == total

            stale = head is not None and head.get("source_order") is not None and order is not None and order < int(head["source_order"])
            archive_id = int(row["archive_id"]) if (row is not None and row.get("archive_id")) else None
            project = str(row["project"]) if row is not None else declared_proj
            reason = str(row["attribution_reason"]) if row is not None else ""
            extends_current = False

            if complete and archive_id is None:
                full_prefix = None
                if base is None and head is not None and head["sha256"] != digest:
                    prior = conn.execute("SELECT total_bytes,source_format FROM em_runtime.lan_session_uploads "
                                         "WHERE device_id=%s AND session_id=%s AND sha256=%s AND archive_id IS NOT NULL",
                                         (dev_id, sess_id, head["sha256"])).fetchone()
                    if prior and prior["source_format"] == fmt and 0 < prior["total_bytes"] < total:
                        candidate = capture_v3.Base(head["sha256"], prior["total_bytes"])
                        try:
                            with tail.open(total) as source:
                                extends_current = capture_v3.prefix_matches(source, candidate)
                        except capture_v3.StagingUnavailable:
                            if row is None:
                                raise
                            tail.mark_unavailable()
                            return self._resume_receipt(row, head, dev_id, sess_id, wire_base, base is not None)
                        if extends_current:
                            try:
                                registered = capture_v3.parent_record(conn, dev_id, sess_id, candidate, declared_proj,
                                                                      fmt, sorted(library_owners))
                                capture_v3.bind_source(registered, self.cas_root, dbname, self.data_dir)
                            except LanError:
                                # Independent full bytes can still be archived. A different declaration
                                # cannot use this head as chronology proof for a source without an order.
                                extends_current = False
                            else:
                                full_prefix = candidate, registered
                try:
                    cas_file, manifest_sha, reason = capture_v3.finish(
                        version_store, tail, total, digest, sess_id, wire_base, parent_info, fmt=fmt, full_prefix=full_prefix)
                except capture_v3.StagingUnavailable:
                    if row is None:
                        raise
                    tail.mark_unavailable()
                    return self._resume_receipt(row, head, dev_id, sess_id, wire_base, base is not None)
                clear_v3_stage = tail.path
                physical_format = "evm3"
                excluded = reason in _EXCLUDED_REASONS
                if excluded:
                    project = ""
                cas_path_str = str(cas_file)
                ext_id = hashlib.sha256(json.dumps([dev_id, sess_id]).encode("utf-8")).hexdigest() + ":" + digest
                now_utc = _utc_now()
                arch_row = conn.execute(
                    "INSERT INTO em_runtime.session_archives "
                    "(project, adapter, external_session_id, payload_path, payload_sha256, state, expires_at, created_at, device_id, cas_blob_sha256) "
                    "VALUES (%s,%s,%s,%s,%s,'available','',%s,%s,%s) RETURNING id",
                    (project, adapter_name(fmt), ext_id, cas_path_str, digest, now_utc, dev_id, digest),
                ).fetchone()
                archive_id = int(arch_row["id"])
                conn.execute(
                    "INSERT INTO em_runtime.session_archive_storage (archive_id, manifest_sha256, content_sha256, logical_bytes) "
                    "VALUES (%s,%s,%s,%s) ON CONFLICT (archive_id) DO NOTHING",
                    (archive_id, manifest_sha, digest, total),
                )

            if complete and order is None and head is not None and head["sha256"] != digest:
                # A replay of known history has no source-order evidence to revive it.
                # After an ordered head, an unnumbered new full snapshot can establish
                # forward progression by proving that it extends the whole current head.
                stale = bool(row and row.get("archive_id")) or (head.get("source_order") is not None and not extends_current)
            extraction = str(row["extraction_status"]) if row is not None else "not_requested"
            backfill = str(row["backfill_status"]) if row is not None else "pending"
            if complete:
                if reason in _EXCLUDED_REASONS:
                    extraction, backfill = "excluded", "excluded"
                elif stale:
                    extraction = "not_requested" if extraction in ("pending", "superseded") else extraction
                    backfill = "superseded" if backfill == "pending" else backfill
                elif args.get("extract") and extraction == "not_requested":
                    extraction = "pending" if project else "unassigned"

            now_ts = time.time()
            conn.execute(
                "INSERT INTO em_runtime.lan_session_uploads "
                "(device_id, session_id, sha256, project, declared_project, attribution_reason, received_at, "
                "total_bytes, received_bytes, archive_id, extraction_status, source_order, backfill_status, source_format) "
                "VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s) "
                "ON CONFLICT (device_id, session_id, sha256) DO UPDATE SET "
                "received_bytes=EXCLUDED.received_bytes, archive_id=COALESCE(em_runtime.lan_session_uploads.archive_id, EXCLUDED.archive_id), "
                "project=EXCLUDED.project, attribution_reason=EXCLUDED.attribution_reason, "
                "source_order=COALESCE(EXCLUDED.source_order, em_runtime.lan_session_uploads.source_order), "
                "backfill_status=EXCLUDED.backfill_status, extraction_status=EXCLUDED.extraction_status",
                (dev_id, sess_id, digest, project, declared_proj, reason, now_ts, total, received, archive_id, extraction, order, backfill, fmt),
            )

            promote = complete and not stale and (
                head is None or decl_curr == digest or order is None or head.get("source_order") is None or order >= int(head["source_order"])
            )
            if promote:
                keep_order = order if order is not None else (head.get("source_order") if head else None)
                conn.execute(
                    "INSERT INTO em_runtime.lan_session_heads (device_id, session_id, sha256, source_order) VALUES (%s,%s,%s,%s) "
                    "ON CONFLICT (device_id, session_id) DO UPDATE SET sha256=EXCLUDED.sha256, source_order=COALESCE(EXCLUDED.source_order, em_runtime.lan_session_heads.source_order)",
                    (dev_id, sess_id, digest, keep_order),
                )
                head = {"device_id": dev_id, "session_id": sess_id, "sha256": digest, "source_order": keep_order}

            if complete:
                conn.execute(
                    "INSERT INTO em_runtime.lan_memory_revision (id, revision) VALUES (1, 1) "
                    "ON CONFLICT (id) DO UPDATE SET revision = em_runtime.lan_memory_revision.revision + 1"
                )

            saved = conn.execute(
                "SELECT * FROM em_runtime.lan_session_uploads WHERE device_id=%s AND session_id=%s AND sha256=%s",
                (dev_id, sess_id, digest),
            ).fetchone()
            if stale and head is not None:
                head_up = conn.execute(
                    "SELECT * FROM em_runtime.lan_session_uploads WHERE device_id=%s AND session_id=%s AND sha256=%s",
                    (dev_id, sess_id, head["sha256"]),
                ).fetchone()
                receipt = self._receipt(head_up or saved, head, status="stale")
                receipt["submitted_sha256"] = digest
                receipt["submitted_total_bytes"] = total
                receipt.update(submitted_source_order=saved["source_order"], submitted_next_offset=received,
                               submitted_source_format=fmt, submitted_project=project,
                               submitted_status="archived" if archive_id is not None else "receiving")
                if archive_id is not None:
                    receipt["submitted_archive_id"] = archive_id
            else:
                receipt = self._receipt(saved, head)
            receipt.update(device_id=dev_id, session_id=sess_id, submitted_device_id=dev_id, submitted_session_id=sess_id,
                           submitted_declared_project=declared_proj, submitted_request_order=wire_order,
                           submitted_request_format=fmt)
            if base is not None:
                receipt.update(archive_format="evm3", base_bytes=base.size, base_sha256=base.digest)
            if physical_format:
                receipt["storage_format"] = physical_format

            if complete and archive_id is not None:
                # Replays of historical versions can refer to an encrypted envelope
                # whose physical and logical receipts both differ from the native upload.
                # Preserve the raw archive's project as well as its recorded bytes.
                stored = conn.execute(
                    "SELECT a.id,a.project,a.adapter,a.payload_path,a.payload_sha256,a.created_at,"
                    "s.manifest_sha256,s.content_sha256,s.logical_bytes FROM em_runtime.session_archives a "
                    "LEFT JOIN em_runtime.session_archive_storage s ON s.archive_id=a.id WHERE a.id=%s",
                    (archive_id,),
                ).fetchone()
                self._record_journal(
                    conn,
                    library_key=user_id,
                    request_id=req_id,
                    actor_id=user_id,
                    op_type="session_archive_upload",
                    target_table="em_runtime.session_archives",
                    target_key=str(archive_id),
                    payload={
                        "archive": {key: stored[key] for key in ("id", "project", "adapter", "payload_path", "payload_sha256", "created_at")},
                        "storage": {"archive_id": archive_id, "manifest_sha256": stored["manifest_sha256"] or manifest_sha,
                                    "content_sha256": stored["content_sha256"] or digest,
                                    "logical_bytes": stored["logical_bytes"] if stored["logical_bytes"] is not None else total},
                        "upload": {
                            "device_id": dev_id, "session_id": sess_id, "sha256": digest, "project": project,
                            "declared_project": declared_proj, "attribution_reason": reason,
                            "total_bytes": total, "received_bytes": received, "archive_id": archive_id,
                            "extraction_status": extraction, "source_order": order,
                            "backfill_status": backfill, "source_format": fmt,
                        },
                        "head": head if promote else None,
                    },
                )
            if clean_title and complete and reason not in _EXCLUDED_REASONS:
                if promote or not load_client_session_title(conn, sess_id):
                    save_client_session_title(
                        conn,
                        session_id=sess_id,
                        title=clean_title,
                        device_id=dev_id,
                        source="session_archive_upload",
                    )

            conn.execute(
                "INSERT INTO em_runtime.lan_write_requests (user_id, tool, request_id, payload_hash, result) "
                "VALUES (%s,%s,%s,%s,%s) ON CONFLICT (user_id, tool, request_id) DO UPDATE SET "
                "payload_hash=EXCLUDED.payload_hash, result=EXCLUDED.result, created_at=clock_timestamp()",
                (user_id, "session_archive_upload", req_id, payload_hash, json.dumps(receipt, ensure_ascii=False)),
            )
        capture_v3.clear_committed_stage(clear_v3_stage)
        if promote and archive_id is not None and reason not in _EXCLUDED_REASONS:
            self._sync_live_history_best_effort(dbname, dev_id, sess_id, digest, total, session_title=clean_title)
        return receipt
