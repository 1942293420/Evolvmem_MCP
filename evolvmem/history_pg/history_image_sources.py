"""Read verified native user images from the two managed archive layouts.

Only a requested, authorized snapshot is indexed. Plain immutable CAS needs only
line offsets; short authenticated archives use private, process-lifetime files.
"""
from __future__ import annotations

from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime
from functools import lru_cache
import hashlib
import json
import os
from pathlib import Path
import shutil
import tempfile
import threading

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

from evolvmem.archive_storage import MAGIC, _MANIFEST_AAD
from evolvmem.archive_streaming_clean import (
    MAX_LOGICAL_BYTES, MAX_MANIFEST_BYTES, _decompress, authenticated_spool,
)
from evolvmem.config import Config
from evolvmem.history_pg.codex_history import CodexThreadHistory
from evolvmem.history_pg.history_images import (
    ImageUnavailable, MAX_IMAGES, SHA256, decode_image, image_slots,
)
from evolvmem.stream_json import JsonReader, StringSink


MAX_LINE_BYTES = 96 * 1024**2
MAX_RETAINED_BYTES = 256 * 1024**2
MAX_IMAGE_ROWS = 8192
_LOCKS = (threading.Lock(), threading.Lock())


@dataclass(frozen=True)
class ArchiveSource:
    id: int
    path: str
    sha256: str
    manifest_sha256: str
    content_sha256: str
    logical_bytes: int | None


def confined_file(root, target):
    """Reject traversal and symlinks, including every directory below the trusted root."""
    root = Path(root).expanduser().resolve()
    path = Path(target)
    candidate = path if path.is_absolute() else root / path
    if '..' in path.parts or not candidate.is_relative_to(root):
        raise ImageUnavailable()
    current = root
    for part in candidate.relative_to(root).parts:
        current /= part
        if current.is_symlink():
            raise ImageUnavailable()
    if not current.is_file() or not current.resolve().is_relative_to(root):
        raise ImageUnavailable()
    return current


def _source_path(source, data_dir, cas_root):
    if not SHA256.fullmatch(source.sha256 or ''):
        raise ImageUnavailable()
    path = Path(source.path)
    if path.suffix == '.jsonl':
        target = confined_file(cas_root, path)
        sha = source.sha256
        if target.relative_to(cas_root).parts != (sha[:2], sha[2:4], sha + '.jsonl'):
            raise ImageUnavailable()
    elif path.suffix == '.bin':
        target = confined_file(data_dir, path)
        if (target.parent != data_dir / 'session_archives' or not SHA256.fullmatch(target.stem)
                or target.stem not in (source.sha256, source.manifest_sha256, source.content_sha256)):
            raise ImageUnavailable()
    else:
        raise ImageUnavailable()
    return target


def _private_root(logical_bytes):
    # mkdtemp creates a private 0700 subdirectory. Limit small-envelope use of
    # system temp, which can be a RAM filesystem on the production host.
    if type(logical_bytes) is int and 0 <= logical_bytes <= 32 * 1024**2:
        return Path(tempfile.gettempdir())
    root = Path.home() / '.cache' / 'evolvmem' / 'history-images'
    try:
        root.mkdir(mode=0o700, parents=True, exist_ok=True)
    except OSError:
        raise ImageUnavailable('history_image_storage_unavailable', 503) from None
    if root.is_symlink() or (os.name != 'nt' and root.stat().st_mode & 0o077):
        raise ImageUnavailable('history_image_storage_unavailable', 503)
    return root


@contextmanager
def _encrypted_native(source, target, data_dir, session_id, temp_root):
    config = Config(data_dir=data_dir, apply_environment=False)
    key_file = confined_file(data_dir, 'archive.key')
    if key_file.stat().st_size != 32 or (data_dir / 'session_chunks').is_symlink():
        raise ImageUnavailable()
    if target.stat().st_size > MAX_MANIFEST_BYTES:
        raise ImageUnavailable('history_image_archive_too_large', 413)
    with tempfile.TemporaryDirectory(dir=temp_root) as tmp:
        payload, transcript = Path(tmp) / 'payload', Path(tmp) / 'transcript'
        payload.touch(mode=0o600)
        transcript.touch(mode=0o600)
        blob = target.read_bytes()
        disk_sha = hashlib.sha256(blob).hexdigest()
        if source.manifest_sha256 and disk_sha != source.manifest_sha256:
            raise ImageUnavailable()
        if blob.startswith(MAGIC):
            physical = dict(manifest_sha256=disk_sha, content_sha256=source.content_sha256,
                            logical_bytes=source.logical_bytes)
            if not source.content_sha256 or source.logical_bytes is None:
                # Pre-storage-table manifests carry the same authenticated logical receipt.
                encoded = blob[len(MAGIC):]
                decrypted = AESGCM(key_file.read_bytes()).decrypt(encoded[:12], encoded[12:], _MANIFEST_AAD)
                manifest = json.loads(_decompress(decrypted, MAX_MANIFEST_BYTES))
                if source.sha256 not in (disk_sha, manifest.get('sha256')):
                    raise ImageUnavailable()
                physical.update(content_sha256=manifest['sha256'], logical_bytes=manifest['size'])
            size = physical['logical_bytes']
            if type(size) is not int or not 0 <= size <= MAX_LOGICAL_BYTES:
                raise ImageUnavailable('history_image_archive_too_large', 413)
            if shutil.disk_usage(temp_root).free < 2 * size + 64 * 1024**2:
                raise ImageUnavailable('history_image_storage_unavailable', 503)
            authenticated_spool(config, {'payload_path':str(target.relative_to(data_dir))}, physical, payload)
        else:
            # Older short archives are one AES-GCM ciphertext. Never decrypt an unbounded blob.
            plain = AESGCM(key_file.read_bytes()).decrypt(blob[:12], blob[12:], None)
            plain_sha = hashlib.sha256(plain).hexdigest()
            if source.sha256 not in (disk_sha, plain_sha) or (source.content_sha256 and source.content_sha256 != plain_sha):
                raise ImageUnavailable()
            payload.write_bytes(plain)
        with payload.open('r', encoding='utf-8', newline='') as reader, transcript.open('w', encoding='utf-8', newline='') as writer:
            stream = JsonReader(reader)
            outer = stream.value({'type':True, 'session_id':True, 'source':{'session_id':True}, 'transcript':StringSink(writer)})
            if not isinstance(outer, dict):
                raise ImageUnavailable()
            if isinstance(outer.get('transcript'), StringSink):
                stream.finish()
                source_meta = outer.get('source') or {}
                envelope_ids = [outer.get('session_id'), source_meta.get('session_id') if isinstance(source_meta, dict) else None]
                if any(value and value != session_id for value in envelope_ids):
                    raise ImageUnavailable()
                native = transcript
            elif outer.get('type') == 'session_meta':
                native = payload
            else:
                raise ImageUnavailable()
        with native.open('rb') as stream:
            yield stream


def _native_parts(row):
    payload = row.get('payload')
    if not isinstance(payload, dict) or payload.get('channel') in ('analysis', 'summary'):
        return None
    if (row.get('type') == 'response_item' and payload.get('type') == 'message'
            and payload.get('role') == 'user' and payload.get('recipient') in ('all', None, '')):
        parts = payload.get('content')
        if isinstance(parts, list):
            content = '\n'.join(p['text'] for p in parts if isinstance(p, dict) and
                                p.get('type') in ('input_text', 'output_text', 'text') and isinstance(p.get('text'), str))
            return content, parts
    if row.get('type') == 'event_msg' and payload.get('type') == 'user_message':
        content = payload.get('message') or ''
        if isinstance(content, str) and isinstance(payload.get('images'), list):
            return content, [{'type':'text','text':content}] + [
                {'type':'input_image','image_url':value} for value in payload['images'][:MAX_IMAGES]]
    return None


def _same_time(a, b):
    if a == b:
        return True
    try:
        return datetime.fromisoformat(a.replace('Z', '+00:00')) == datetime.fromisoformat(b.replace('Z', '+00:00'))
    except (AttributeError, ValueError):
        return False


def _build_index(stream, session_id, temp_root=None, expected_sha=''):
    from collections import defaultdict
    rows = defaultdict(list)
    retained = tempfile.TemporaryFile(dir=temp_root) if temp_root is not None else None
    history = CodexThreadHistory(session_id)
    digest, total, row_count, line = hashlib.sha256(), 0, 0, 0
    try:
        while raw := stream.readline(MAX_LINE_BYTES + 1):
            line += 1
            total += len(raw)
            if total > MAX_LOGICAL_BYTES or len(raw) > MAX_LINE_BYTES:
                raise ImageUnavailable('history_image_archive_too_large', 413)
            digest.update(raw)
            if not any(marker in raw for marker in (b'"session_meta"', b'"thread_settings_applied"', b'"input_image"', b'"user_message"')):
                continue
            row = json.loads(raw)
            if not history.observe(row) or not (own := _native_parts(row)):
                continue
            content, parts = own
            slots = image_slots(parts)
            if not any(isinstance(value, str) and value[:5].lower() == 'data:' for _name, value in slots):
                continue
            row_count += 1
            if row_count > MAX_IMAGE_ROWS:
                raise ImageUnavailable('history_image_archive_too_large', 413)
            if retained is None:
                # Plain archives stay in their managed CAS. Verify this exact
                # slice when it is read again, even if a file was replaced.
                locations = (total - len(raw), len(raw), hashlib.sha256(raw).digest())
            else:
                locations = []
                for _name, value in slots[:MAX_IMAGES]:
                    status, mime, image = decode_image(value)
                    position = retained.tell()
                    if position + len(image) > MAX_RETAINED_BYTES:
                        status, image = 'too_large', b''
                    retained.write(image)
                    locations.append((status, mime, hashlib.sha256(image).hexdigest(), position, len(image)))
            key = hashlib.sha256(content.encode()).hexdigest()
            stamp = row.get('timestamp') or row['payload'].get('timestamp') or ''
            rows[key].append((line, stamp, locations))
        if expected_sha and digest.hexdigest() != expected_sha:
            raise ImageUnavailable()
        meta = history.metadata()
        if meta['native_session_id'] != session_id or meta['reason'] in ('session_mismatch', 'subagent_session'):
            raise ImageUnavailable()
        if retained is not None:
            retained.flush()
        return rows, retained
    except BaseException:
        if retained is not None:
            retained.close()
        raise


@lru_cache(maxsize=4)
def _cached_index(source, target, data_dir, session_id, namespace, stamp):
    # namespace and file identity are part of the cache key. No shared digest-based ACL.
    if target.suffix == '.jsonl':
        if stamp[1] > MAX_LOGICAL_BYTES:
            raise ImageUnavailable('history_image_archive_too_large', 413)
        if (source.logical_bytes not in (None, stamp[1])
                or source.manifest_sha256 not in ('', source.sha256) or source.content_sha256 not in ('', source.sha256)):
            raise ImageUnavailable()
        with target.open('rb') as stream:
            return _build_index(stream, session_id, expected_sha=source.sha256)
    temp_root = _private_root(source.logical_bytes)
    with _encrypted_native(source, target, data_dir, session_id, temp_root) as stream:
        return _build_index(stream, session_id, temp_root)


def archive_image(*, source, data_dir, cas_root, namespace, session_id, content, recorded_at, index, descriptor):
    try:
        data_dir, cas_root = Path(data_dir).expanduser().resolve(), Path(cas_root).expanduser().resolve()
        target = _source_path(source, data_dir, cas_root)
        stat = target.stat()
        stamp = (stat.st_ino, stat.st_size, stat.st_mtime_ns, stat.st_ctime_ns)
        # Single flight per source and at most two large archive reads at once.
        with _LOCKS[hash((namespace, source.id)) % len(_LOCKS)]:
            rows, retained = _cached_index(source, target, data_dir, session_id, namespace, stamp)
            key = hashlib.sha256(content.encode()).hexdigest()
            source_line = descriptor.get('source_line') or 0
            # An event_msg mirror can have a slightly earlier timestamp. A
            # stored native line plus the exact validated image digest pins it.
            anchored = type(source_line) is int and source_line > 0 and bool(descriptor.get('sha256'))
            candidates = [locations for line, ts, locations in rows.get(key, ())
                          if (not anchored or line == source_line) and (anchored or not ts or not recorded_at or _same_time(ts, recorded_at))]
            if len(candidates) != 1 or index < 0:
                raise ImageUnavailable()
            if retained is None:
                offset, size, line_sha = candidates[0]
                with target.open('rb') as stream:
                    stream.seek(offset)
                    raw = stream.read(size)
                if len(raw) != size or hashlib.sha256(raw).digest() != line_sha:
                    raise ImageUnavailable()
                slots = image_slots(_native_parts(json.loads(raw))[1])
                if index >= len(slots):
                    raise ImageUnavailable()
                status, mime, data = decode_image(slots[index][1])
                sha = hashlib.sha256(data).hexdigest()
            else:
                if index >= len(candidates[0]):
                    raise ImageUnavailable()
                status, mime, sha, offset, size = candidates[0][index]
                retained.seek(offset)
                data = retained.read(size)
                if len(data) != size or hashlib.sha256(data).hexdigest() != sha:
                    raise ImageUnavailable()
            if status == 'too_large':
                raise ImageUnavailable('history_image_too_large', 413)
            if status != 'recovered' or descriptor.get('sha256', sha) != sha:
                raise ImageUnavailable()
            return mime, data
    except ImageUnavailable:
        raise
    except (OSError, ValueError, TypeError, KeyError, InvalidTag, RecursionError):
        raise ImageUnavailable() from None
