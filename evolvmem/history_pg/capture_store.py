"""PG-backed chunked capture intake, 0600 atomic CAS storage, and status/assign/retry."""
from __future__ import annotations

import base64
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import re
import threading
import time
from types import SimpleNamespace
from typing import Any

import psycopg
from psycopg.rows import dict_row

from evolvmem.archive_storage import ArchiveStorage, MAGIC as ARCHIVE_MAGIC
from evolvmem.history_pg import capture_v3
from evolvmem.history_pg.archive_v3 import VersionStore, open_version
from evolvmem.history_pg.candidate_reader import _VISIBLE_BLOCK_SQL
from evolvmem.history_pg.config import PgHistoryConfig, PgHistoryPool
from evolvmem.history_pg.live_history_sync import sync_single_head
from evolvmem.history_pg.session_titles import (
    load_client_session_title,
    normalize_client_session_title,
    save_client_session_title,
)
from evolvmem.lan_sharing import LanError, validate_request_id
from evolvmem.product_policy import load_policy
from evolvmem.transcript_formats import CODEX_FORMAT, adapter_name, source_format

_SHA256_RE = re.compile(r"^[0-9a-f]{64}$")
_EXCLUDED_REASONS = frozenset({"subagent_session"})


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


class PgCaptureStore:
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

    def _existing_archive_path(self, raw_path: str) -> Path:
        raw_str = str(raw_path or "").strip()
        if not raw_str:
            raise LanError("archive_payload_unavailable")
        cand = Path(raw_str).expanduser()
        if ".." in cand.parts:
            raise LanError("archive_payload_unavailable")
        if cand.is_absolute():
            if cand.is_symlink():
                raise LanError("archive_payload_unavailable")
            allowed = [self.cas_root.resolve()] + ([self.data_dir.resolve()] if self.data_dir else [])
            target = cand.resolve()
            if not target.is_file() or not any(target.is_relative_to(root) for root in allowed):
                raise LanError("archive_payload_unavailable")
        else:
            if self.data_dir is None:
                raise LanError("archive_payload_unavailable")
            cur = self.data_dir
            for part in cand.parts:
                cur = cur / part
                if cur.is_symlink():
                    raise LanError("archive_payload_unavailable")
            data_root = self.data_dir.resolve()
            target = (self.data_dir / cand).resolve()
            if not target.is_relative_to(data_root) or not target.is_file():
                raise LanError("archive_payload_unavailable")
        return target

    def _read_existing_archive(self, raw_path: str) -> bytes:
        target = self._existing_archive_path(raw_path)
        if target.suffix == ".evm3":
            with open_version(target, target.stem) as stream:
                return stream.read()
        blob = target.read_bytes()
        if not blob.startswith(ARCHIVE_MAGIC):
            return blob
        key_dir = self.data_dir if (self.data_dir is not None and (self.data_dir / "archive.key").is_file()) else None
        if key_dir is None:
            key_dir = next((p for p in target.parents if (p / "archive.key").is_file()), None)
        if key_dir is None:
            raise LanError("archive_payload_unavailable")
        try:
            key = (key_dir / "archive.key").read_bytes()
            if len(key) != 32:
                raise LanError("archive_payload_unavailable")
            unpacked = ArchiveStorage(SimpleNamespace(data_dir=key_dir), key).unpack(blob)
        except (ValueError, OSError) as exc:
            raise LanError("archive_payload_unavailable") from exc
        if unpacked.lstrip().startswith("{"):
            try:
                env = json.loads(unpacked)
                if isinstance(env, dict) and isinstance(env.get("transcript"), str):
                    return env["transcript"].encode("utf-8")
            except ValueError:
                pass
        return unpacked.encode("utf-8")

    def _stage_path(self, device_id: str, session_id: str, sha256: str) -> Path:
        key_hash = hashlib.sha256(f"{device_id}|{session_id}|{sha256}".encode("utf-8")).hexdigest()
        return self.cas_root / "staging" / f"{key_hash}.part"

    def _cas_path(self, sha256: str) -> Path:
        return self.cas_root / sha256[:2] / sha256[2:4] / f"{sha256}.jsonl"

    @staticmethod
    def _identity(args: dict[str, Any]) -> tuple[str, str]:
        dev = str(args.get("device_id") or "").strip()
        sid = str(args.get("session_id") or "").strip()
        if not dev or len(dev) > 64 or not sid or len(sid) > 128:
            raise LanError("invalid_arguments")
        return dev, sid

    @staticmethod
    def _receipt(row: dict[str, Any], head: dict[str, Any] | None, *, status: str | None = None) -> dict[str, Any]:
        policy = load_policy()
        is_curr = False
        if row.get("archive_id") and head is not None:
            is_curr = head.get("sha256") == row["sha256"]
        res: dict[str, Any] = {
            "status": status or ("archived" if row.get("archive_id") else "receiving"),
            "next_offset": int(row["received_bytes"]),
            "total_bytes": int(row["total_bytes"]),
            "source_sha256": row["sha256"],
            "source_order": row["source_order"],
            "source_format": row["source_format"],
            "current": is_curr,
            "extraction_status": row["extraction_status"],
            "project": row["project"],
            "attribution_reason": row["attribution_reason"],
            "backfill_status": row["backfill_status"],
            "ai_processing_enabled": bool(policy.ai_processing_enabled),
        }
        if not res["ai_processing_enabled"] and row["extraction_status"] in ("pending", "processing", "not_requested", "unassigned"):
            res["processing_state"] = "paused"
            res["processing_reason"] = "ai_processing_disabled"
        if row.get("archive_id"):
            res["archive_id"] = int(row["archive_id"])
            res["source_revision"] = row["sha256"]
        if row.get("error"):
            res["processing_error"] = row["error"]
        return res

    @staticmethod
    def _record_journal(
        conn: psycopg.Connection,
        *,
        library_key: str,
        request_id: str,
        actor_id: str,
        op_type: str,
        target_table: str,
        target_key: str,
        payload: dict[str, Any],
    ) -> None:
        conn.execute(
            "INSERT INTO em_runtime.cutover_write_journal (library_key, request_id, actor_id, op_type, target_table, target_key, payload) "
            "VALUES (%s,%s,%s,%s,%s,%s,%s::jsonb) ON CONFLICT (library_key, request_id, op_type, target_key) DO UPDATE SET "
            "payload=EXCLUDED.payload, replayed_to_sqlite=false, created_at=clock_timestamp()",
            (library_key, request_id, actor_id, op_type, target_table, target_key, json.dumps(payload, ensure_ascii=False)),
        )

    @staticmethod
    def _same_legacy_request(conn, replay, dev, sid, digest, total, fmt, project, order, current_sha):
        if (replay.get("submitted_sha256", replay.get("source_sha256")) != digest
                or replay.get("submitted_total_bytes", replay.get("total_bytes")) != total):
            return False
        if "submitted_device_id" in replay:
            if (replay["submitted_device_id"] != dev or replay.get("submitted_session_id") != sid
                    or replay.get("submitted_declared_project") != project or replay.get("submitted_request_format") != fmt):
                return False
            if replay.get("submitted_request_order") == order:
                return True
        # Older receipts omitted the identity. A terminal receipt names its own
        # archive; a receiving receipt can be bound only if its original upload
        # row is unique in this user's database. The exact prior payload hash
        # remains replayable even when two devices submitted identical bytes.
        archive_id = replay.get("submitted_archive_id")
        if replay.get("status") == "archived":
            archive_id = replay.get("archive_id")
        if "submitted_device_id" in replay and not archive_id:
            return False
        condition = " AND u.archive_id=%s" if archive_id else ""
        values = (digest, total, archive_id) if archive_id else (digest, total)
        matches = conn.execute(
            "SELECT u.device_id,u.session_id,u.declared_project,u.source_format,u.source_order,h.source_order AS head_order "
            "FROM em_runtime.lan_session_uploads u LEFT JOIN em_runtime.lan_session_heads h USING(device_id,session_id) "
            "WHERE u.sha256=%s AND u.total_bytes=%s" + condition + " LIMIT 2", values).fetchall()
        if len(matches) != 1:
            return False
        original = matches[0]
        if (original["device_id"] != dev or original["session_id"] != sid
                or original["declared_project"] != project or original["source_format"] != fmt):
            return False
        if "submitted_device_id" not in replay and (order is None or original["source_order"] == order):
            return True
        # The Windows full protocol names an offset by session and native SHA, without the order.
        # A newer current claim for the same confirmed archive still has to pass the normal range,
        # immutable metadata and head-selection checks below before a fresh receipt is recorded.
        return bool(archive_id and current_sha == digest and order is not None
                    and (original["source_order"] is None or order > original["source_order"])
                    and (original["head_order"] is None or order > original["head_order"]))

    @staticmethod
    def _archive_for_receiving_retry(conn, user_id, args, replay, original_hash, fmt):
        # A first chunk may keep its receiving receipt after a later chunk
        # commits. Windows can name that same first chunk at a newer order.
        prior_order = replay.get("submitted_request_order")
        digest = args["sha256"]
        if (type(prior_order) is not int or args.get("source_order") is None
                or args["source_order"] <= prior_order or args.get("current_sha256") != digest
                or replay.get("submitted_status", replay.get("status")) != "receiving"
                or replay.get("submitted_archive_id") or "submitted_device_id" not in replay):
            return None
        # Require the exact former request body, with only its chronology
        # restored. Older clients could omit the original current claim.
        former = dict(args, source_order=prior_order)
        def original_payload():
            return hashlib.sha256(json.dumps(former, sort_keys=True, ensure_ascii=False).encode()).hexdigest() == original_hash
        if not original_payload():
            former.pop("current_sha256")
            if not original_payload():
                return None
        dev, sid = replay["submitted_device_id"], replay.get("submitted_session_id")
        identity = hashlib.sha256(json.dumps([dev, sid]).encode()).hexdigest() + ":" + digest
        completed = conn.execute(
            "SELECT u.archive_id FROM em_runtime.lan_session_uploads u JOIN em_runtime.session_archives a ON a.id=u.archive_id "
            "WHERE u.device_id=%s AND u.session_id=%s AND u.sha256=%s AND u.total_bytes=%s AND u.received_bytes=u.total_bytes "
            "AND u.declared_project=%s AND u.source_format=%s AND a.device_id=u.device_id AND a.external_session_id=%s "
            "AND a.adapter=%s AND a.state='available' AND EXISTS (SELECT 1 FROM em_runtime.cutover_write_journal j "
            "WHERE j.library_key=%s AND j.actor_id=%s AND j.op_type='session_archive_upload' "
            "AND j.target_table='em_runtime.session_archives' AND j.target_key=u.archive_id::text)",
            (dev, sid, digest, args["total_bytes"], replay.get("submitted_declared_project"), fmt,
             identity, adapter_name(fmt), user_id, user_id),
        ).fetchone()
        return completed["archive_id"] if completed else None

    def _resume_receipt(self, row, head, dev, sid, wire_base, explicit):
        receipt = self._receipt(row, head)
        receipt.update(status="receiving", current=False, next_offset=wire_base.size,
                       resume_required=True, resume_offset=wire_base.size,
                       device_id=dev, session_id=sid, submitted_device_id=dev, submitted_session_id=sid,
                       submitted_status="receiving", submitted_sha256=row["sha256"], submitted_next_offset=wire_base.size,
                       submitted_total_bytes=row["total_bytes"], submitted_source_format=row["source_format"],
                       submitted_source_order=row["source_order"], submitted_project=row["declared_project"])
        if explicit:
            receipt.update(archive_format="evm3", base_bytes=wire_base.size, base_sha256=wire_base.digest)
        return receipt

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

    def _sync_live_history_best_effort(
        self, dbname: str, dev_id: str, sess_id: str, digest: str, total: int, *, session_title: str = "",
    ) -> None:
        """Best-effort materialization into em_history browse tables after CAS archive upload."""
        def _run() -> None:
            try:
                sync_single_head(
                    self.pool, dbname, device_id=dev_id, session_id=sess_id, sha256=digest,
                    session_title=session_title,
                )
            except Exception:
                pass
        if total <= 8 * 1024 * 1024:
            _run()
        else:
            threading.Thread(target=_run, daemon=True, name='live-history-sync').start()

    def _build_status(self, conn: psycopg.Connection, dev_id: str, sess_id: str, handoff: Any = None) -> dict[str, Any]:
        head = conn.execute("SELECT * FROM em_runtime.lan_session_heads WHERE device_id=%s AND session_id=%s", (dev_id, sess_id)).fetchone()
        row = None
        if head is not None and head.get("sha256"):
            row = conn.execute(
                "SELECT * FROM em_runtime.lan_session_uploads WHERE device_id=%s AND session_id=%s AND sha256=%s",
                (dev_id, sess_id, head["sha256"]),
            ).fetchone()
        if row is None:
            row = conn.execute(
                "SELECT * FROM em_runtime.lan_session_uploads WHERE device_id=%s AND session_id=%s ORDER BY received_at DESC LIMIT 1",
                (dev_id, sess_id),
            ).fetchone()
        if row is None:
            result: dict[str, Any] = {"status": "not_found"}
        else:
            result = self._receipt(row, head)
            if row.get("archive_id"):
                arch = conn.execute("SELECT state FROM em_runtime.session_archives WHERE id=%s", (row["archive_id"],)).fetchone()
                result["payload_state"] = arch["state"] if arch else "unavailable"
                indexed = conn.execute(
                    "SELECT b.block_sha256 FROM em_history.blocks b WHERE b.block_id=%s AND b.device_id=%s "
                    f"AND {_VISIBLE_BLOCK_SQL}", (f"live-{sess_id}", dev_id),
                ).fetchone()
                result["history_index_state"] = (
                    "current" if indexed and indexed["block_sha256"] == row["sha256"]
                    else "different_revision" if indexed else "no_visible_live_block"
                )
                result["history_index_revision"] = indexed["block_sha256"] if indexed else None

        if isinstance(handoff, dict):
            result["handoff"] = {
                "schema_version": 1,
                "project": handoff.get("project", ""),
                "source_sha256": handoff.get("sha256", ""),
                "source_format": handoff.get("source_format", CODEX_FORMAT),
                "covers_source": False,
                "state": "blocked" if not load_policy().ai_processing_enabled else "pending",
                "reason": "ai_processing_disabled" if not load_policy().ai_processing_enabled else "organization_task_missing",
            }
        return result

    def status(self, user_id: str, args: dict[str, Any], *, statement_timeout_ms: int | None = None) -> dict[str, Any]:
        dev_id, sess_id = self._identity(args)
        handoff = args.get("handoff")
        dbname = self.config.resolve_user_history_db(user_id)
        with self.pool.connection(dbname, role_kind="reader", statement_timeout_ms=statement_timeout_ms) as conn:
            conn.row_factory = dict_row
            return self._build_status(conn, dev_id, sess_id, handoff)

    def assign(self, user_id: str, args: dict[str, Any], *, statement_timeout_ms: int | None = None) -> dict[str, Any]:
        dev_id, sess_id = self._identity(args)
        project = str(args.get("project") or "").strip()
        req_id = str(args.get("request_id") or "")
        validate_request_id(req_id)
        if not project or len(project) > 128:
            raise LanError("invalid_arguments")
        payload_hash = hashlib.sha256(json.dumps(args, sort_keys=True, ensure_ascii=False).encode("utf-8")).hexdigest()
        dbname = self.config.resolve_user_history_db(user_id)
        with self.pool.connection(dbname, role_kind="writer", statement_timeout_ms=statement_timeout_ms) as conn:
            conn.row_factory = dict_row
            conn.execute("SELECT pg_advisory_xact_lock(hashtext(%s), hashtext(%s))", (dev_id, sess_id))
            prev_req = conn.execute(
                "SELECT payload_hash, result FROM em_runtime.lan_write_requests WHERE user_id=%s AND tool='session_archive_assign' AND request_id=%s",
                (user_id, req_id),
            ).fetchone()
            if prev_req is not None:
                if prev_req["payload_hash"] != payload_hash:
                    raise LanError("request_id_conflict")
                return json.loads(prev_req["result"])
            known = conn.execute("SELECT 1 FROM em_runtime.context_project_registry WHERE project=%s AND status='active'", (project,)).fetchone()
            if known is None:
                raise LanError("project_not_registered")
            row = conn.execute(
                "SELECT * FROM em_runtime.lan_session_uploads WHERE device_id=%s AND session_id=%s ORDER BY received_at DESC LIMIT 1 FOR UPDATE",
                (dev_id, sess_id),
            ).fetchone()
            if row is None:
                raise LanError("archive_not_found")
            conn.execute(
                "UPDATE em_runtime.lan_session_uploads SET project=%s WHERE device_id=%s AND session_id=%s AND sha256=%s",
                (project, dev_id, sess_id, row["sha256"]),
            )
            if row.get("archive_id"):
                conn.execute("UPDATE em_runtime.session_archives SET project=%s WHERE id=%s", (project, row["archive_id"]))
            self._record_journal(
                conn, library_key=user_id, request_id=req_id, actor_id=user_id,
                op_type="session_archive_assign", target_table="em_runtime.lan_session_uploads",
                target_key=f"{dev_id}:{sess_id}:{row['sha256']}",
                payload={"device_id": dev_id, "session_id": sess_id, "sha256": row["sha256"], "project": project},
            )
            receipt = self._build_status(conn, dev_id, sess_id, args.get("handoff"))
            conn.execute(
                "INSERT INTO em_runtime.lan_write_requests (user_id, tool, request_id, payload_hash, result) VALUES (%s,%s,%s,%s,%s) ON CONFLICT DO NOTHING",
                (user_id, "session_archive_assign", req_id, payload_hash, json.dumps(receipt, ensure_ascii=False)),
            )
            return receipt

    def retry(self, user_id: str, args: dict[str, Any], *, statement_timeout_ms: int | None = None) -> dict[str, Any]:
        dev_id, sess_id = self._identity(args)
        req_id = str(args.get("request_id") or "")
        validate_request_id(req_id)
        payload_hash = hashlib.sha256(json.dumps(args, sort_keys=True, ensure_ascii=False).encode("utf-8")).hexdigest()
        dbname = self.config.resolve_user_history_db(user_id)
        with self.pool.connection(dbname, role_kind="writer", statement_timeout_ms=statement_timeout_ms) as conn:
            conn.row_factory = dict_row
            conn.execute("SELECT pg_advisory_xact_lock(hashtext(%s), hashtext(%s))", (dev_id, sess_id))
            prev_req = conn.execute(
                "SELECT payload_hash, result FROM em_runtime.lan_write_requests WHERE user_id=%s AND tool='session_archive_retry' AND request_id=%s",
                (user_id, req_id),
            ).fetchone()
            if prev_req is not None:
                if prev_req["payload_hash"] != payload_hash:
                    raise LanError("request_id_conflict")
                return json.loads(prev_req["result"])
            conn.execute(
                "UPDATE em_runtime.lan_session_uploads SET error='' WHERE device_id=%s AND session_id=%s",
                (dev_id, sess_id),
            )
            receipt = self._build_status(conn, dev_id, sess_id, args.get("handoff"))
            conn.execute(
                "INSERT INTO em_runtime.lan_write_requests (user_id, tool, request_id, payload_hash, result) VALUES (%s,%s,%s,%s,%s) ON CONFLICT DO NOTHING",
                (user_id, "session_archive_retry", req_id, payload_hash, json.dumps(receipt, ensure_ascii=False)),
            )
            return receipt

    def sync_titles(self, user_id: str, args: dict[str, Any], *, statement_timeout_ms: int | None = None) -> dict[str, Any]:
        dev_id = str(args.get("device_id") or "").strip()
        if not dev_id or len(dev_id) > 64:
            raise LanError("invalid_arguments")
        raw_titles = args.get("titles")
        if not isinstance(raw_titles, list) or not 1 <= len(raw_titles) <= 200:
            raise LanError("invalid_arguments")
        entries: list[tuple[str, str, str]] = []
        for item in raw_titles:
            if not isinstance(item, dict):
                raise LanError("invalid_arguments")
            sid = str(item.get("session_id") or "").strip()
            raw_title = item.get("title")
            raw_updated = item.get("updated_at")
            if not sid or len(sid) > 128 or not isinstance(raw_title, str) or len(raw_title) > 200:
                raise LanError("invalid_arguments")
            if raw_updated is not None and (not isinstance(raw_updated, str) or len(raw_updated) > 64):
                raise LanError("invalid_arguments")
            clean = normalize_client_session_title(raw_title)
            if clean:
                entries.append((sid, clean, str(raw_updated or "").strip()))

        if not entries:
            return {"ok": True, "received": len(raw_titles), "saved": 0, "updated_blocks": 0}

        dbname = self.config.resolve_user_history_db(user_id)
        saved = 0
        updated_blocks = 0
        with self.pool.connection(dbname, role_kind="writer", statement_timeout_ms=statement_timeout_ms) as conn:
            sids = sorted({sid for sid, _, _ in entries})
            excluded_rows = conn.execute(
                "SELECT DISTINCT session_id FROM em_runtime.lan_session_uploads "
                "WHERE session_id = ANY(%s) AND attribution_reason = ANY(%s)",
                (sids, sorted(_EXCLUDED_REASONS)),
            ).fetchall()
            excluded_sids = {str(r[0]) for r in excluded_rows if r and r[0]}
            for sid, clean, updated_at in entries:
                if sid in excluded_sids:
                    continue
                res = save_client_session_title(
                    conn,
                    session_id=sid,
                    title=clean,
                    device_id=dev_id,
                    updated_at=updated_at,
                    source="session_archive_title_sync",
                )
                if res.get("saved"):
                    saved += 1
                    updated_blocks += int(res.get("updated_blocks") or 0)
        return {"ok": True, "received": len(raw_titles), "saved": saved, "updated_blocks": updated_blocks}
