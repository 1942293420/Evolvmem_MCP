"""Incremental PostgreSQL upload protocol and encrypted per-version tail staging."""
from __future__ import annotations

from dataclasses import dataclass
import hashlib
import io
import json
import logging
import os
from pathlib import Path
import re
import shutil
import tempfile

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

from evolvmem.codex_transcript import same_client_workspace
from evolvmem.history_pg.archive_native import ArchiveReadError, ArchiveSource, archive_path, data_directory, open_native_archive
from evolvmem.history_pg.archive_v3 import _fsync_dir, _private_dir, open_version
from evolvmem.lan_sharing import LanError
from evolvmem.stream_json import JsonReader, ValueProbe
from evolvmem.transcript_formats import ANTIGRAVITY_FORMAT, CODEX_FORMAT, DSH_FORMAT, adapter_name

CHUNK = 262144
_HASH = re.compile(r"[0-9a-f]{64}\Z")


@dataclass(frozen=True)
class Base:
    digest: str
    size: int


def declaration(args, sid, fmt, total, offset):
    if "archive_format" not in args:
        if "base_sha256" in args or "base_bytes" in args:
            raise LanError("invalid_archive_base")
        return None
    if args["archive_format"] != "evm3":
        raise LanError("unsupported_archive_format")
    enabled = {s.strip() for s in os.getenv("EVOLVMEM_V3_SESSIONS", "").split(",") if s.strip()}
    if "*" not in enabled and sid not in enabled:
        raise LanError("archive_format_not_enabled")
    if fmt not in (CODEX_FORMAT, DSH_FORMAT, ANTIGRAVITY_FORMAT):
        raise LanError("unsupported_source_format")
    digest, size = args.get("base_sha256"), args.get("base_bytes")
    if (not isinstance(digest, str) or type(size) is not int or size < 0 or size >= total
            or (not digest and size != 0) or (digest and (not _HASH.fullmatch(digest) or size == 0))):
        raise LanError("invalid_archive_base")
    if offset < size:
        raise LanError("invalid_chunk")
    if type(args.get("source_order")) is not int or not 1 <= args["source_order"] < 2**63:
        raise LanError("invalid_source_order")
    if not isinstance(args.get("project", ""), str) or len(args.get("project", "")) > 128 or total >= 2**63:
        raise LanError("invalid_arguments")
    return Base(digest, size)


def upload_spec():
    from evolvmem.lan_capture import capture_specs
    spec = capture_specs()["session_archive_upload"]
    schema = spec["inputSchema"]
    # Historically the PG host allows optional project/extract and extra keys.
    schema["required"] = [key for key in schema["required"] if key not in ("project", "extract")]
    schema["additionalProperties"] = True
    schema["properties"].update({
        "archive_format": {"type": "string", "enum": ["evm3"]},
        "base_sha256": {"type": "string", "pattern": "^(?:[0-9a-f]{64})?$"},
        "base_bytes": {"type": "integer", "minimum": 0},
    })
    spec["description"] += (" On enabled Codex and DSH sessions, send archive_format=evm3, source_order, "
        "base_sha256 and base_bytes. Offsets and total_bytes count native bytes. "
        "Send only the suffix after a committed base, or an empty base_sha256 and zero base_bytes.")
    return spec


def title_sync_spec():
    from evolvmem.lan_capture import capture_specs
    spec = capture_specs()["session_archive_title_sync"]
    schema = spec["inputSchema"]
    schema["required"] = [key for key in schema["required"] if key != "request_id"]
    schema["additionalProperties"] = True
    return spec


def _scope(*values):
    return json.dumps(values, ensure_ascii=False, separators=(",", ":")).encode("utf-8")


def _replace(path, data):
    fd, name = tempfile.mkstemp(prefix=".writing-", dir=path.parent)
    try:
        with os.fdopen(fd, "wb") as stream:
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(name, path)
        _fsync_dir(path.parent)
    finally:
        Path(name).unlink(missing_ok=True)


class StagingUnavailable(LanError):
    def __init__(self):
        super().__init__("upload_staging_unavailable")


class Tail:
    """PG received_bytes commits the readable end. A DB rollback may leave a
    speculative last part, which the next writer trims to the committed prefix.
    All mutations run under the existing PG device/session transaction lock.
    """
    def __init__(self, store, device, sid, sha, project, base):
        self.path = stage_path(store.root, device, sid, sha)
        self.context = _scope("PG capture v3", device, sid, sha, project, base.digest, base.size)
        self.cipher = AESGCM(store.staging_key())
        self.base_size = base.size
        self.final_bytes = b""
        self.final_offset = None
        self.store = store

    def prepare(self, resuming):
        marker = self.path / "binding"
        if resuming:
            if not marker.is_file() or marker.is_symlink() or marker.stat().st_size != 32:
                raise LanError("upload_metadata_conflict")
            if marker.read_bytes() != hashlib.sha256(self.context).digest():
                raise LanError("upload_metadata_conflict")
        else:
            _private_dir(self.path)
            _replace(marker, hashlib.sha256(self.context).digest())
            if (self.path / "restart").exists():
                (self.path / "restart").unlink()
                _fsync_dir(self.path)

    def mark_unavailable(self):
        # Retain the original signed context. A client can re-send bytes for
        # this binding, but cannot use missing material to change its base.
        _replace(self.path / "restart", b"")

    def resume_legacy(self, path, committed):
        """Adopt only the bytes acknowledged by the authenticated pre-upgrade PG row.

        The original shared staging name has no database namespace. Leave it in
        place for any other pre-upgrade library that could have the same identity.
        Publish the binding last so a crash can restart this bounded conversion.
        """
        if path.is_symlink() or path.parent.is_symlink() or not path.is_file():
            raise StagingUnavailable()
        _private_dir(self.path)
        try:
            old = path.open("rb")
        except FileNotFoundError:
            raise StagingUnavailable() from None
        with old:
            if os.fstat(old.fileno()).st_size < committed:
                raise StagingUnavailable()
            offset = 0
            while offset < committed:
                piece = old.read(min(CHUNK, committed - offset))
                if not piece:
                    raise StagingUnavailable()
                offset = self.accept(offset, piece, offset, committed + 1)
        _replace(self.path / "binding", hashlib.sha256(self.context).digest())

    def part(self, number, committed):
        path = self.path / f"{number:x}.part"
        try:
            if path.is_symlink() or not path.is_file() or not 28 <= path.stat().st_size <= CHUNK + 28:
                raise StagingUnavailable()
            data = path.read_bytes()
            raw = self.cipher.decrypt(data[:12], data[12:], self.context + number.to_bytes(8, "big"))
        except (InvalidTag, FileNotFoundError):
            raise StagingUnavailable() from None
        need = min(CHUNK, committed - number * CHUNK)
        if need < 0 or len(raw) < need:
            raise StagingUnavailable()
        return raw[:need]

    def covers(self, received):
        if (self.path / "restart").exists():
            return False
        size = received - self.base_size
        if size <= 0:
            return size == 0
        try:
            self.part((size - 1) // CHUNK, size)
        except StagingUnavailable:
            return False
        return True

    def accept(self, offset, chunk, received, total):
        pos = offset - self.base_size
        committed = received - self.base_size
        if pos < 0 or pos > committed or (pos < committed and pos + len(chunk) > committed):
            raise LanError("invalid_chunk")
        if pos == committed and offset + len(chunk) == total:
            # The final chunk is already bounded. No filesystem write precedes a rejected
            # single-request upload and a failed final transaction leaves its durable tail untouched.
            self.final_bytes = chunk
            self.final_offset = committed
            return total
        if pos == committed:
            self.store._space()
        incoming = memoryview(chunk)
        while incoming:
            number, inside = divmod(pos, CHUNK)
            count = min(len(incoming), CHUNK - inside)
            piece = incoming[:count]
            if offset < received:
                if self.part(number, committed)[inside:inside + count] != piece:
                    raise LanError("invalid_chunk")
            else:
                prefix = self.part(number, committed)[:inside] if inside else b""
                nonce = os.urandom(12)
                encrypted = self.cipher.encrypt(nonce, prefix + piece.tobytes(), self.context + number.to_bytes(8, "big"))
                _replace(self.path / f"{number:x}.part", nonce + encrypted)
            incoming = incoming[count:]
            pos += count
        return max(received, offset + len(chunk))

    def open(self, total):
        return io.BufferedReader(_TailReader(self, total - self.base_size), buffer_size=64 * 1024)


class _TailReader(io.RawIOBase):
    def __init__(self, stage, size):
        self.stage = stage
        self.size = size
        self.pos = 0
        self.number = -1
        self.data = b""

    def readable(self):
        return True

    def seekable(self):
        return True

    def tell(self):
        return self.pos

    def seek(self, offset, whence=0):
        if whence not in (0, 1, 2):
            raise ValueError("invalid seek origin")
        pos = (0, self.pos, self.size)[whence] + offset
        if pos < 0:
            raise ValueError("negative staging offset")
        self.pos = pos
        return pos

    def readinto(self, dest):
        if not len(dest) or self.pos >= self.size:
            return 0
        final = self.stage.final_offset
        if final is not None and self.pos >= final:
            count = min(len(dest), self.size - self.pos)
            start = self.pos - final
            memoryview(dest)[:count] = self.stage.final_bytes[start:start + count]
            self.pos += count
            return count
        number, inside = divmod(self.pos, CHUNK)
        if number != self.number:
            self.data = self.stage.part(number, self.size if final is None else final)
            self.number = number
        take = min(len(dest), len(self.data) - inside)
        memoryview(dest)[:take] = self.data[inside:inside + take]
        self.pos += take
        return take


def stage_path(namespace_root, device, sid, sha):
    key = hashlib.sha256(_scope(device, sid, sha)).hexdigest()
    return namespace_root / "staging" / key


def clear_committed_stage(path):
    if path is None:
        return
    # Path is derived from the authorized namespace and upload identity. A simultaneous
    # receipt replay may have already removed the same committed directory.
    try:
        shutil.rmtree(path)
        _fsync_dir(path.parent)
    except FileNotFoundError:
        pass
    except OSError as exc:
        logging.getLogger(__name__).warning("committed capture staging cleanup deferred (errno %s)", exc.errno)


def parent_record(conn, device, sid, base, project, fmt, library_owners, *, lock=True):
    if not base.digest:
        return None
    # All upload callers hold the matching session lock and row locks through commit.
    # Read-only inventory uses the identical selector in a repeatable-read snapshot.
    row_lock = " FOR SHARE OF u,a,s" if lock else ""
    row = conn.execute(
        "SELECT u.attribution_reason,u.project,u.backfill_status,u.backfill_result,"
        "a.id,a.project AS archive_project,a.payload_path,a.payload_sha256,s.manifest_sha256,"
        "s.content_sha256,s.logical_bytes "
        "FROM em_runtime.lan_session_uploads u "
        "JOIN em_runtime.session_archives a ON a.id=u.archive_id "
        "JOIN em_runtime.session_archive_storage s ON s.archive_id=a.id "
        "WHERE u.device_id=%s AND u.session_id=%s AND u.sha256=%s AND u.total_bytes=%s "
        "AND u.received_bytes=u.total_bytes AND u.source_format=%s AND u.declared_project=%s "
        "AND (a.device_id=u.device_id OR a.device_id='') AND a.adapter=%s AND a.state='available' "
        "AND a.external_session_id=%s" + row_lock,
        (device, sid, base.digest, base.size, fmt, project, adapter_name(fmt),
         hashlib.sha256(json.dumps([device, sid]).encode()).hexdigest() + ":" + base.digest),
    ).fetchone()
    if not row:
        raise LanError("archive_base_unavailable")
    effective = row["project"]
    archive_project = row["archive_project"]
    if archive_project == effective and (
            effective == project or (not effective and row["attribution_reason"] == "subagent_session")):
        return row
    # PG continuity backfill enriches only u.project. The immutable raw archive
    # still has a.project=''. Prove this exceptional split using the exact writer
    # receipt inside the authorized library; a matching directory name is insufficient.
    if (project or archive_project or not effective or row["attribution_reason"] == "subagent_session"
            or row["backfill_status"] != "completed"):
        raise LanError("archive_base_unavailable")
    try:
        result = json.loads(row["backfill_result"])
    except (ValueError, TypeError):
        raise LanError("archive_base_unavailable") from None
    if not isinstance(result, dict):
        raise LanError("archive_base_unavailable")
    context, workstream = result.get("context_id"), result.get("workstream_id")
    if type(context) is not int or context < 1 or not isinstance(workstream, str) or not workstream:
        raise LanError("archive_base_unavailable")
    expected = {"device_id": device, "session_id": sid, "sha256": base.digest,
                "project": effective, "context_id": context, "workstream_id": workstream}
    session_key = f"{device}:{sid}"
    proof = conn.execute(
        "SELECT 1 FROM em_runtime.cutover_write_journal j "
        "WHERE j.library_key=ANY(%s::text[]) AND j.actor_id=j.library_key "
        "AND j.op_type='continuity_backfill' AND j.target_table='em_runtime.lan_session_backfills' "
        "AND j.target_key=%s AND j.request_id=%s AND j.payload @> %s::jsonb "
        "AND EXISTS (SELECT 1 FROM em_runtime.context_project_registry p WHERE p.project=%s AND p.status='active') "
        "AND NOT EXISTS (SELECT 1 FROM em_runtime.cutover_write_journal manual "
        "WHERE manual.op_type='session_archive_assign' AND manual.target_table='em_runtime.lan_session_uploads' "
        "AND manual.target_key=%s) LIMIT 1",
        (library_owners, session_key, "backfill-" + base.digest[:16], json.dumps(expected), effective,
         f"{session_key}:{base.digest}"),
    ).fetchone()
    if not proof:
        raise LanError("archive_base_unavailable")
    return row


def file_sha(path):
    with path.open("rb") as stream:
        digest = hashlib.sha256()
        while piece := stream.read(256 * 1024):
            digest.update(piece)
    return digest.hexdigest()


def bind_source(record, cas_root, dbname, data_dir, *, replay=False):
    """Bind a registered locator and its physical/logical receipts to the authorized library."""
    if record is None:
        return
    roots = dict(cas_root=cas_root, namespace=dbname, data_dir=data_dir)
    source = ArchiveSource(record["id"], record["payload_path"], record["payload_sha256"],
                           record["manifest_sha256"], record["content_sha256"], record["logical_bytes"])
    registered_storage = bool(_HASH.fullmatch(source.manifest_sha256 or "") and _HASH.fullmatch(source.content_sha256 or "")
                              and type(source.logical_bytes) is int and source.logical_bytes > 0)
    if not replay and not registered_storage:
        raise LanError("archive_base_unavailable")
    try:
        path = archive_path(source, **roots)
        if path.suffix not in (".jsonl", ".evm3", ".bin", ".gz", ".gzip"):
            raise LanError("archive_base_unsupported")
        if path.suffix == ".bin":
            if path.parent != data_directory(data_dir) / "session_archives":
                raise LanError("archive_base_unavailable")
            if source.manifest_sha256 and source.sha256 != source.manifest_sha256 and not (replay and registered_storage):
                raise LanError("archive_base_unavailable")
        if path.suffix in (".gz", ".gzip"):
            with path.open("rb") as compressed:
                if compressed.read(2) != b"\x1f\x8b":
                    raise LanError("archive_base_unsupported")
        if (not replay and path.suffix != ".evm3"
                and source.sha256 not in (source.manifest_sha256, source.content_sha256)):
            raise LanError("archive_base_unavailable")
    except (ArchiveReadError, OSError):
        raise LanError("archive_base_unavailable") from None
    record["source"], record["roots"], record["path"] = source, roots, path


def validate_registered_native(stream, sid, size, fmt=CODEX_FORMAT):
    if stream.seek(0, os.SEEK_END) != size:
        raise LanError("archive_base_unavailable")
    stream.seek(0)
    if fmt == DSH_FORMAT:
        from evolvmem.history_pg import capture_dsh
        capture_dsh.validate(stream, sid)
        stream.seek(0)
        return
    if fmt == ANTIGRAVITY_FORMAT:
        try:
            _validate_antigravity(stream, sid, require_lf=True, allow_bom=True)
        except LanError:
            raise LanError("archive_base_unavailable") from None
        stream.seek(0)
        return
    seen_meta = False
    for row in _fields(stream, require_lf=True, allow_bom=True):
        if row.get("type") == "session_meta" and not seen_meta:
            payload = row.get("payload")
            if not isinstance(payload, dict) or payload.get("id") != sid:
                raise LanError("archive_base_unavailable")
            seen_meta = True
    if not seen_meta:
        raise LanError("archive_base_unsupported")
    stream.seek(0)


def base_path(store, base, record, sid, fmt=CODEX_FORMAT):
    if record is None:
        return None
    path = record["path"]
    if path == store.path(base.digest):
        if record["logical_bytes"] != base.size or file_sha(path) != record["manifest_sha256"]:
            raise LanError("archive_base_unavailable")
        return path
    # A physical migration may retain an encrypted envelope's historical payload
    # digest. Open its registered representation and independently validate the
    # exact native bytes against the immutable, device/session-bound upload row.
    try:
        with open_native_archive(record["source"], session_id=sid, expected_native_sha=base.digest, **record["roots"]) as stream:
            validate_registered_native(stream, sid, base.size, fmt)
            return store.write_version(stream, sha256=base.digest, logical_bytes=base.size)
    except LanError:
        raise
    except (OSError, ValueError, InvalidTag):
        raise LanError("archive_base_unavailable") from None


_ANTIGRAVITY_SELECTOR = {
    "type": True,
    "version": True,
    "id": True,
    "cwd": True,
    "workspace_paths": [True],
    "parent_conversation_id": True,
    "nesting_depth": True,
    "app_data_dir": True,
}


def _fields(stream, *, require_lf, allow_bom=False, selector=None):
    # JsonReader validates oversized inline image and tool strings in blocks while
    # retaining only attribution fields. It tracks LF rather than Unicode separators.
    if selector is None:
        selector = {"type": True, "payload": {"id": True, "cwd": True, "parent_thread_id": True,
                                              "source": {"subagent": ValueProbe()}}}
    text = io.TextIOWrapper(stream, encoding="utf-8-sig" if allow_bom else "utf-8", newline="")
    reader = JsonReader(text)
    def padding(previous_line):
        reader.white()
        while reader.line > previous_line and reader.peek().isspace():
            # The native Codex parser ignores whitespace-only physical lines
            # using str.strip(). JSON around a nonblank record remains strict.
            while (char := reader.peek()) and char != "\n":
                if not char.isspace():
                    raise LanError("invalid_transcript")
                reader.take()
            reader.white()
    try:
        previous_line = 0
        padding(previous_line)
        while reader.peek():
            start = reader.line
            if previous_line == start or reader.peek() != "{":
                raise LanError("invalid_transcript")
            reader.retained = 0
            row = reader.value(selector)
            if reader.line != start:
                raise LanError("invalid_transcript")
            previous_line = start
            yield row
            padding(previous_line)
        if require_lf and (reader.column or reader.line == 1):
            raise LanError("invalid_transcript")
    except (ValueError, UnicodeError, RecursionError) as exc:
        if isinstance(exc, LanError):
            raise
        raise LanError("invalid_transcript") from None
    finally:
        text.detach()


def _attribution(tail, total, sid, parent, parent_reason):
    first_cwd, seen_meta = "", False
    mixed, subagent = parent_reason == "mixed_workspace", parent_reason == "subagent_session"

    def visit(rows, *, prefix):
        nonlocal first_cwd, seen_meta, mixed, subagent
        for row in rows:
            kind, payload = row.get("type"), row.get("payload")
            if kind == "session_meta" and not seen_meta:
                if not isinstance(payload, dict) or payload.get("id") != sid:
                    raise LanError("session_id_mismatch")
                seen_meta = True
            if not isinstance(payload, dict):
                continue
            if kind == "session_meta":
                source = payload.get("source")
                subagent |= bool(payload.get("parent_thread_id")) or isinstance(source, dict) and "subagent" in source
            cwd = payload.get("cwd")
            if kind in ("turn_context", "session_meta") and isinstance(cwd, str) and cwd:
                if not first_cwd:
                    first_cwd = cwd
                elif not same_client_workspace(first_cwd, cwd):
                    mixed = True
            # The earlier committed native parser already classified the entire
            # parent. Only the first workspace and the leading identity are needed.
            if prefix and seen_meta and first_cwd:
                return

    if parent is not None:
        with open_version(parent, parent.stem) as stream:
            visit(_fields(stream, require_lf=False, allow_bom=True), prefix=True)
    with tail.open(total) as stream:
        visit(_fields(stream, require_lf=True), prefix=False)
    if not seen_meta:
        raise LanError("session_id_mismatch")
    if subagent:
        return "subagent_session"
    if not first_cwd or not same_client_workspace(first_cwd, first_cwd):
        return "workspace_unknown"
    return "mixed_workspace" if mixed else ""


def prefix_matches(stream, base):
    digest = hashlib.sha256()
    remaining = base.size
    while remaining:
        chunk = stream.read(min(CHUNK, remaining))
        if not chunk:
            return False
        digest.update(chunk)
        remaining -= len(chunk)
    return digest.hexdigest() == base.digest


def _validate_antigravity(stream, sid, *, parent=None, require_lf=True, allow_bom=False):
    from evolvmem.antigravity_transcript import (
        validate_event_row,
        validate_header,
        workspace_details as agy_workspace_details,
    )
    if parent is not None:
        header = next(_fields(parent, require_lf=False, allow_bom=True, selector=_ANTIGRAVITY_SELECTOR), None)
        validate_header(header, sid)
        reason = agy_workspace_details([header])["attribution_reason"]
        for row in _fields(stream, require_lf=require_lf, allow_bom=allow_bom, selector=_ANTIGRAVITY_SELECTOR):
            validate_event_row(row)
        return reason
    rows = _fields(stream, require_lf=require_lf, allow_bom=allow_bom, selector=_ANTIGRAVITY_SELECTOR)
    header = next(rows, None)
    validate_header(header, sid)
    reason = agy_workspace_details([header])["attribution_reason"]
    for row in rows:
        validate_event_row(row)
    return reason


def finish(store, tail, total, sha, sid, base, parent_info, *, fmt=CODEX_FORMAT, full_prefix=None):
    parent = base_path(store, base, parent_info, sid, fmt)
    if fmt == DSH_FORMAT:
        from evolvmem.history_pg import capture_dsh
        with tail.open(total) as source:
            if parent is None:
                reason = capture_dsh.validate(source, sid)
            else:
                with open_version(parent, base.digest) as prefix:
                    reason = capture_dsh.validate(source, sid, prefix)
    elif fmt == ANTIGRAVITY_FORMAT:
        with tail.open(total) as source:
            if parent is None:
                reason = _validate_antigravity(source, sid)
            else:
                with open_version(parent, base.digest) as prefix:
                    reason = _validate_antigravity(source, sid, parent=prefix)
    else:
        reason = _attribution(tail, total, sid, parent, parent_info["attribution_reason"] if parent_info else "")
    with tail.open(total) as stream:
        if full_prefix is not None:
            candidate, registered = full_prefix
            # The caller verified this entire incoming prefix. A full upload
            # can still recover independently if its optional predecessor is lost.
            try:
                parent = base_path(store, candidate, registered, sid, fmt)
            except (LanError, ValueError, OSError, InvalidTag):
                parent = None
            if parent is not None:
                stream.seek(candidate.size)
        try:
            path = store.write_version(stream, sha256=sha, logical_bytes=total, base=parent)
        except StagingUnavailable:
            raise
        except ValueError as exc:
            if str(exc) == "archive length or SHA-256 mismatch":
                raise LanError("transcript_hash_mismatch") from None
            raise LanError("archive_payload_unavailable") from None
        except (InvalidTag, OSError):
            raise LanError("archive_payload_unavailable") from None
    return path, file_sha(path), reason


def check_range(record, sid, sha, offset, chunk, total, base):
    try:
        with open_native_archive(record["source"], session_id=sid, expected_native_sha=sha, **record["roots"]) as stream:
            if stream.seek(0, os.SEEK_END) != total:
                raise LanError("archive_payload_unavailable")
            if base is not None and base.size:
                stream.seek(0)
                if not prefix_matches(stream, base):
                    raise LanError("archive_base_unavailable")
            stream.seek(offset)
            if stream.read(len(chunk)) != chunk:
                raise LanError("invalid_chunk")
    except LanError:
        raise
    except (OSError, ValueError, InvalidTag):
        raise LanError("archive_payload_unavailable") from None

