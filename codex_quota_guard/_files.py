"""Private, descriptor-relative Linux storage primitives for one reader profile."""

from contextlib import contextmanager
import fcntl
import json
import os
from pathlib import Path
import re
import secrets
import stat
import time

from ._json import strict_loads


class UnsafeStore(Exception):
    """The state path or its contents cannot be trusted."""


class BusyStore(Exception):
    """No lock was acquired within the configured budget."""


_LIMIT = 64 * 1024
_DIR_FLAGS = os.O_DIRECTORY | os.O_NOFOLLOW
_FILE_FLAGS = os.O_NOFOLLOW | os.O_NONBLOCK
_LOCK_NAME = "profile.lock"
_STATE_NAME = "state.json"
_STAGED_NAME = re.compile(r"\.state-[0-9a-f]{24}\.tmp")


def _identity(info: os.stat_result) -> tuple[int, int]:
    return info.st_dev, info.st_ino


def _check_file(info: os.stat_result) -> None:
    if (
        not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid()
        or stat.S_IMODE(info.st_mode) != 0o600 or info.st_nlink != 1
    ):
        raise UnsafeStore("Expected a private regular file")


def _open_directory(path: Path, *, private: bool = True) -> int:
    if not path.is_absolute() or path.root != "/" or len(path.parts) < 2 or ".." in path.parts:
        raise UnsafeStore("Expected an absolute local state path")
    directory = os.open("/", _DIR_FLAGS)
    try:
        for part in path.parts[1:]:
            child = os.open(part, _DIR_FLAGS, dir_fd=directory)
            os.close(directory)
            directory = child
            info = os.fstat(directory)
            mode = info.st_mode
            sticky_root = info.st_uid == 0 and bool(mode & stat.S_ISVTX)
            if info.st_uid not in (0, os.getuid()) or (mode & 0o022 and not sticky_root):
                raise UnsafeStore("Unsafe directory ancestor")
        if private and (info.st_uid != os.getuid() or stat.S_IMODE(mode) != 0o700):
            raise UnsafeStore("Expected a private state directory")
    except BaseException:
        os.close(directory)
        raise
    return directory


def _check_mount(directory: int, *, require_disk: bool = False) -> None:
    allowed = {"ext4", "xfs", "btrfs"}
    if not require_disk:
        allowed.add("tmpfs")
    with open(f"/proc/self/fdinfo/{directory}", encoding="ascii") as info:
        mount = next((line.split()[1] for line in info if line.startswith("mnt_id:")), None)
    if mount is not None:
        with open("/proc/self/mountinfo", encoding="utf-8", errors="replace") as mounts:
            for line in mounts:
                prefix, _, suffix = line.partition(" - ")
                if prefix.split(" ", 1)[0] == mount:
                    if suffix.split(" ", 1)[0] in allowed:
                        return
                    break
    if require_disk:
        raise UnsafeStore("Fixture storage requires ext4, XFS or Btrfs")
    raise UnsafeStore("Unqualified state filesystem")


@contextmanager
def locked(path: Path, timeout: float, *, create: bool = False):
    directory = _open_directory(path)
    try:
        _check_mount(directory)
        flags = os.O_RDWR | _FILE_FLAGS
        if create:
            flags |= os.O_CREAT | os.O_EXCL
            try:
                os.stat(_STATE_NAME, dir_fd=directory, follow_symlinks=False)
            except FileNotFoundError:
                pass
            else:
                raise UnsafeStore("State already exists")
        else:
            _check_file(os.stat(_LOCK_NAME, dir_fd=directory, follow_symlinks=False))
        lock = os.open(_LOCK_NAME, flags, 0o600, dir_fd=directory)
        try:
            _check_file(os.fstat(lock))
            deadline = time.monotonic() + timeout
            while True:
                try:
                    fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
                    break
                except BlockingIOError:
                    remaining = deadline - time.monotonic()
                    if remaining <= 0:
                        raise BusyStore("Quota reader is busy") from None
                    time.sleep(min(0.01, remaining))
                    if time.monotonic() >= deadline:
                        raise BusyStore("Quota reader is busy") from None
            files = LockedFiles(path, directory, lock)
            files.verify()
            yield files
        finally:
            os.close(lock)
    finally:
        os.close(directory)


class LockedFiles:
    def __init__(self, path: Path, directory: int, lock: int):
        self.path = path
        self.directory = directory
        self.lock = lock
        self.lock_id = _identity(os.fstat(lock))
        self.state_identity = None

    def verify(self) -> None:
        current = _open_directory(self.path)
        try:
            if _identity(os.fstat(current)) != _identity(os.fstat(self.directory)):
                raise UnsafeStore("State directory changed")
        finally:
            os.close(current)
        info = os.stat(_LOCK_NAME, dir_fd=self.directory, follow_symlinks=False)
        _check_file(info)
        if _identity(info) != self.lock_id:
            raise UnsafeStore("Profile lock changed")

    def read(self) -> object:
        self.verify()
        original = os.stat(_STATE_NAME, dir_fd=self.directory, follow_symlinks=False)
        _check_file(original)
        fd = os.open(_STATE_NAME, os.O_RDONLY | _FILE_FLAGS, dir_fd=self.directory)
        with os.fdopen(fd, "rb") as stream:
            info = os.fstat(stream.fileno())
            _check_file(info)
            data = stream.read(_LIMIT + 1)
            expected = self._fingerprint(original)
            if expected != self._fingerprint(os.fstat(stream.fileno())):
                raise UnsafeStore("State changed during the read")
        if len(data) > _LIMIT:
            raise UnsafeStore("State exceeds its size limit")
        self.state_identity = self._fingerprint(info)
        self.verify_state()
        return strict_loads(data)

    @staticmethod
    def _fingerprint(info: os.stat_result):
        return _identity(info), info.st_size, info.st_mtime_ns, info.st_ctime_ns

    def verify_state(self) -> None:
        self.verify()
        try:
            current = os.stat(_STATE_NAME, dir_fd=self.directory, follow_symlinks=False)
        except FileNotFoundError:
            current = None
        if current is not None:
            _check_file(current)
        if (self._fingerprint(current) if current else None) != self.state_identity:
            raise UnsafeStore("State changed during the transaction")

    def publish(self, payload: dict) -> None:
        data = (json.dumps(payload, allow_nan=False, separators=(",", ":")) + "\n").encode()
        if len(data) > _LIMIT:
            raise UnsafeStore("State exceeds its size limit")
        self.verify_state()
        stranded = None
        # A crash can strand one staging file. Its contents are never used as state.
        with os.scandir(self.directory) as entries:
            for count, entry in enumerate(entries, start=1):
                if count > 64:
                    raise UnsafeStore("Too many files in the private state directory")
                if _STAGED_NAME.fullmatch(entry.name):
                    if stranded is not None:
                        raise UnsafeStore("Unexpected multiple staging files")
                    stranded = entry.name
        if stranded is not None:
            _check_file(os.stat(stranded, dir_fd=self.directory, follow_symlinks=False))
            os.unlink(stranded, dir_fd=self.directory)
        name = f".state-{secrets.token_hex(12)}.tmp"
        fd = os.open(name, os.O_WRONLY | os.O_CREAT | os.O_EXCL | _FILE_FLAGS, 0o600, dir_fd=self.directory)
        staged = None
        try:
            with os.fdopen(fd, "wb") as stream:
                staged = os.fstat(stream.fileno())
                _check_file(staged)
                stream.write(data)
                stream.flush()
                os.fsync(stream.fileno())
                staged = os.fstat(stream.fileno())
            self.verify_state()
            current = os.stat(name, dir_fd=self.directory, follow_symlinks=False)
            _check_file(current)
            if self._fingerprint(current) != self._fingerprint(staged):
                raise UnsafeStore("Staged state changed")
            os.replace(name, _STATE_NAME, src_dir_fd=self.directory, dst_dir_fd=self.directory)
            os.fsync(self.directory)
            current = os.stat(_STATE_NAME, dir_fd=self.directory, follow_symlinks=False)
            _check_file(current)
            # rename can change ctime, so compare the staged inode, size and mtime.
            if self._fingerprint(current)[:3] != self._fingerprint(staged)[:3]:
                raise UnsafeStore("Published state changed")
            self.state_identity = self._fingerprint(current)
        finally:
            try:
                current = os.stat(name, dir_fd=self.directory, follow_symlinks=False)
            except FileNotFoundError:
                pass
            else:
                if staged is not None and _identity(current) == _identity(staged):
                    os.unlink(name, dir_fd=self.directory)
