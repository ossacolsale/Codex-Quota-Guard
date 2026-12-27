"""Guided first installation; the existing deployment and trust gates remain authoritative."""

import os
from pathlib import Path
import subprocess
import sys

from codex_quota_guard._deployment_files import read_private
from codex_quota_guard._files import BusyStore, UnsafeStore
from codex_quota_guard._json import strict_loads
from codex_quota_guard.launcher import (
    ReaderProfile, Release, _QUALIFICATION_PAIR, _QUALIFICATION_READER_CONFIG,
    _QUALIFICATION_VSIX, _directory, _reader_lease, pinned_file,
)
from codex_quota_guard.service import Service
from experiments.phase5.host_provenance import system_pin
from experiments.phase5.host_release import approved_pin
from experiments.phase5.upgrade_shadow import _require_idle

_NAMES = ("extension.vsix", "codex.vsix", "openai.chatgpt-26.1204.51411-linux-x64.vsix",
          "openai.chatgpt-26.1204.51411-linux-x64", "openai.chatgpt-26.1204.51411.vsix")


def verified_vsix(home, release_dir, root, supplied=""):
    """Check only the named local artifacts; don't enumerate user files or download."""
    candidates = [Path(supplied)] if supplied else [
        root / "packages/extension.vsix",
        *(folder / name for folder in (
            release_dir, home / "Downloads", home / ".config/Code/CachedExtensionVSIXs",
            home / ".config/Code - Insiders/CachedExtensionVSIXs",
        ) for name in _NAMES),
    ]
    for candidate in candidates:
        try:
            with pinned_file(candidate, _QUALIFICATION_VSIX):
                return candidate
        except (OSError, UnsafeStore):
            continue
    raise UnsafeStore(
        "Required Codex runtime archive not found or not verified. Obtain the official "
        "OpenAI ChatGPT extension 26.1204.51411 for Linux x64 (VSIX), put it beside "
        "install.sh as codex.vsix, and rerun. No different version is accepted."
    )


def ensure_default_reader(home):
    """Create only the dedicated sibling profile; never rewrite an existing profile."""
    parent = home
    for part in (".local", "state"):
        with _directory(parent, private=False) as fd:
            try:
                os.mkdir(part, mode=0o700, dir_fd=fd)
            except FileExistsError:
                pass
        parent /= part
    path = parent / "cqg-reader"
    with _directory(parent, private=False) as fd:
        try:
            os.mkdir(path.name, mode=0o700, dir_fd=fd)
            os.fsync(fd)
        except FileExistsError:
            pass
        else:
            with _directory(path) as reader:
                config = os.open("config.toml", os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW,
                                 0o600, dir_fd=reader)
                with os.fdopen(config, "wb") as stream:
                    stream.write(_QUALIFICATION_READER_CONFIG)
                    stream.flush()
                    os.fsync(stream.fileno())
                os.fsync(reader)
    ReaderProfile.inspect(path, home / ".codex", runtime=_QUALIFICATION_PAIR[2])
    return path


def login(root, reader, *, ask=input):
    """Use only the already verified official runtime, with its own private home."""
    with _directory(root) as directory:
        release = Release.decode(strict_loads(read_private(directory, "cqg-approval.json").content),
                                 qualification_only=True)
    if release.runtime is not _QUALIFICATION_PAIR[2]:
        raise UnsafeStore("Unqualified login runtime")
    packages, private_home = root / "packages", root / "home"
    release.verify(packages)
    profile = ReaderProfile.inspect(reader, Path.home() / ".codex", runtime=release.runtime)
    env = {"HOME": str(private_home), "CODEX_HOME": str(reader), "PATH": "/usr/bin:/bin"}
    for kind in ("CACHE", "CONFIG", "DATA", "RUNTIME", "STATE"):
        env["XDG_RUNTIME_DIR" if kind == "RUNTIME" else f"XDG_{kind}_HOME"] = str(private_home / kind.lower())
    with (_directory(private_home), profile.open_verified() as directory,
          _reader_lease(directory), pinned_file(packages / "native/codex",
                                                dict(release.files)["native/codex"], elf=True) as binary):
        def run(*args, quiet=False):
            return subprocess.run([str(packages / "native/codex"), "login", *args], executable=f"/proc/self/fd/{binary}",
                                  pass_fds=(binary,), cwd=private_home, env=env, check=False,
                                  stdin=subprocess.DEVNULL if quiet else None,
                                  stdout=subprocess.DEVNULL if quiet else None,
                                  stderr=subprocess.DEVNULL if quiet else None,
                                  timeout=30 if quiet else 600).returncode
        if run("status", quiet=True) != 0:
            print("Sign in to the dedicated reader using the same ChatGPT account and billing workspace.")
            print("Use the official URL shown by Codex. CQG does not receive or copy credentials.")
            choice = ask("Start official browser login [Enter], device-code login [d], or cancel [q]: ").strip().lower()
            if choice not in ("", "d"):
                raise UnsafeStore("Login cancelled; rerun the installer when ready")
            args = ("--device-auth",) if choice == "d" else ()
            if run(*args) != 0 or run("status", quiet=True) != 0:
                raise UnsafeStore("Official login not confirmed; rerun the installer")
    profile.verify()


def first_install(home, source, release_dir, revision, bundle, action, supplied_pin, reader_arg, vsix_arg):
    root, editor = home / ".local/state/cqg-shadow", home / ".codex"
    launcher = home / ".local/bin/cqg"
    plan = action == "--plan"
    print("CQG Linux · guided first installation")
    print("Local source verified. No software downloads, sudo or credential copying.")
    interpreter = Path("/usr/bin/python3").resolve(strict=True)
    pin = ""
    vsix = None
    errors = []
    try:
        if supplied_pin:
            pin = approved_pin(root, supplied_pin)
            if interpreter.stat().st_uid != 0:
                raise UnsafeStore("Require system-owned Python")
            with pinned_file(interpreter, pin, elf=True):
                pass
        else:
            pin = system_pin(interpreter, release_dir)
        print("[OK] System Python: independently expected SHA-256 verified")
    except (OSError, UnsafeStore) as error:
        errors.append(str(error))
        print("[ACTION] Python: " + str(error))
        print("If automatic package evidence is unavailable, supply --python-sha256 with an independently reviewed digest.")
    try:
        vsix = verified_vsix(home, release_dir, root, vsix_arg)
        print("[OK] Qualified local Codex runtime archive")
    except UnsafeStore as error:
        errors.append(str(error))
        print("[ACTION] " + str(error))
        print("Official extension: https://marketplace.visualstudio.com/items?itemName=openai.chatgpt")
    try:
        with _directory(editor):
            pass
        if reader_arg:
            ReaderProfile.inspect(Path(reader_arg), editor, runtime=_QUALIFICATION_PAIR[2])
        elif (home / ".local/state/cqg-reader").exists() or (home / ".local/state/cqg-reader").is_symlink():
            ReaderProfile.inspect(home / ".local/state/cqg-reader", editor, runtime=_QUALIFICATION_PAIR[2])
        Service(root).preflight()
        _require_idle()
        print("[OK] Editor profile and user systemd preflight")
    except (OSError, UnsafeStore, subprocess.SubprocessError) as error:
        errors.append("Editor/systemd preflight")
        print("[ACTION] Close Codex and VS Code; use the local desktop user with an existing private ~/.codex and working systemd --user.")
        print("If ~/.codex is not private, review its ownership and permissions (owner-only mode 700 is required).")
    if plan:
        print("Preview only; no profile, login, hooks or service changed.")
        return
    if errors:
        raise UnsafeStore("Complete the action(s) above, then rerun bash install.sh")
    if not sys.stdin.isatty() or input("Prepare the dedicated profile, local observer and cqg launcher? [y/N] ").strip().lower() not in ("y", "yes", "s", "si", "sì"):
        raise UnsafeStore("Installation cancelled")
    reader = Path(reader_arg) if reader_arg else ensure_default_reader(home)
    # The existing staging, pairing and activation use their original approvals.
    env = {"HOME": str(home), "PATH": "/usr/bin:/bin", "LC_ALL": "C.UTF-8"}
    subprocess.run(["/usr/bin/bash", str(source / "install-shadow.sh"), "--staged", "--guided-login",
                    "--reader-profile", str(reader), "--vsix", str(vsix), revision, bundle, pin],
                   env=env, check=True)
    subprocess.run(["/usr/bin/python3", "-I", "-S", "-B", "-c",
                    'import runpy,sys; sys.path.insert(0,sys.argv.pop(1)); runpy.run_module("experiments.phase5.install_linux",run_name="__main__")',
                    str(source), revision, pin, bundle, action], env=env, check=True)
    print("Open Codex, review the ten CQG hooks in /hooks, start a new session and check cqg status.")


def main():
    if len(sys.argv) == 4 and sys.argv[1] == "login":
        login(Path(sys.argv[2]), Path(sys.argv[3]))
        return
    source, release_dir, revision, bundle, action, pin, reader, vsix = sys.argv[1:]
    first_install(Path.home(), Path(source), Path(release_dir), revision, bundle, action, pin, reader, vsix)


if __name__ == "__main__":
    try:
        main()
    except (BusyStore, UnsafeStore, OSError, ValueError, TypeError, KeyError, subprocess.SubprocessError, EOFError) as error:
        sys.exit(f"Setup stopped: {error}")
