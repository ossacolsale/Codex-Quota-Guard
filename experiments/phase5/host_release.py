"""Resolve a host-specific interpreter pin without trusting a newly measured digest."""
from pathlib import Path
import re
import sys

from codex_quota_guard._deployment_files import read_private
from codex_quota_guard._files import BusyStore, UnsafeStore, locked
from codex_quota_guard._json import strict_loads
from codex_quota_guard.launcher import Release, _directory, pinned_file
from codex_quota_guard.management import ManagedDeployment


def approved_pin(root: Path, supplied: str) -> str:
    """Reuse the existing approval; on first install require a reviewed host pin."""
    control = root / "control"
    if control.exists() or control.is_symlink():
        managed = ManagedDeployment(root)
        with locked(managed.control, 1) as files:
            record = managed._load(files)
            with _directory(root) as directory:
                release = Release.decode(
                    strict_loads(read_private(directory, "cqg-approval.json").content),
                    qualification_only=True,
                )
            pin = dict(release.files)["python3"]
            if record.get("bootstrap") != [pin, dict(release.files)["guard.pyz"]]:
                raise UnsafeStore("Deployment interpreter approval does not match the receipt")
        if supplied and supplied != pin:
            raise UnsafeStore("Interpreter changes require separate requalification")
    else:
        pin = supplied
    if not re.fullmatch(r"[a-f0-9]{64}", pin):
        raise UnsafeStore("Supply the independently reviewed host Python SHA-256")
    return pin


def main():
    root, supplied = sys.argv[1:]
    pin = approved_pin(Path(root), supplied)
    interpreter = Path("/usr/bin/python3").resolve(strict=True)
    if interpreter.stat().st_uid != 0:
        raise UnsafeStore("Require a system-owned Python interpreter")
    with pinned_file(interpreter, pin, elf=True):
        pass
    print(pin)


if __name__ == "__main__":
    try:
        main()
    except (OSError, ValueError, TypeError, KeyError, BusyStore, UnsafeStore) as error:
        sys.exit(f"Interpreter preflight failed: {error}")
