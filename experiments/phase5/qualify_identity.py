"""One authorized diagnostic against a newly prepared, idle, dedicated profile."""

import argparse
import hashlib
import json
import os
from pathlib import Path
import shutil
import selectors
import stat
import signal
import subprocess
import sys
import time
from typing import BinaryIO
from zipfile import BadZipFile, ZipFile, ZipInfo

from codex_quota_guard._deployment_files import read_private
from codex_quota_guard._files import BusyStore, UnsafeStore, locked
from codex_quota_guard._json import strict_loads
from codex_quota_guard.app_server import RuntimeVersion, _Exchange, _cleanup, identity_exchange
from codex_quota_guard.launcher import (
    BoundReader, ReaderProfile, Release, _QUALIFICATION_PAIR, _QUALIFICATION_VSIX, _directory,
    signed_vsix_inventory,
)
from codex_quota_guard.quota import Binding, Failure, ReadError, Snapshot, normalize_quota, valid_identifier, validate_user


# Extension 26.1201.41126, runtime 0.174.0-alpha.17.
_PIN = "e18b4d036fcb5e49b978d31846234eb4090ebc71dfb22db6b4bfe914a23af670"
_CONFIG = 'cli_auth_credentials_store = "file"\n[analytics]\nenabled = false\n'


class Reader(subprocess.Popen):
    def terminate(self):
        os.killpg(self.pid, signal.SIGTERM)

    def kill(self):
        os.killpg(self.pid, signal.SIGKILL)


def collect(child, started, sampled_at, profile, result):
    def record_time(step, before):
        result["rpc_ms"][step] = round((time.monotonic() - before) * 1000)

    def verify_before(first):
        result["account_before_has_user"] = valid_identifier(first.get("userId"))
        return validate_user(first)

    with selectors.DefaultSelector() as selector:
        exchange = _Exchange(child, started + 5, selector, RuntimeVersion.ALPHA_17)
        try:
            user, quota, last = identity_exchange(exchange, str(profile), verify_before, on_step=record_time)
            account = quota.get("accountId")
            result["quota_has_account"] = valid_identifier(account)
            result["quota_has_ordinary_usage_boolean"] = type(quota.get("ordinaryUsageAllowed")) is bool
            if not valid_identifier(account):
                raise ReadError(Failure.BINDING_MISMATCH)
            binding = Binding("diagnostic", user, account, frozenset({"diagnostic"}))
            validate_user(last, binding)
            result["identity_consistent"] = True
            exchange.finish()
            snapshot = normalize_quota(quota, binding, sampled_at)
            exchange.reject_superseded(snapshot)
            result["bucket"] = "codex"
            result["windows_mins"] = [window.window.value for window in snapshot.windows]
        finally:
            result["remote_control_disabled"] = exchange.remote_control_disabled
            result["managed_routing_ready"] = exchange.auth_ready
            if exchange.configuration_warning:
                result["configuration_warning"] = True


def run(directory, *, retry=False):
    profile = directory / "profile"
    env = {"HOME": str(directory), "CODEX_HOME": str(profile), "PATH": "/usr/bin:/bin"}
    for kind in ("config", "cache", "data", "state"):
        env[f"XDG_{kind.upper()}_HOME"] = str(directory / f"xdg-{kind}")
    result = {"status": "invalid", "rpc_ms": {}}
    if (profile / "config.toml").read_text() != _CONFIG:
        return result
    with (directory / "codex").open("rb") as binary:
        if hashlib.file_digest(binary, "sha256").hexdigest() != _PIN:
            return result
        with locked(directory / "state", 1, create=not retry) as files:
            if retry:
                # Preserve the original lock and reserve exactly one explicitly approved retry.
                marker = os.open(
                    "identity-retry", os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW,
                    0o600, dir_fd=files.directory,
                )
                os.close(marker)
                os.fsync(files.directory)
            started, sampled_at = time.monotonic(), time.time()
            child = Reader(
                ["codex", "app-server", "--listen", "stdio://"],
                executable=f"/proc/self/fd/{binary.fileno()}", pass_fds=(binary.fileno(),),
                stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                bufsize=0, start_new_session=True, env=env, cwd=directory,
            )
            try:
                collect(child, started, sampled_at, profile, result)
                result["status"] = "pass"
            except ReadError as error:
                result["status"] = error.failure.value
            finally:
                exit_code = _cleanup(child, 1)
            if exit_code is None:
                result["status"] = Failure.CLEANUP.value
            elif exit_code != 0 and result["status"] == "pass":
                result["status"] = Failure.IO.value
            result["total_ms"] = round((time.monotonic() - started) * 1000)
    return result


class QualificationIdentity:
    """Attest the runtime's active account from one exchange without enrolling it."""

    local_id = "qualification"
    models = frozenset({"qualification"})

    @staticmethod
    def check_user(user):
        if not valid_identifier(user):
            raise ReadError(Failure.BINDING_MISMATCH)

    @staticmethod
    def check_account(user, account):
        if not valid_identifier(user) or not valid_identifier(account):
            raise ReadError(Failure.BINDING_MISMATCH)


def qualify_production(directory: Path, *, authorized: bool) -> dict:
    """Share the production launcher, RPC and schemas. Reserve at most one live read."""
    with _directory(directory) as fd:
        manifest = read_private(fd, "cqg-approval.json").content
        if manifest is None:
            raise UnsafeStore("Review record is missing")
        release = Release.decode(strict_loads(manifest), qualification_only=True)
        if release.runtime is RuntimeVersion.ALPHA_17 and dict(release.files)["native/codex"] != _PIN:
            raise UnsafeStore("Review does not pin the Phase 5.1 native build")
        packages = directory / "packages"
        release.verify(packages)
        profile = ReaderProfile.inspect(directory / "profile", directory / "editor", runtime=release.runtime)
        home = directory / "home"
        with _directory(home):
            pass
        if not authorized:
            return {"status": "preflight_passed"}
        attempt = "phase7-read.skills-disabled.used" if release.runtime is RuntimeVersion.ALPHA_10 else "phase7-read.used"
        marker = os.open(attempt, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600, dir_fd=fd)
        os.close(marker)
        os.fsync(fd)
    started = time.monotonic()
    result = BoundReader(release, packages, profile, home, QualificationIdentity())("qualification")
    report = {"status": "pass" if isinstance(result, Snapshot) else result.value,
              "elapsed_ms": round((time.monotonic() - started) * 1000)}
    if isinstance(result, Snapshot):
        report["bucket"] = "codex"
        report["windows_mins"] = [window.window.value for window in result.windows]
    return report


def build_guard_bundle(source: Path, target: Path | BinaryIO) -> None:
    """Use stable ZIP metadata so a second build from the reviewed source can verify the pin."""
    def linux_entry(name):
        entry = ZipInfo(name)
        entry.create_system = 3
        return entry

    with ZipFile(target, "x") as archive:
        archive.writestr(linux_entry("__main__.py"),
                         "from codex_quota_guard.__main__ import main\nraise SystemExit(main())\n")
        for module in sorted(source.glob("*.py")):
            if module.is_symlink() or not module.is_file():
                raise UnsafeStore("Expected regular Guard sources")
            archive.writestr(linux_entry(f"codex_quota_guard/{module.name}"), module.read_bytes())


def prepare_candidate(directory: Path, source: Path, *, for_diagnostic: bool = True) -> dict:
    """Stage only the previously verified VSIX and local Guard sources, with no login."""
    if for_diagnostic:
        ReaderProfile.inspect(directory / "profile", directory / "editor", runtime=_QUALIFICATION_PAIR[2])
    packages = directory / "packages"
    with _directory(directory), _directory(packages) as package_dir, _directory(directory / "home"):
        with os.scandir(package_dir) as existing:
            if next(existing, None) is not None:
                raise UnsafeStore("Prepare into an empty private package directory")
        # The source may be the desktop cache. Its entire content must match the reviewed pin.
        extension = packages / "extension.vsix"
        fd = os.open(source, os.O_RDONLY | os.O_NONBLOCK | os.O_NOFOLLOW)
        with os.fdopen(fd, "rb") as incoming, extension.open("xb") as outgoing:
            info = os.fstat(fd)
            if not stat.S_ISREG(info.st_mode) or info.st_size != 364552524:
                raise UnsafeStore("Candidate VSIX size changed")
            shutil.copyfileobj(incoming, outgoing, length=1024 * 1024)
        extension.chmod(0o400)
        native = packages / "native"
        native.mkdir(mode=0o700)
        files = signed_vsix_inventory(extension, native)
        files["extension.vsix"] = _QUALIFICATION_VSIX
        interpreter = packages / "python3"
        shutil.copyfile(Path("/usr/bin/python3").resolve(strict=True), interpreter)
        interpreter.chmod(0o500)
        bundle = packages / "guard.pyz"
        source_dir = Path(__file__).resolve().parents[2] / "codex_quota_guard"
        build_guard_bundle(source_dir, bundle)
        bundle.chmod(0o400)
        for path in (interpreter, bundle):
            with path.open("rb") as stream:
                files[path.name] = hashlib.file_digest(stream, "sha256").hexdigest()
        editor, extension_version, runtime = _QUALIFICATION_PAIR
        data = {"editor": editor, "extension": extension_version, "runtime": runtime.value, "files": files}
        release = Release.decode(data, qualification_only=True)
        release.verify(packages)
        fd = os.open(directory / "cqg-approval.json", os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
        with os.fdopen(fd, "w", encoding="ascii") as output:
            json.dump(data, output, sort_keys=True)
    return {"status": "preflight_passed", "native_files": sum(name.startswith("native/") for name in files)}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directory", type=Path, help="Explicitly authorized prepared diagnostic directory")
    modes = parser.add_mutually_exclusive_group()
    modes.add_argument("--retry", action="store_true", help="Use only after explicit approval for one retry")
    modes.add_argument("--production-preflight", action="store_true", help="Inspect prepared local artifacts only")
    modes.add_argument("--prepare-vsix", type=Path, help="Stage the independently verified current candidate VSIX")
    modes.add_argument("--stage-release", type=Path, help="Stage reviewed assets for an independent managed root")
    modes.add_argument("--authorize-one-read", action="store_true", help="Use only after separate authorization")
    args = parser.parse_args()
    try:
        if args.stage_release is not None:
            output = prepare_candidate(args.directory, args.stage_release, for_diagnostic=False)
        elif args.prepare_vsix is not None:
            output = prepare_candidate(args.directory, args.prepare_vsix)
        elif args.production_preflight or args.authorize_one_read:
            output = qualify_production(args.directory, authorized=args.authorize_one_read)
        else:
            output = run(args.directory, retry=args.retry)
    except (BadZipFile, BusyStore, UnsafeStore, OSError, ValueError):
        output = {"status": "diagnostic_error"}
    print(json.dumps(output))
    sys.exit(0 if output["status"] in ("pass", "preflight_passed") else 1)
