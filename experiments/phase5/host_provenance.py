"""Offline interpreter evidence from the system package manager, never self-approval."""

import gzip
import hashlib
import io
import os
from pathlib import Path
import re
import shlex
import stat
import subprocess
import tarfile

from codex_quota_guard._files import LockedFiles, UnsafeStore
from codex_quota_guard.launcher import pinned_file

_SHA = re.compile(r"[0-9a-f]{64}")
_PACKAGE = re.compile(r"[A-Za-z0-9][A-Za-z0-9+_.@-]*")
_VERSION = re.compile(r"[A-Za-z0-9][A-Za-z0-9+_.:~@-]*")
_ENV = {"PATH": "/usr/bin:/bin", "LC_ALL": "C", "HOME": "/nonexistent"}
_MAX_DEB = 64 * 1024 * 1024


class EvidenceUnavailable(UnsafeStore):
    """No independently sourced strong digest; manual review is still possible."""


def root_path(path, *, directory=False):
    """Trust only the root-controlled system package database and tools."""
    path = Path(path)
    if not path.is_absolute() or ".." in path.parts:
        raise EvidenceUnavailable("Invalid system package path")
    for parent in (*reversed(path.parents), path):
        info = parent.lstat()
        expected = stat.S_ISDIR if parent != path or directory else stat.S_ISREG
        if not expected(info.st_mode) or info.st_uid != 0 or info.st_mode & 0o022:
            raise EvidenceUnavailable("System package evidence is not root-protected")
    return path


def command(program, *args, **kwargs):
    path = root_path(Path(program).resolve(strict=True))
    return subprocess.run([str(path), *args], env=_ENV, stdin=subprocess.DEVNULL,
                          stderr=subprocess.DEVNULL, check=True, timeout=30, **kwargs).stdout


def text(program, *args):
    return command(program, *args, stdout=subprocess.PIPE).decode("utf-8", "strict")


def records(data):
    """Parse only the single-line fields needed from Debian control paragraphs."""
    for block in data.split("\n\n"):
        fields = {}
        for line in block.splitlines():
            if not line or line[0].isspace():
                continue
            key, sep, value = line.partition(":")
            if not sep or key in fields:
                raise EvidenceUnavailable("Ambiguous system package metadata")
            fields[key] = value.strip()
        if fields:
            yield fields


def deb_digest(data, package, version, architecture):
    pins = {item["SHA256"] for item in records(data)
            if (item.get("Package"), item.get("Version"), item.get("Architecture")) ==
               (package, version, architecture) and "SHA256" in item}
    if len(pins) != 1 or not _SHA.fullmatch(next(iter(pins))):
        raise EvidenceUnavailable("No unique SHA-256 from the installed version's APT index")
    return pins.pop()


def tar_digest(data, interpreter):
    """Read exactly one regular member, never extract or run package files."""
    if len(data) > 128 * 1024 * 1024:
        raise EvidenceUnavailable("Python package payload too large")
    wanted = interpreter.as_posix().lstrip("/")
    found = []
    with tarfile.open(fileobj=io.BytesIO(data), mode="r:") as archive:
        for member in archive:
            if member.name.removeprefix("./") != wanted:
                continue
            if (not member.isfile() or not 0 < member.size <= 32 * 1024 * 1024):
                raise EvidenceUnavailable("Python package member is not a regular executable")
            with archive.extractfile(member) as payload:
                found.append(hashlib.file_digest(payload, "sha256").hexdigest())
    if len(found) != 1:
        raise EvidenceUnavailable("No unique interpreter in the reviewed package")
    return found[0]


def apt_pin(interpreter, release_dir):
    """Use the host's root-administered APT trust and an exact local .deb."""
    root_path(Path("/var/lib/dpkg/status"))
    owner = text("/usr/bin/dpkg-query", "-S", str(interpreter)).strip()
    package_id, sep, name = owner.partition(": ")
    if not sep or name != str(interpreter) or not re.fullmatch(r"[a-z0-9+.-]+(?::[a-z0-9-]+)?", package_id):
        raise EvidenceUnavailable("Could not identify the installed Python package")
    package, version, architecture, status = text(
        "/usr/bin/dpkg-query", "-W", "-f=${Package}\t${Version}\t${Architecture}\t${Status}", package_id
    ).split("\t")
    if (status != "install ok installed" or not _PACKAGE.fullmatch(package)
            or not _VERSION.fullmatch(version) or not re.fullmatch(r"[a-z0-9-]+", architecture)):
        raise EvidenceUnavailable("Python package is not fully installed")
    wanted = f"{package}:{architecture}={version}"
    # APT marks indexes according to its configured trust policy. Require all
    # package indexes to be trusted, freshly query them without binary caches,
    # and never accept a digest measured from the installed executable alone.
    indexes = list(records(text("/usr/bin/apt-get", "indextargets", "Identifier: Packages")))
    if not indexes or any(item.get("Trusted") != "yes" for item in indexes):
        raise EvidenceUnavailable("APT has no unambiguously trusted local package indexes")
    for item in indexes:
        index = Path(item.get("Filename", ""))
        if index.parent != Path("/var/lib/apt/lists"):
            raise EvidenceUnavailable("APT index is outside the standard root-owned directory")
        root_path(index)
    expected = deb_digest(text("/usr/bin/apt-cache", "-o", "Dir::Cache::pkgcache=",
                               "-o", "Dir::Cache::srcpkgcache=", "show", wanted),
                          package, version, architecture)
    filenames = {f"{package}_{v}_{architecture}.deb" for v in (version, version.replace(":", "%3a"), version.split(":", 1)[-1])}
    for directory in (Path("/var/cache/apt/archives"), release_dir):
        for name in sorted(filenames):
            candidate = directory / name
            try:
                with pinned_file(candidate, expected) as fd:
                    before = os.fstat(fd)
                    if before.st_size > _MAX_DEB:
                        raise EvidenceUnavailable("Python package is too large")
                    data = command("/usr/bin/dpkg-deb", "--fsys-tarfile", f"/proc/self/fd/{fd}",
                                   stdout=subprocess.PIPE, pass_fds=(fd,))
                    if LockedFiles._fingerprint(before) != LockedFiles._fingerprint(os.fstat(fd)):
                        raise EvidenceUnavailable("Python package changed during extraction")
                    return tar_digest(data, interpreter)
            except (OSError, UnsafeStore, subprocess.SubprocessError, tarfile.TarError):
                continue
    raise EvidenceUnavailable(
        f"Matching trusted Python package absent. In the extracted CQG directory run: apt download {shlex.quote(wanted)}"
    )


def mtree_digest(data, interpreter):
    wanted = "./" + interpreter.as_posix().lstrip("/")
    found = []
    for line in data.splitlines():
        words = line.split()
        if words and words[0] == wanted:
            fields = dict(word.split("=", 1) for word in words[1:] if "=" in word)
            if fields.get("type", "file") != "file" or not _SHA.fullmatch(fields.get("sha256digest", "")):
                raise EvidenceUnavailable("No strong digest in the pacman package manifest")
            found.append(fields["sha256digest"])
    if len(found) != 1:
        raise EvidenceUnavailable("No unique interpreter in the pacman package manifest")
    return found[0]


def pacman_pin(interpreter):
    package = text("/usr/bin/pacman", "-Qoq", "--", str(interpreter)).strip()
    info = text("/usr/bin/pacman", "-Q", "--", package).split()
    if (len(info) != 2 or info[0] != package or not _PACKAGE.fullmatch(package)
            or not _VERSION.fullmatch(info[1])):
        raise EvidenceUnavailable("Ambiguous installed pacman package")
    manifest = root_path(Path("/var/lib/pacman/local") / f"{package}-{info[1]}" / "mtree")
    with gzip.open(manifest, "rt", encoding="utf-8", errors="strict") as stream:
        data = stream.read(8 * 1024 * 1024 + 1)
    if len(data) > 8 * 1024 * 1024:
        raise EvidenceUnavailable("Python package manifest too large")
    return mtree_digest(data, interpreter)


def system_pin(interpreter, release_dir):
    """Return a strong expected digest from external-to-the-binary package evidence."""
    root_path(interpreter)
    try:
        if Path("/usr/bin/pacman").is_file():
            pin = pacman_pin(interpreter)
        elif Path("/usr/bin/dpkg-query").is_file():
            pin = apt_pin(interpreter, release_dir)
        else:
            raise EvidenceUnavailable("No supported strong package evidence on this distribution")
    except (OSError, ValueError, UnicodeError, subprocess.SubprocessError) as error:
        raise EvidenceUnavailable("Could not verify local system package evidence") from error
    with pinned_file(interpreter, pin, elf=True):
        pass
    return pin
