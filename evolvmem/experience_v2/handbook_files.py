"""Read and replace one explicitly configured Linux project instruction file."""
from __future__ import annotations

from contextlib import contextmanager
import ctypes
from dataclasses import dataclass
import errno
import hashlib
import os
from pathlib import PurePosixPath
import secrets
import stat
import sys

FILENAMES = ('AGENTS.md', 'CLAUDE.md')
MAX_FILE_BYTES = 4 * 1024 * 1024


class HandbookError(ValueError):
    def __init__(self, code, status=400):
        super().__init__(code)
        self.code = code
        self.status = status


def digest(data):
    return hashlib.sha256(data).hexdigest()


@dataclass(frozen=True)
class FileState:
    data: bytes | None
    identity: tuple | None

    @property
    def sha256(self):
        return None if self.data is None else digest(self.data)


def valid_directory(path):
    if not isinstance(path, str) or not path.startswith('/') or path.startswith('//'):
        return False
    p = PurePosixPath(path)
    return len(p.parts) > 1 and '..' not in p.parts and str(p) == path and '\0' not in path


@contextmanager
def project_directory(path, *, exclusive=False):
    if sys.platform != 'linux':
        raise HandbookError('handbook_linux_only', 503)
    if not valid_directory(path):
        raise HandbookError('handbook_invalid_configuration', 503)
    import fcntl
    flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
    fd = os.open('/', flags)
    try:
        # Anchor every lookup to an opened directory. No parent nor target may be a symlink.
        for name in PurePosixPath(path).parts[1:]:
            child = os.open(name, flags, dir_fd=fd)
            os.close(fd)
            fd = child
        if exclusive:
            fcntl.flock(fd, fcntl.LOCK_EX)
        yield fd
    finally:
        os.close(fd)


def _identity(info):
    return (info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns)


def _open_file(directory, name):
    if name not in FILENAMES:
        raise HandbookError('handbook_invalid_target')
    try:
        return os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=directory)
    except OSError as exc:
        if exc.errno == errno.ELOOP:
            raise HandbookError('handbook_unsafe_file', 409) from None
        raise


def read_file(directory, name):
    try:
        fd = _open_file(directory, name)
    except FileNotFoundError:
        return FileState(None, None)
    with os.fdopen(fd, 'rb') as stream:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or info.st_mode & 0o7000:
            raise HandbookError('handbook_unsafe_file', 409)
        if info.st_size > MAX_FILE_BYTES:
            raise HandbookError('handbook_file_too_large', 409)
        data = stream.read(MAX_FILE_BYTES + 1)
        if len(data) != info.st_size or _identity(info) != _identity(os.fstat(fd)):
            raise HandbookError('handbook_stale_preview', 409)
        return FileState(data, _identity(info))


def _copy_metadata(directory, name, expected, out_fd):
    old_fd = _open_file(directory, name)
    try:
        info = os.fstat(old_fd)
        if _identity(info) != expected.identity:
            raise HandbookError('handbook_stale_preview', 409)
        new_info = os.fstat(out_fd)
        if (info.st_uid, info.st_gid) != (new_info.st_uid, new_info.st_gid):
            os.fchown(out_fd, info.st_uid, info.st_gid)
        os.fchmod(out_fd, stat.S_IMODE(info.st_mode))
        new_keys = set(os.listxattr(out_fd))
        old_keys = set(os.listxattr(old_fd))
        for key in new_keys - old_keys:
            os.removexattr(out_fd, key)
        for key in old_keys:
            value = os.getxattr(old_fd, key)
            if key not in new_keys or value != os.getxattr(out_fd, key):
                os.setxattr(out_fd, key, value)
    finally:
        os.close(old_fd)


def replace_file(directory, name, expected, data):
    if name not in FILENAMES:
        raise HandbookError('handbook_invalid_target')
    tmp = '.evolvmem-handbook-' + secrets.token_hex(16)
    fd = os.open(tmp, os.O_WRONLY | os.O_NOFOLLOW | os.O_CREAT | os.O_EXCL, 0o600, dir_fd=directory)
    try:
        with os.fdopen(fd, 'wb') as stream:
            stream.write(data)
            stream.flush()
            if expected.identity is not None:
                _copy_metadata(directory, name, expected, fd)
            os.fsync(fd)
        if read_file(directory, name) != expected:
            raise HandbookError('handbook_stale_preview', 409)
        if expected.data is None:
            # RENAME_NOREPLACE publishes once without a two-hardlink crash window.
            rename = getattr(ctypes.CDLL(None, use_errno=True), 'renameat2', None)
            if rename is None:
                raise HandbookError('handbook_atomic_create_unavailable', 503)
            if rename(directory, os.fsencode(tmp), directory, os.fsencode(name), 1):
                code = ctypes.get_errno()
                if code == errno.EEXIST:
                    raise HandbookError('handbook_stale_preview', 409)
                raise OSError(code, os.strerror(code))
        else:
            os.replace(tmp, name, src_dir_fd=directory, dst_dir_fd=directory)
        os.fsync(directory)
        if read_file(directory, name).data != data:
            raise HandbookError('handbook_readback_mismatch', 409)
    finally:
        try:
            os.unlink(tmp, dir_fd=directory)
        except FileNotFoundError:
            pass
