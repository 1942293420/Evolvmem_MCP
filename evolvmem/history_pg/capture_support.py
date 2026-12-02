"""Support mixin for PgCaptureStore archive verification, journal, status, assign, retry, and title sync."""
from __future__ import annotations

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


class _PgCaptureSupportMixin:
    """Provides path safety, receipts, status, manual assignment, retry, and title sync for PgCaptureStore."""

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

    def _build_status(
        self, conn: psycopg.Connection, dev_id: str, sess_id: str, handoff: Any = None, *, sha256: str = "",
    ) -> dict[str, Any]:
        head = conn.execute("SELECT * FROM em_runtime.lan_session_heads WHERE device_id=%s AND session_id=%s", (dev_id, sess_id)).fetchone()
        row = None
        if sha256:
            row = conn.execute(
                "SELECT * FROM em_runtime.lan_session_uploads WHERE device_id=%s AND session_id=%s AND sha256=%s",
                (dev_id, sess_id, sha256),
            ).fetchone()
        else:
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
        raw_sha = args.get("sha256")
        lookup_sha = ""
        if raw_sha is not None:
            if not isinstance(raw_sha, str) or not _SHA256_RE.fullmatch(raw_sha.strip().lower()):
                raise LanError("invalid_transcript_hash")
            lookup_sha = raw_sha.strip().lower()
        dbname = self.config.resolve_user_history_db(user_id)
        with self.pool.connection(dbname, role_kind="reader", statement_timeout_ms=statement_timeout_ms) as conn:
            conn.row_factory = dict_row
            return self._build_status(conn, dev_id, sess_id, handoff, sha256=lookup_sha)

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
