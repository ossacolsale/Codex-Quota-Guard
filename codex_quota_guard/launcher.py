"""Local release pinning and private, descriptor-bound Linux process creation."""

from contextlib import contextmanager
from dataclasses import dataclass
import fcntl
import hashlib
import json
import os
from pathlib import Path
import platform
import re
import signal
import stat
import subprocess
import time
from zipfile import ZipFile

from ._files import BusyStore, LockedFiles, UnsafeStore, _check_file, _check_mount, _identity, _open_directory
from .app_server import EXCHANGE_TIMEOUT, PREPARATION_TIMEOUT, RuntimeVersion, read_quota
from .quota import AccountBinding, Failure, Snapshot


_RELEASE_FILES = ("python3", "guard.pyz", "extension.vsix", "native-package.tar.gz", "native/codex")
_PAIR = ("1.148.0", "26.1201.41126", RuntimeVersion.ALPHA_17)
_QUALIFICATION_PAIR = ("1.148.0", "26.1204.51411", RuntimeVersion.ALPHA_10)
_QUALIFICATION_NATIVE = "5b6424f6519e584d692a3ee8462ce9531af77f93e9dad5e025370d63442256b1"
_QUALIFICATION_VSIX = "e9ee8634387f71cd5a1e763fd54296285fd1f0733a0e74ecf31ada8ba15ee5d6"
_QUALIFICATION_PREFIX = "extension/bin/linux-x86_64/"
_MAX_QUALIFICATION_NATIVE_FILES = 64
_MAX_ARTIFACT_BYTES = 512 * 1024 * 1024
_READER_CONFIG = b'cli_auth_credentials_store = "file"\n[analytics]\nenabled = false\n'
_QUALIFICATION_READER_CONFIG = (
    _READER_CONFIG + b'[skills.bundled]\nenabled = false\n[features]\nplugins = false\nremote_plugin = false\n'
)
_READER_LOCK = ".cqg-reader.lock"
_UNAPPROVED_PROFILE_LAYERS = ("hooks.json", "plugins", "skills", "rules", "AGENTS.md", "AGENTS.override.md")
# The verified interpreter starts in isolated mode, then executes the already-open ELF.
# No environment-dependent startup imports or shell commands are used.
_EXEC_NATIVE = """
import os
import sys


def identity(info):
    return info.st_dev, info.st_ino


def same_entry(descriptor, path):
    return identity(os.fstat(descriptor)) == identity(os.stat(path, follow_symlinks=False))


native, python, reader, home, lease = map(int, sys.argv[1:6])
profile = os.environ["CODEX_HOME"]
if not (same_entry(reader, profile) and same_entry(home, os.environ["HOME"])
        and same_entry(lease, profile + "/.cqg-reader.lock")):
    sys.exit(1)
config = os.stat("config.toml", dir_fd=reader, follow_symlinks=False)
if (config.st_dev, config.st_ino, config.st_size, config.st_mtime_ns, config.st_ctime_ns) != tuple(map(int, sys.argv[7:])):
    sys.exit(1)
os.set_inheritable(native, False)
for fd in (python, reader, home):
    os.close(fd)
os.execve(native, [sys.argv[6], "--no-daemon", "app-server", "--listen", "stdio://"], os.environ)
"""
_SHA256 = re.compile(r"[0-9a-f]{64}")


def check_platform() -> None:
    if platform.system() != "Linux" or platform.machine() != "x86_64" or os.getuid() == 0:
        raise UnsafeStore("Require non-root x86-64 Linux")


@contextmanager
def _directory(path: Path, *, private: bool = True):
    fd = _open_directory(path, private=private)
    try:
        _check_mount(fd)
        yield fd
    finally:
        os.close(fd)


def _protected_file(info: os.stat_result) -> None:
    if (
        not stat.S_ISREG(info.st_mode) or info.st_uid not in (0, os.getuid())
        or info.st_mode & 0o7022 or info.st_nlink != 1
    ):
        raise UnsafeStore("Require a protected, single-link regular artifact")


@contextmanager
def pinned_file(path: Path, digest: str, *, elf: bool = False, deadline: float | None = None):
    """Check a reviewed digest on an open descriptor and keep that descriptor live."""
    with _directory(path.parent, private=False) as directory:
        fd = os.open(path.name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=directory)
        try:
            before = os.fstat(fd)
            _protected_file(before)
            if before.st_size > _MAX_ARTIFACT_BYTES:
                raise UnsafeStore("Artifact exceeds its size limit")
            if elf:
                header = os.pread(fd, 20, 0)
                if (header[:6] != b"\x7fELF\x02\x01" or header[18:20] != b"\x3e\x00"
                        or not before.st_mode & stat.S_IXUSR):
                    raise UnsafeStore("Require a native executable x86-64 ELF")
            with os.fdopen(os.dup(fd), "rb", buffering=0) as stream:
                checksum = hashlib.sha256()
                remaining = before.st_size
                block = memoryview(bytearray(min(remaining, 1024 * 1024)))
                while remaining:
                    _check_deadline(deadline)
                    read = stream.readinto(block[:min(remaining, len(block))])
                    if not read:
                        break
                    checksum.update(block[:read])
                    remaining -= read
            if remaining or checksum.hexdigest() != digest or (
                LockedFiles._fingerprint(before) != LockedFiles._fingerprint(os.fstat(fd))
            ):
                raise UnsafeStore("Artifact changed or digest is unapproved")
            _check_deadline(deadline)
            yield fd
        finally:
            os.close(fd)


def _check_deadline(deadline: float | None) -> None:
    if deadline is not None and time.monotonic() >= deadline:
        raise TimeoutError("Reader integrity validation timed out")


def signed_vsix_inventory(path: Path, destination: Path | None = None) -> dict[str, str]:
    """Derive the complete native inventory from the independently verified candidate VSIX."""
    inventory = {}
    with pinned_file(path, _QUALIFICATION_VSIX) as fd, os.fdopen(os.dup(fd), "rb") as stream, ZipFile(stream) as archive:
        fingerprint = LockedFiles._fingerprint(os.fstat(fd))
        for item in archive.infolist():
            if item.is_dir() or not item.filename.startswith(_QUALIFICATION_PREFIX):
                continue
            name = item.filename.removeprefix(_QUALIFICATION_PREFIX)
            member = Path(name)
            mode = (item.external_attr >> 16) & 0xFFFF
            if (not name or member.is_absolute() or member.as_posix() != name
                    or any(part in (".", "..") or not re.fullmatch(r"[a-zA-Z0-9_.-]+", part) for part in member.parts)
                    or stat.S_IFMT(mode) not in (0, stat.S_IFREG) or name in inventory
                    or len(inventory) >= _MAX_QUALIFICATION_NATIVE_FILES or item.file_size > _MAX_ARTIFACT_BYTES):
                raise UnsafeStore("Unsafe signed native inventory")
            with archive.open(item) as source:
                if destination is None:
                    checksum = hashlib.file_digest(source, "sha256")
                else:
                    checksum = hashlib.sha256()
                    target = destination / member
                    target.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
                    with target.open("xb") as output:
                        while block := source.read(1024 * 1024):
                            checksum.update(block)
                            output.write(block)
                    target.chmod(0o500 if name == "codex" or mode & 0o111 else 0o400)
                inventory[name] = checksum.hexdigest()
        if fingerprint != LockedFiles._fingerprint(os.fstat(fd)):
            raise UnsafeStore("Signed VSIX changed during inventory verification")
    if inventory.get("codex") != _QUALIFICATION_NATIVE:
        raise UnsafeStore("Signed native entrypoint changed")
    return {f"native/{name}": digest for name, digest in inventory.items()}


@dataclass(frozen=True)
class Release:
    """Exact digest pins transcribed from an independently reviewed release."""

    editor: str
    extension: str
    runtime: RuntimeVersion
    files: tuple[tuple[str, str], ...]
    qualification_only: bool = False

    def __post_init__(self):
        pair = (self.editor, self.extension, self.runtime)
        if pair != _PAIR and (not self.qualification_only or pair != _QUALIFICATION_PAIR):
            raise ValueError("Unqualified deployment version")
        names = [name for name, _ in self.files]
        candidate = pair == _QUALIFICATION_PAIR
        required = set(_RELEASE_FILES)
        if candidate:
            required.remove("native-package.tar.gz")
        if (
            len(names) != len(set(names))
            or len(names) > (_MAX_QUALIFICATION_NATIVE_FILES + len(required) - 1 if candidate else 32)
            or not required <= set(names)
            or candidate and "native-package.tar.gz" in names
            or any(not _SHA256.fullmatch(digest) for _, digest in self.files)
        ):
            raise ValueError("Invalid reviewed artifact inventory")
        pins = dict(self.files)
        if candidate and (pins["native/codex"] != _QUALIFICATION_NATIVE
                          or pins["extension.vsix"] != _QUALIFICATION_VSIX):
            raise ValueError("Qualification runtime does not match the recorded candidate")
        for name in set(names) - set(_RELEASE_FILES):
            path = Path(name)
            if (not name.startswith("native/") or path.as_posix() != name
                    or any(not re.fullmatch(r"[a-zA-Z0-9_.-]+", part) or part == ".." for part in path.parts)):
                raise ValueError("Invalid package resource")

    @classmethod
    def decode(cls, value: object, *, qualification_only: bool = False) -> "Release":
        if not isinstance(value, dict) or set(value) != {"editor", "extension", "runtime", "files"}:
            raise ValueError("Invalid reviewed release record")
        files = value["files"]
        if not isinstance(files, dict) or any(type(digest) is not str for digest in files.values()):
            raise ValueError("Invalid reviewed artifact digests")
        return cls(value["editor"], value["extension"], RuntimeVersion(value["runtime"]),
                   tuple(sorted(files.items())), qualification_only=qualification_only)

    @property
    def generation(self) -> str:
        value = [self.editor, self.extension, self.runtime.value, sorted(self.files)]
        return hashlib.sha256(json.dumps(value, separators=(",", ":")).encode()).hexdigest()

    def verify(self, packages: Path) -> None:
        """Check the reviewed distribution inputs with no extraction."""
        check_platform()
        self.verify_payload(packages)
        pins = dict(self.files)
        if self.runtime is RuntimeVersion.ALPHA_10:
            expected = {name: digest for name, digest in pins.items() if name.startswith("native/")}
            if signed_vsix_inventory(packages / "extension.vsix") != expected:
                raise UnsafeStore("Qualification manifest differs from the signed native inventory")
            return
        for name in ("extension.vsix", "native-package.tar.gz"):
            with pinned_file(packages / name, pins[name]):
                pass

    def verify_payload(self, packages: Path, *, deadline: float | None = None) -> None:
        """Check files used for execution. Archive checks belong to release preflight."""
        self._native_inventory(packages)
        for name, digest in self.files:
            if name in ("extension.vsix", "native-package.tar.gz"):
                continue
            with pinned_file(packages / name, digest, elf=name in ("native/codex", "python3"), deadline=deadline):
                pass

    def _native_inventory(self, packages: Path) -> None:
        expected = {name for name, _ in self.files if name.startswith("native/")}
        with _directory(packages / "native", private=False) as directory:
            self._verify_inventory(directory, "native", expected, depth=0)
        if expected:
            raise UnsafeStore("Native package resources are missing")

    @staticmethod
    def _verify_inventory(directory: int, prefix: str, expected: set[str], *, depth: int) -> None:
        if depth > 4:
            raise UnsafeStore("Native package layout exceeds its depth limit")
        with os.scandir(directory) as entries:
            for index, entry in enumerate(entries):
                name = f"{prefix}/{entry.name}"
                if index >= 32:
                    raise UnsafeStore("Native package directory exceeds its size limit")
                if entry.is_dir(follow_symlinks=False) and any(item.startswith(name + "/") for item in expected):
                    child = os.open(entry.name, os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=directory)
                    try:
                        info = os.fstat(child)
                        if info.st_uid not in (0, os.getuid()) or info.st_mode & 0o022:
                            raise UnsafeStore("Unsafe package directory")
                        _check_mount(child)
                        Release._verify_inventory(child, name, expected, depth=depth + 1)
                    finally:
                        os.close(child)
                elif name in expected and entry.is_file(follow_symlinks=False):
                    expected.remove(name)
                else:
                    raise UnsafeStore("Unexpected native package entry")


@dataclass(frozen=True)
class ReaderProfile:
    path: Path
    directory_id: tuple[int, int]
    runtime: RuntimeVersion = RuntimeVersion.ALPHA_17

    @classmethod
    def inspect(cls, path: Path, editor: Path | None, *,
                runtime: RuntimeVersion = RuntimeVersion.ALPHA_17) -> "ReaderProfile":
        live_id = None
        if editor is not None:
            if path in editor.parents or editor in path.parents or path == editor:
                raise UnsafeStore("Require an independent dedicated reader profile")
            with _directory(editor) as live:
                live_id = _identity(os.fstat(live))
        with _directory(path) as reader:
            directory_id = _identity(os.fstat(reader))
            if directory_id == live_id:
                raise UnsafeStore("Reader and editor share a directory")
            profile = cls(path, directory_id, runtime)
            profile._validate_config(reader)
        return profile

    def _validate_config(self, reader: int):
        contents = _QUALIFICATION_READER_CONFIG if self.runtime is RuntimeVersion.ALPHA_10 else _READER_CONFIG
        for name in _UNAPPROVED_PROFILE_LAYERS:
            try:
                os.stat(name, dir_fd=reader, follow_symlinks=False)
            except FileNotFoundError:
                continue
            raise UnsafeStore(f"Dedicated reader includes an unapproved profile layer: {name}")
        fd = os.open("config.toml", os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=reader)
        with os.fdopen(fd, "rb") as config:
            before = os.fstat(config.fileno())
            _protected_file(before)
            expected = LockedFiles._fingerprint(before)
            if (config.read(len(contents) + 1) != contents
                    or LockedFiles._fingerprint(os.fstat(config.fileno())) != expected
                    or LockedFiles._fingerprint(os.stat("config.toml", dir_fd=reader, follow_symlinks=False)) != expected):
                raise UnsafeStore("Dedicated reader configuration requires review")
            return (*expected[0], *expected[1:])

    def verify(self) -> None:
        with self.open_verified():
            pass

    @contextmanager
    def open_verified(self):
        with _directory(self.path) as reader:
            if _identity(os.fstat(reader)) != self.directory_id:
                raise UnsafeStore("Dedicated reader profile was replaced")
            self._validate_config(reader)
            yield reader


@contextmanager
def _reader_lease(directory: int, *, create=True):
    """Keep the per-profile lock alive through exec, even if the hook dies."""
    flags = os.O_RDWR | os.O_NOFOLLOW | os.O_NONBLOCK
    fd = os.open(_READER_LOCK, flags | (os.O_CREAT if create else 0), 0o600, dir_fd=directory)
    try:
        _check_file(os.fstat(fd))
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise BusyStore("Dedicated reader is already in use") from None
        entry = os.stat(_READER_LOCK, dir_fd=directory, follow_symlinks=False)
        _check_file(entry)
        if _identity(entry) != _identity(os.fstat(fd)):
            raise UnsafeStore("Dedicated reader lock changed")
        yield fd
    finally:
        os.close(fd)


class _ReaderChild(subprocess.Popen):
    def terminate(self):
        if self.returncode is None:
            os.killpg(self.pid, signal.SIGTERM)

    def kill(self):
        if self.returncode is None:
            os.killpg(self.pid, signal.SIGKILL)


def _spawn_reader(release: Release, packages: Path, profile: ReaderProfile, private_home: Path,
                  *, preparation_timeout: float = PREPARATION_TIMEOUT):
    """Factory for a qualified deployment or separately authorized diagnostic."""
    if os.execve not in os.supports_fd:
        raise UnsafeStore("Descriptor-bound execution is unavailable")
    if profile.runtime is not release.runtime:
        raise UnsafeStore("Reader profile does not match the reviewed runtime")
    check_platform()
    deadline = time.monotonic() + preparation_timeout
    release._native_inventory(packages)
    # Archive and editor package hashing belongs to preflight. Revalidate resources
    # that the reader could actually load, then re-open both executable pins.
    for name, digest in release.files:
        if name.startswith("native/") and name != "native/codex":
            with pinned_file(packages / name, digest, deadline=deadline):
                pass
    if (private_home == profile.path or profile.path in private_home.parents
            or private_home in profile.path.parents):
        raise UnsafeStore("Require a separate private launcher home")
    env = {"HOME": str(private_home), "CODEX_HOME": str(profile.path), "PATH": "/usr/bin:/bin"}
    for kind in ("CACHE", "CONFIG", "DATA", "RUNTIME", "STATE"):
        env[f"XDG_{kind}_HOME" if kind != "RUNTIME" else "XDG_RUNTIME_DIR"] = str(private_home / kind.lower())
    pins = dict(release.files)
    native = packages / "native/codex"
    with (
        _directory(private_home) as home,
        profile.open_verified() as reader,
        _reader_lease(reader) as lease,
        pinned_file(native, pins["native/codex"], elf=True, deadline=deadline) as binary,
        pinned_file(packages / "python3", pins["python3"], elf=True, deadline=deadline) as interpreter,
    ):
        for folder in ("cache", "config", "data", "runtime", "state"):
            try:
                os.stat(folder, dir_fd=home, follow_symlinks=False)
            except FileNotFoundError:
                continue
            with _directory(private_home / folder):
                pass
        config_pin = profile._validate_config(reader)
        _check_deadline(deadline)
        descriptors = (binary, interpreter, reader, home, lease)
        return _ReaderChild(
            ["python3", "-I", "-S", "-c", _EXEC_NATIVE, *map(str, descriptors), str(native), *map(str, config_pin)],
            executable=f"/proc/self/fd/{interpreter}", pass_fds=descriptors,
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
            cwd=f"/proc/self/fd/{home}", env=env, bufsize=0, start_new_session=True,
        )


@dataclass(frozen=True)
class BoundReader:
    """Use one pinned executable, dedicated profile, account binding and RPC revision."""

    release: Release
    packages: Path
    profile: ReaderProfile
    home: Path
    binding: AccountBinding
    preparation_timeout: float = PREPARATION_TIMEOUT
    exchange_timeout: float = EXCHANGE_TIMEOUT

    def lease_is_free(self) -> bool:
        """Probe the existing inherited reader lease before orphan recovery."""
        with self.profile.open_verified() as profile, _reader_lease(profile, create=False):
            return True

    def __call__(self, model: str | None = None) -> Snapshot | Failure:
        launched = False

        def spawn():
            nonlocal launched
            child = _spawn_reader(self.release, self.packages, self.profile, self.home,
                                  preparation_timeout=self.preparation_timeout)
            launched = True
            return child

        observation = read_quota(spawn,
                                 self.binding, reader_home=str(self.profile.path), version=self.release.runtime,
                                 timeout=self.exchange_timeout)
        if launched and observation is not Failure.CLEANUP:
            try:
                # Even a failed exchange may leave a descendant holding the lease.
                with self.profile.open_verified() as profile, _reader_lease(profile):
                    pass
            except BusyStore:
                return Failure.CLEANUP
            except (OSError, UnsafeStore):
                return Failure.UNSAFE_STATE
        return observation
