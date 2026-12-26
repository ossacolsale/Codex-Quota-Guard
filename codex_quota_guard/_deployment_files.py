"""Small private files for the administration transaction."""

import ctypes
from dataclasses import dataclass
import os
import secrets

from ._files import LockedFiles, UnsafeStore, _check_file, _FILE_FLAGS, _identity

MAX_CONFIG = 16 * 1024
MAX_HOOKS = 64 * 1024


def _limit(name):
    return MAX_HOOKS if name == "hooks.json" else MAX_CONFIG


@dataclass(frozen=True)
class File:
    content: bytes | None
    fingerprint: tuple | None


def read_private(directory: int, name: str) -> File:
    try:
        fd = os.open(name, os.O_RDONLY | _FILE_FLAGS, dir_fd=directory)
    except FileNotFoundError:
        return File(None, None)
    with os.fdopen(fd, "rb") as stream:
        info = os.fstat(fd)
        _check_file(info)
        initial = LockedFiles._fingerprint(info)
        data = stream.read(_limit(name) + 1)
        if (len(data) > _limit(name) or LockedFiles._fingerprint(os.fstat(fd)) != initial
                or _fingerprint(directory, name) != initial):
            raise UnsafeStore("Configuration changed or exceeds its size limit")
        return File(data, initial)


def _fingerprint(directory: int, name: str):
    try:
        info = os.stat(name, dir_fd=directory, follow_symlinks=False)
    except FileNotFoundError:
        return None
    _check_file(info)
    return LockedFiles._fingerprint(info)


def _require_current(directory: int, name: str, original: File) -> None:
    if _fingerprint(directory, name) != original.fingerprint:
        raise UnsafeStore("Configuration changed since review")


def _publish_new(directory: int, staged: str, name: str) -> None:
    # Linux RENAME_NOREPLACE prevents an intervening create from being overwritten.
    # Fail closed when the filesystem or C library cannot provide the guarantee.
    libc = ctypes.CDLL(None, use_errno=True)
    rename = getattr(libc, "renameat2", None)
    if rename is None:
        raise UnsafeStore("Atomic no-replace installation is unavailable")
    rename.argtypes = (ctypes.c_int, ctypes.c_char_p, ctypes.c_int, ctypes.c_char_p, ctypes.c_uint)
    rename.restype = ctypes.c_int
    if rename(directory, os.fsencode(staged), directory, os.fsencode(name), 1):
        error = ctypes.get_errno()
        raise OSError(error, os.strerror(error))


def write_private(directory: int, name: str, original: File, data: bytes | None, verify) -> None:
    if data is None:
        verify()
        _require_current(directory, name, original)
        if original.fingerprint is not None:
            os.unlink(name, dir_fd=directory)
            os.fsync(directory)
        return
    if len(data) > _limit(name):
        raise UnsafeStore("New configuration exceeds its size limit")
    staged = ".cqg-" + secrets.token_hex(16) + ".tmp"
    fd = os.open(staged, os.O_WRONLY | _FILE_FLAGS | os.O_CREAT | os.O_EXCL, 0o600, dir_fd=directory)
    identity = _identity(os.fstat(fd))
    try:
        with os.fdopen(fd, "wb") as stream:
            _check_file(os.fstat(fd))
            stream.write(data)
            stream.flush()
            os.fsync(fd)
            fingerprint = LockedFiles._fingerprint(os.fstat(fd))
        verify()
        _require_current(directory, name, original)
        if _fingerprint(directory, staged) != fingerprint:
            raise UnsafeStore("Configuration staging file changed")
        if original.fingerprint is None:
            _publish_new(directory, staged, name)
        else:
            os.replace(staged, name, src_dir_fd=directory, dst_dir_fd=directory)
        os.fsync(directory)
        installed = read_private(directory, name)
        if installed.content != data or installed.fingerprint[0] != identity:
            raise UnsafeStore("Published configuration changed")
    finally:
        try:
            current = os.stat(staged, dir_fd=directory, follow_symlinks=False)
        except FileNotFoundError:
            pass
        else:
            if _identity(current) == identity:
                os.unlink(staged, dir_fd=directory)
