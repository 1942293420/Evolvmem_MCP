"""Open a database-authorized archive and its exact embedded/native transcript.

The archive row is resolved by the caller in the authorized database. Format
selection and SHA receipts never rely on client paths or a guessed key.
"""
from __future__ import annotations

from contextlib import contextmanager, ExitStack
from dataclasses import dataclass
import gzip
import hashlib
import io
import json
import os
from pathlib import Path
import re
import tempfile

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

from evolvmem.archive_storage import MAGIC, _MANIFEST_AAD
from evolvmem.archive_streaming_clean import (
    MAX_LOGICAL_BYTES, MAX_MANIFEST_BYTES, _decompress, authenticated_spool,
)
from evolvmem.config import Config
from evolvmem.stream_json import JsonReader, StringSink


BLOCK = 1024 * 1024
HEX = re.compile(r'[0-9a-f]{64}\Z')


class ArchiveReadError(ValueError):
    def __init__(self, reason):
        super().__init__(reason)
        self.reason = reason


@dataclass(frozen=True)
class ArchiveSource:
    id: int
    path: str
    sha256: str
    manifest_sha256: str = ''
    content_sha256: str = ''
    logical_bytes: int | None = None


def data_directory(value=None):
    return Path(value or os.environ.get('EVOLVMEM_DATA_DIR') or '~/.claude/evolvmem').expanduser().resolve()


def _confined(root, target):
    candidate = target if target.is_absolute() else root / target
    if '..' in candidate.parts or not candidate.is_relative_to(root):
        raise ArchiveReadError('invalid_archive_path')
    current = root
    for part in candidate.relative_to(root).parts:
        current /= part
        if current.is_symlink():
            raise ArchiveReadError('invalid_archive_path')
    if not current.is_file():
        raise ArchiveReadError('missing_cas_payload')
    return current


def archive_path(source, *, cas_root, namespace, data_dir=None):
    cas, data = Path(cas_root).expanduser().resolve(), data_directory(data_dir)
    if not HEX.fullmatch(source.sha256 or '') or not source.path:
        raise ArchiveReadError('invalid_archive_identity')
    for sha in (source.manifest_sha256, source.content_sha256):
        if sha and not HEX.fullmatch(sha):
            raise ArchiveReadError('invalid_archive_identity')
    if source.logical_bytes is not None and (type(source.logical_bytes) is not int or source.logical_bytes < 0):
        raise ArchiveReadError('invalid_archive_size')
    path = Path(source.path)
    if path.suffix == '.evm3':
        if not namespace:
            raise ArchiveReadError('invalid_archive_namespace')
        sha = source.content_sha256 or source.sha256
        expected = cas / 'v3' / hashlib.sha256(namespace.encode()).hexdigest() / 'manifests' / sha[:2] / (sha + '.evm3')
        if (path if path.is_absolute() else cas / path) != expected:
            raise ArchiveReadError('invalid_archive_namespace')
        return _confined(cas, expected)
    if (path.is_absolute() and path.is_relative_to(data / 'session_archives')
            or not path.is_absolute() and path.parts[:1] == ('session_archives',)):
        return _confined(data, path)
    return _confined(cas, path)


def _copy_digest(source, out=None, *, limit=None):
    count, digest = 0, hashlib.sha256()
    while block := source.read(BLOCK):
        count += len(block)
        if limit is not None and count > limit:
            raise ArchiveReadError('archive_size_mismatch')
        digest.update(block)
        if out is not None:
            out.write(block)
    return digest.hexdigest(), count


def _tmp_root(size):
    if size is not None and size <= 16 * BLOCK:
        return None
    directory = Path.home() / '.cache' / 'evolvmem' / 'archive-read'
    directory.mkdir(mode=0o700, parents=True, exist_ok=True)
    if directory.is_symlink() or (os.name != 'nt' and directory.stat().st_mode & 0o077):
        raise ArchiveReadError('archive_storage_unavailable')
    return directory


def _verify_receipt(source, disk_sha, content_sha, size, *, native_deferred=False):
    if source.manifest_sha256 and source.manifest_sha256 != disk_sha:
        raise ArchiveReadError('archive_manifest_mismatch')
    if source.content_sha256 and source.content_sha256 != content_sha:
        raise ArchiveReadError('archive_hash_mismatch')
    if source.logical_bytes is not None and size != source.logical_bytes:
        raise ArchiveReadError('archive_size_mismatch')
    if (not source.content_sha256 and source.sha256 not in (disk_sha, content_sha)
            and not native_deferred):
        raise ArchiveReadError('archive_hash_mismatch')


def _legacy_key(data_dir):
    key_file = _confined(data_dir, Path('archive.key'))
    if key_file.stat().st_size != 32:
        raise ArchiveReadError('invalid_archive_key')
    return key_file.read_bytes()


def _open_logical(stack, source, *, cas_root, namespace, data_dir, expected_native_sha):
    target = archive_path(source, cas_root=cas_root, namespace=namespace, data_dir=data_dir)
    if target.suffix == '.evm3':
        from evolvmem.history_pg.archive_v3 import open_version
        if source.manifest_sha256:
            with target.open('rb') as manifest:
                if _copy_digest(manifest)[0] != source.manifest_sha256:
                    raise ArchiveReadError('archive_manifest_mismatch')
        logical_sha = source.content_sha256 or source.sha256
        stream = stack.enter_context(open_version(target, logical_sha))
        length = stream.seek(0, 2)
        stream.seek(0)
        if source.logical_bytes is not None and source.logical_bytes != length:
            raise ArchiveReadError('archive_size_mismatch')
        return stream, logical_sha, length

    disk = stack.enter_context(target.open('rb'))
    disk_size = os.fstat(disk.fileno()).st_size
    prefix = disk.read(len(MAGIC))
    disk.seek(0)
    is_cipher_path = target.suffix == '.bin' and target.parent == data_dir / 'session_archives'
    deferred = bool(expected_native_sha and expected_native_sha == source.sha256)
    if prefix == MAGIC:
        if disk_size > MAX_MANIFEST_BYTES:
            raise ArchiveReadError('archive_manifest_too_large')
        blob = disk.read(MAX_MANIFEST_BYTES + 1)
        disk_sha = hashlib.sha256(blob).hexdigest()
        encoded = blob[len(MAGIC):]
        manifest = json.loads(_decompress(AESGCM(_legacy_key(data_dir)).decrypt(
            encoded[:12], encoded[12:], _MANIFEST_AAD), MAX_MANIFEST_BYTES))
        size, sha = manifest['size'], manifest['sha256']
        if type(size) is not int or not 0 <= size <= MAX_LOGICAL_BYTES:
            raise ArchiveReadError('archive_size_mismatch')
        _verify_receipt(source, disk_sha, sha, size, native_deferred=deferred)
        if (data_dir / 'session_chunks').is_symlink() or not target.is_relative_to(data_dir):
            raise ArchiveReadError('invalid_archive_path')
        private = Path(stack.enter_context(tempfile.TemporaryDirectory(dir=_tmp_root(size))))
        plain = private / 'payload'
        plain.touch(mode=0o600)
        authenticated_spool(Config(data_dir=data_dir, apply_environment=False),
                            {'payload_path': str(target.relative_to(data_dir))},
                            dict(manifest_sha256=disk_sha, content_sha256=sha, logical_bytes=size), plain)
        return stack.enter_context(plain.open('rb')), sha, size
    if is_cipher_path:
        # The earliest layout has no magic. Only a trusted legacy location and
        # receipt may select this branch. GCM must finalize before anything is exposed.
        if not 28 <= disk_size <= MAX_LOGICAL_BYTES + 28:
            raise ArchiveReadError('archive_size_mismatch')
        nonce = disk.read(12)
        disk.seek(-16, 2)
        tag = disk.read(16)
        disk.seek(12)
        decryptor = Cipher(algorithms.AES(_legacy_key(data_dir)), modes.GCM(nonce, tag)).decryptor()
        output = stack.enter_context(tempfile.TemporaryFile(dir=_tmp_root(disk_size)))
        encoded_hash, plain_hash, remaining = hashlib.sha256(nonce), hashlib.sha256(), disk_size - 28
        while remaining:
            block = disk.read(min(BLOCK, remaining))
            if not block:
                raise ArchiveReadError('archive_size_mismatch')
            remaining -= len(block)
            encoded_hash.update(block)
            plain = decryptor.update(block)
            plain_hash.update(plain)
            output.write(plain)
        decryptor.finalize()
        encoded_hash.update(tag)
        sha, size = plain_hash.hexdigest(), output.tell()
        _verify_receipt(source, encoded_hash.hexdigest(), sha, size, native_deferred=deferred)
        output.seek(0)
        return output, sha, size
    if prefix.startswith(b'\x1f\x8b') or target.suffix == '.gz':
        disk_sha, _ = _copy_digest(disk)
        disk.seek(0)
        output = stack.enter_context(tempfile.TemporaryFile(dir=_tmp_root(source.logical_bytes)))
        with gzip.GzipFile(fileobj=disk) as decoder:
            sha, size = _copy_digest(decoder, output, limit=source.logical_bytes if source.logical_bytes is not None else MAX_LOGICAL_BYTES)
        _verify_receipt(source, disk_sha, sha, size)
        output.seek(0)
        return output, sha, size
    if target.suffix == '.bin':
        raise ArchiveReadError('invalid_archive_path')
    sha, size = _copy_digest(disk)
    _verify_receipt(source, sha, sha, size)
    disk.seek(0)
    return disk, sha, size


def _native(stack, logical, size, session_id):
    # A short first native record avoids parsing any following tool/image when
    # opening a range. Legacy outer JSON is selectively unescaped to private disk.
    first = logical.readline(65536)
    logical.seek(0)
    if first.endswith(b'\n') or len(first) == size:
        try:
            row = json.loads(first)
        except (UnicodeError, ValueError, RecursionError):
            row = None
        if row is not None and (not isinstance(row, dict) or 'transcript' not in row):
            return logical
    out = stack.enter_context(tempfile.SpooledTemporaryFile(max_size=2 * BLOCK, dir=_tmp_root(size)))
    text = io.TextIOWrapper(logical, encoding='utf-8-sig', newline='')
    writer = io.TextIOWrapper(out, encoding='utf-8', newline='')
    try:
        reader = JsonReader(text)
        outer = reader.value({'session_id': True, 'source': {'session_id': True}, 'transcript': StringSink(writer)})
        if isinstance(outer, dict) and isinstance(outer.get('transcript'), StringSink):
            reader.finish()
            nested = outer.get('source')
            ids = {s for s in (outer.get('session_id'), nested.get('session_id') if isinstance(nested, dict) else None) if s}
            if len(ids) > 1 or (session_id and ids and ids != {session_id}):
                raise ArchiveReadError('session_mismatch')
            writer.flush()
            out.seek(0)
            return out
        logical.seek(0)
        return logical
    finally:
        writer.detach()
        text.detach()


@contextmanager
def open_native_archive(source, *, namespace, cas_root, data_dir=None, session_id='', expected_native_sha=''):
    """Yield a seekable native binary file at offset zero for one authorized row."""
    if expected_native_sha and not HEX.fullmatch(expected_native_sha):
        raise ArchiveReadError('invalid_archive_identity')
    with ExitStack() as stack:
        try:
            logical, sha, size = _open_logical(stack, source, cas_root=cas_root, namespace=namespace,
                data_dir=data_directory(data_dir), expected_native_sha=expected_native_sha)
            native = logical if expected_native_sha and sha == expected_native_sha else _native(stack, logical, size, session_id)
            if expected_native_sha and (native is not logical or sha != expected_native_sha):
                if _copy_digest(native)[0] != expected_native_sha:
                    raise ArchiveReadError('cas_sha256_mismatch')
                native.seek(0)
            if session_id and not expected_native_sha:
                # A historical block can have a trusted archive ID without an
                # upload SHA. A native identity present in the source must agree.
                from evolvmem.history_pg.native_projection import iter_records
                first = next(iter_records(native, {'type': True, 'id': True, 'payload': {'id': True}},
                                          only_one=False), None)
                native.seek(0)
                if first:
                    row = first[3]
                    if row.get('type') == 'session_meta':
                        payload = row.get('payload')
                        if not isinstance(payload, dict) or payload.get('id') != session_id:
                            raise ArchiveReadError('session_mismatch')
                    if row.get('type') == 'session' and row.get('id') != session_id:
                        raise ArchiveReadError('session_mismatch')
        except ArchiveReadError:
            raise
        except (OSError, InvalidTag, ValueError, KeyError, TypeError, EOFError, RecursionError):
            raise ArchiveReadError('archive_verification_failed') from None
        yield native
