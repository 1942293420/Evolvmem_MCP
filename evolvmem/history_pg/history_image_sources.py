"""Serve a bound historical image using verified native byte positions."""
from __future__ import annotations

from datetime import datetime
from functools import lru_cache
import hashlib
from pathlib import Path
import threading

from cryptography.exceptions import InvalidTag
from evolvmem.history_pg.archive_native import ArchiveReadError, ArchiveSource, archive_path, open_native_archive
from evolvmem.history_pg.native_projection import METADATA, ImageReceipt, image_receipt, iter_records
from evolvmem.history_pg.codex_history import CodexThreadHistory
from evolvmem.history_pg.history_images import (
    ImageUnavailable, MAX_IMAGES, SHA256, image_slots,
)


MAX_IMAGE_ROWS = 8192
_LOCKS = (threading.Lock(), threading.Lock())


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


def _source_path(source, data_dir, cas_root, namespace):
    target = archive_path(source, cas_root=cas_root, data_dir=data_dir, namespace=namespace)
    if target.suffix == '.evm3':
        return target
    # Public images retain their narrower historical allowlist, in addition to the
    # library's archive binding. Only registered managed CAS/bin objects qualify.
    sha = source.sha256
    if target.parent == data_dir / 'session_archives':
        if (target.suffix != '.bin' or not SHA256.fullmatch(target.stem)
                or target.stem not in (sha, source.manifest_sha256, source.content_sha256)):
            raise ImageUnavailable()
    else:
        allowed = set()
        for digest in (sha, source.content_sha256, source.manifest_sha256):
            if digest:
                for suffix in ('.jsonl', '.jsonl.gz', '.gz'):
                    allowed.add((digest[:2], digest[2:4], digest + suffix))
                    allowed.add((digest[:2], digest + suffix))
        if target.relative_to(cas_root).parts not in allowed:
            raise ImageUnavailable()
    return target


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


@lru_cache(maxsize=8)
def _cached_index(source, data_dir, cas_root, session_id, namespace, stamp):
    from collections import defaultdict
    rows = defaultdict(list)
    history = CodexThreadHistory(session_id)
    count = 0
    with open_native_archive(source, data_dir=data_dir, cas_root=cas_root,
                             session_id=session_id, namespace=namespace) as stream:
        for line, offset, length, row in iter_records(stream):
            if not history.observe(row) or not (own := _native_parts(row)):
                continue
            content, parts = own
            slots = image_slots(parts)
            if not any(isinstance(value, ImageReceipt) and value.status != 'missing'
                       or isinstance(value, str) and value[:5].lower() == 'data:' for _, value in slots):
                continue
            count += 1
            if count > MAX_IMAGE_ROWS:
                raise ImageUnavailable('history_image_archive_too_large', 413)
            key = hashlib.sha256(content.encode()).hexdigest()
            stamp = row.get('timestamp') or row['payload'].get('timestamp') or ''
            rows[key].append((line, stamp, offset, length))
    meta = history.metadata()
    if meta['native_session_id'] != session_id or meta['reason'] in ('session_mismatch', 'subagent_session'):
        raise ImageUnavailable()
    return rows


def _row_image(stream, offset, length, content, index, expected):
    stream.seek(offset)
    record = next(iter_records(stream, only_one=True), None)
    if record is None or record[2] != length:
        raise ImageUnavailable()
    own = _native_parts(record[3])
    if not own or own[0] != content:
        raise ImageUnavailable()
    slots = image_slots(own[1])
    if not 0 <= index < len(slots):
        raise ImageUnavailable()
    value = slots[index][1]
    if isinstance(value, ImageReceipt) and value.status == 'recovered':
        stream.seek(offset)
        _, _, _, row = next(iter_records(stream, only_one=True, keep_image=value.sequence))
        value = image_slots(_native_parts(row)[1])[index][1]
    receipt = image_receipt(value)
    if receipt.status == 'too_large':
        raise ImageUnavailable('history_image_too_large', 413)
    if (receipt.status != 'recovered' or (expected and expected != receipt.sha)
            or hashlib.sha256(receipt.data).hexdigest() != receipt.sha):
        raise ImageUnavailable()
    return receipt.mime, receipt.data


def archive_image(*, source, data_dir, cas_root, namespace, session_id, content, recorded_at, index, descriptor):
    try:
        data_dir, cas_root = Path(data_dir).expanduser().resolve(), Path(cas_root).expanduser().resolve()
        target = _source_path(source, data_dir, cas_root, namespace)
        stat = target.stat()
        stamp = (stat.st_ino, stat.st_size, stat.st_mtime_ns, stat.st_ctime_ns)
        digest, source_line = descriptor.get('sha256'), descriptor.get('source_line') or 0
        offset, length = descriptor.get('source_offset'), descriptor.get('source_bytes')
        pinned = descriptor.get('source_sha')
        with _LOCKS[hash((namespace, source.id)) % len(_LOCKS)]:
            with open_native_archive(source, data_dir=data_dir, cas_root=cas_root,
                                     session_id=session_id, namespace=namespace) as stream:
                if (digest and source_line > 0 and pinned and pinned == (source.content_sha256 or source.sha256)
                        and type(offset) is int and offset >= 0 and type(length) is int and length > 0):
                    # Only the materializer creates this position after checking the
                    # native fork boundary. Pin it to the exact snapshot, never another head.
                    header = next(iter_records(stream, METADATA, only_one=True), None)
                    history = CodexThreadHistory(session_id)
                    if header and history.observe(header[3]) and history.session_id == session_id:
                        return _row_image(stream, offset, length, content, index, digest)
                rows = _cached_index(source, data_dir, cas_root, session_id, namespace, stamp)
                anchored = type(source_line) is int and source_line > 0 and bool(digest)
                candidates = [(at, size) for line, ts, at, size in rows.get(hashlib.sha256(content.encode()).hexdigest(), ())
                              if (not anchored or line == source_line) and (anchored or not ts or not recorded_at or _same_time(ts, recorded_at))]
                if len(candidates) != 1:
                    raise ImageUnavailable()
                return _row_image(stream, *candidates[0], content, index, digest)
    except ImageUnavailable:
        raise
    except (OSError, ValueError, TypeError, KeyError, InvalidTag, RecursionError, StopIteration):
        raise ImageUnavailable() from None
