"""Versioned, seekable, authenticated storage of exact native archive bytes.

PostgreSQL supplies the authorized version identity. A filesystem digest alone
does not grant access. Files are private to the Linux service account.
"""
from __future__ import annotations

import hashlib
import hmac
import io
import os
from pathlib import Path
import re
import shutil
import struct
import tempfile
import zlib

from cryptography.hazmat.primitives.ciphers.aead import AESGCM


BLOCK = 1024 * 1024
MAGIC = b"EVLMV3\r\n"
HEADER = struct.Struct(">8s32sQQ")
SPAN = struct.Struct(">Q32s")
TAG = 32
HEX = re.compile(r"[0-9a-f]{64}\Z")
IMAGE = re.compile(rb"data:image/[a-zA-Z0-9.+-]{1,48};base64,", re.I)
END_IMAGE = re.compile(rb"[^A-Za-z0-9+/=]")
LOOKAHEAD = 68


def _fsync_dir(path):
    if os.name != "nt":
        fd = os.open(path, os.O_RDONLY | os.O_DIRECTORY)
        try:
            os.fsync(fd)
        finally:
            os.close(fd)


def _private_dir(path):
    if not path.exists():
        _private_dir(path.parent)
        try:
            path.mkdir(mode=0o700)
        except FileExistsError:
            pass
        _fsync_dir(path.parent)
    if path.is_symlink() or not path.is_dir():
        raise ValueError("invalid archive directory")


def _regular(path):
    if path.is_symlink() or not path.is_file():
        raise ValueError("archive file unavailable")
    return path


def _exclusive_bytes(path, value):
    fd = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
    with os.fdopen(fd, "wb") as stream:
        stream.write(value)
        stream.flush()
        os.fsync(stream.fileno())


def _install(source, target):
    _private_dir(target.parent)
    try:
        os.link(source, target)
    except FileExistsError:
        _regular(target)
        return False
    _fsync_dir(target.parent)
    return True


def _digest(value):
    if not isinstance(value, str) or not HEX.fullmatch(value):
        raise ValueError("invalid archive digest")
    return bytes.fromhex(value)


def _key(root, create):
    key = root / "archive.key"
    if create and not key.exists():
        _private_dir(root)
        with tempfile.TemporaryDirectory(prefix="key-", dir=root) as scratch:
            staged = Path(scratch) / "key"
            _exclusive_bytes(staged, os.urandom(32))
            _install(staged, key)
    if _regular(key).stat().st_size != 32:
        raise ValueError("invalid archive key")
    return key.read_bytes()


def _derive(key, label):
    return hmac.digest(key, b"evolvmem.storage.v3/" + label, "sha256")


def _content_blocks(source):
    """Keep identical embedded Base64 images aligned at their original bytes."""
    pending = bytearray()
    carry = b""
    in_image = False

    def extend(piece):
        while piece:
            take = min(BLOCK - len(pending), len(piece))
            pending.extend(piece[:take])
            piece = piece[take:]
            if len(pending) == BLOCK:
                yield bytes(pending)
                pending.clear()

    while True:
        part = source.read(BLOCK)
        if not isinstance(part, bytes) or len(part) > BLOCK:
            raise ValueError("invalid stream read")
        data = carry + part
        carry = b""
        pos = 0
        while pos < len(data):
            if in_image:
                match = END_IMAGE.search(data, pos)
                end = match.start() if match else len(data)
                yield from extend(memoryview(data)[pos:end])
                pos = end
                if match:
                    if pending:
                        yield bytes(pending)
                        pending.clear()
                    in_image = False
                continue
            match = IMAGE.search(data, pos)
            if not match:
                end = max(pos, len(data) - LOOKAHEAD) if part else len(data)
                yield from extend(memoryview(data)[pos:end])
                carry = data[end:]
                break
            pos_after = match.end()
            yield from extend(memoryview(data)[pos:pos_after])
            if pending:
                yield bytes(pending)
                pending.clear()
            pos = pos_after
            in_image = True
        if not part:
            if pending:
                yield bytes(pending)
            return


class VersionStore:
    def __init__(self, cas_root, namespace, create=False):
        if not isinstance(namespace, str) or not namespace:
            raise ValueError("a trusted library database name is required")
        cas_root = Path(cas_root).resolve()
        library_id = hashlib.sha256(namespace.encode("utf-8")).hexdigest()
        self._init(cas_root / "v3" / library_id, create)

    def _init(self, root, create):
        if root.is_symlink() or root.parent.is_symlink():
            raise ValueError("invalid archive namespace")
        key = _key(root, create)
        self.root = root
        self._ids = _derive(key, b"object-id")
        self._mac = _derive(key, b"manifest")
        self._staging = _derive(key, b"upload-staging")
        self._cipher = AESGCM(_derive(key, b"object-aead"))

    def staging_key(self):
        return self._staging

    def path(self, sha256):
        _digest(sha256)
        return self.root / "manifests" / sha256[:2] / (sha256 + ".evm3")

    def _object(self, oid):
        text = oid.hex()
        return self.root / "objects" / text[:2] / (text + ".block")

    def _load(self, path, oid, length):
        if not 0 < length <= BLOCK or _regular(path).stat().st_size > BLOCK + 2048:
            raise ValueError("invalid archive block size")
        box = path.read_bytes()
        packed = self._cipher.decrypt(box[:12], box[12:], MAGIC + oid)
        decoder = zlib.decompressobj()
        raw = decoder.decompress(packed, length + 1)
        if (len(raw) != length or not decoder.eof or decoder.unused_data
                or not hmac.compare_digest(oid, hmac.digest(self._ids, raw, "sha256"))):
            raise ValueError("archive block verification failed")
        return raw

    def _block(self, oid, length):
        target = self._object(oid)
        if target.parent.is_symlink() or target.parent.parent.is_symlink():
            raise ValueError("invalid archive block location")
        return self._load(target, oid, length)

    def _space(self):
        reserve = int(os.environ.get("EVOLVMEM_V3_RESERVE_BYTES", str(512 * BLOCK)))
        if shutil.disk_usage(self.root).free < max(0, reserve) + 4 * BLOCK:
            raise OSError("archive disk reserve reached")

    def write_version(self, source, *, sha256, logical_bytes, base=None):
        """Read only the suffix from source. Seal after verifying the whole SHA-256."""
        expected = _digest(sha256)
        if type(logical_bytes) is not int or not 0 <= logical_bytes < 2**63:
            raise ValueError("invalid archive size")
        target = self.path(sha256)
        self._space()
        _private_dir(target.parent)
        with tempfile.TemporaryDirectory(prefix="building-", dir=self.root) as scratch:
            tmp = Path(scratch)
            manifest = tmp / "manifest"
            blocks = tmp / "objects"
            blocks.mkdir(mode=0o700)
            digest = hashlib.sha256()
            count = end = 0
            with manifest.open("x+b") as out:
                os.chmod(manifest, 0o600)
                out.write(b"\0" * HEADER.size)
                if base is not None:
                    base = Path(base)
                    if base != self.path(base.stem):
                        raise ValueError("base belongs to another namespace")
                    with _VersionFile(self, base, base.stem) as parent:
                        if parent.size > logical_bytes:
                            raise ValueError("base is longer than target")
                        for i in range(parent.count):
                            next_end, oid = parent.span(i)
                            digest.update(self._block(oid, next_end - end))
                            out.write(SPAN.pack(next_end, oid))
                            end = next_end
                        count = parent.count
                        if digest.hexdigest() != base.stem:
                            raise ValueError("invalid base content")
                for raw in _content_blocks(source):
                    end += len(raw)
                    if end > logical_bytes:
                        raise ValueError("archive longer than declared")
                    digest.update(raw)
                    oid = hmac.digest(self._ids, raw, "sha256")
                    final = self._object(oid)
                    temp = blocks / oid.hex()
                    if final.exists():
                        self._block(oid, len(raw))
                    elif not temp.exists():
                        self._space()
                        nonce = os.urandom(12)
                        packed = self._cipher.encrypt(nonce, zlib.compress(raw, 3), MAGIC + oid)
                        _exclusive_bytes(temp, nonce + packed)
                    out.write(SPAN.pack(end, oid))
                    count += 1
                if end != logical_bytes or digest.digest() != expected:
                    raise ValueError("archive length or SHA-256 mismatch")
                out.seek(0)
                out.write(HEADER.pack(MAGIC, expected, end, count))
                out.seek(0)
                mac = hmac.new(self._mac, digestmod="sha256")
                while piece := out.read(BLOCK):
                    mac.update(piece)
                out.write(mac.digest())
                out.flush()
                os.fsync(out.fileno())
            with os.scandir(blocks) as entries:
                for entry in entries:
                    oid = bytes.fromhex(entry.name)
                    _install(Path(entry.path), self._object(oid))
            installed = _install(manifest, target)
            if not installed:
                verify_version(target, sha256, logical_bytes)
        return target


class _VersionFile(io.RawIOBase):
    def __init__(self, store, path, expected):
        super().__init__()
        path = Path(path)
        if path != store.path(path.stem) or path.parent.is_symlink() or path.parent.parent.is_symlink():
            raise ValueError("invalid version path")
        self.store = store
        self.manifest = _regular(path).open("rb")
        try:
            header = self.manifest.read(HEADER.size)
            magic, digest, self.size, self.count = HEADER.unpack(header)
            if magic != MAGIC or digest.hex() != path.stem or (expected is not None and digest != _digest(expected)):
                raise ValueError("archive identity mismatch")
            if self.manifest.seek(0, 2) != HEADER.size + self.count * SPAN.size + TAG:
                raise ValueError("invalid version manifest length")
            self.manifest.seek(HEADER.size)
            mac = hmac.new(store._mac, header, "sha256")
            remaining = self.count * SPAN.size
            while remaining:
                piece = self.manifest.read(min(remaining, BLOCK))
                if not piece:
                    raise ValueError("incomplete version manifest")
                mac.update(piece)
                remaining -= len(piece)
            if not hmac.compare_digest(mac.digest(), self.manifest.read(TAG)):
                raise ValueError("version manifest authentication failed")
            if (self.span(self.count - 1)[0] if self.count else 0) != self.size:
                raise ValueError("invalid version endpoint")
            self.pos = self.start = self.end = 0
            self.index = -1
            self.raw = b""
        except BaseException:
            self.close()
            raise

    def span(self, i):
        self.manifest.seek(HEADER.size + i * SPAN.size)
        return SPAN.unpack(self.manifest.read(SPAN.size))

    def readable(self):
        return True

    def seekable(self):
        return True

    def tell(self):
        return self.pos

    def seek(self, n, whence=0):
        if whence not in (0, 1, 2):
            raise ValueError("invalid seek origin")
        pos = (0, self.pos, self.size)[whence] + n
        if pos < 0:
            raise ValueError("negative archive offset")
        self.pos = pos
        return pos

    def _locate(self):
        if self.pos == self.end and self.index + 1 < self.count:
            index, start = self.index + 1, self.end
        else:
            low, high = 0, self.count
            while low < high:
                mid = (low + high) // 2
                if self.span(mid)[0] <= self.pos:
                    low = mid + 1
                else:
                    high = mid
            index = low
            start = self.span(index - 1)[0] if index else 0
        end, oid = self.span(index)
        if not start <= self.pos < end <= self.size:
            raise ValueError("invalid block range")
        self.raw = self.store._block(oid, end - start)
        self.index, self.start, self.end = index, start, end

    def readinto(self, buffer):
        if self.pos >= self.size or not len(buffer):
            return 0
        if not self.start <= self.pos < self.end:
            self._locate()
        count = min(len(buffer), self.end - self.pos)
        offset = self.pos - self.start
        memoryview(buffer)[:count] = memoryview(self.raw)[offset:offset + count]
        self.pos += count
        return count

    def close(self):
        if not self.closed:
            self.manifest.close()
            super().close()


def open_version(path, expected_sha256=None):
    """Open a database-authorized manifest. Only requested data blocks are loaded."""
    path = Path(path)
    if (not path.is_absolute() or len(path.parents) < 5 or path.suffix != ".evm3"
            or path.parents[1].name != "manifests" or path.parents[3].name != "v3"
            or not HEX.fullmatch(path.parents[2].name) or ".." in path.parts):
        raise ValueError("unrecognized archive version path")
    store = object.__new__(VersionStore)
    store._init(path.parents[2], False)
    return io.BufferedReader(_VersionFile(store, path, expected_sha256), 65536)


def verify_version(path, expected_sha256, logical_bytes):
    """Independently reopen and verify all bytes, returning a small migration receipt."""
    digest = hashlib.sha256()
    total = 0
    with open_version(path, expected_sha256) as stream:
        while piece := stream.read(BLOCK):
            total += len(piece)
            digest.update(piece)
    if total != logical_bytes or digest.hexdigest() != expected_sha256:
        raise ValueError("restored version length or digest mismatch")
    return {"sha256": digest.hexdigest(), "logical_bytes": total}
