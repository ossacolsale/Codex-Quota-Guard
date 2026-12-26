"""Read-only inventory for the guided local installer."""

import argparse
import hashlib
import io
import json
from pathlib import Path
import stat
import sys

from codex_quota_guard._deployment_files import read_private
from codex_quota_guard._files import BusyStore, UnsafeStore, locked
from codex_quota_guard._json import strict_loads
from codex_quota_guard.deployment import Deployment
from codex_quota_guard.launcher import Release, _directory
from codex_quota_guard.management import ManagedDeployment, _bootstrap_pins, _digest, _hook_document
from experiments.phase5.qualify_identity import build_guard_bundle


def existing_installation(root, launcher, requested_pins=None, *, source_digest=None):
    """Classify a managed installation without running its launcher or reader."""
    try:
        launcher_info = launcher.lstat()
    except FileNotFoundError:
        launcher_info = None
    with _directory(root) as directory:
        manifest = read_private(directory, "cqg-approval.json").content
        release = Release.decode(strict_loads(manifest), qualification_only=True)
    managed = ManagedDeployment(root)
    with locked(managed.control, 0) as files:
        record = managed._load(files)
        if record["version"] != 2 or not record["shadow"] or record["uninstalled"]:
            raise UnsafeStore("Installazione shadow attiva non riconosciuta")
        installed_pins = _bootstrap_pins(release)
        if record["bootstrap"] != installed_pins:
            raise UnsafeStore("Le impronte registrate non coincidono con la release")
        with _directory(managed.editor) as editor:
            managed._verify_editor(files, record, editor)
            source = read_private(editor, "hooks.json").content
        receipt = record["receipt"]
        if receipt is None or receipt["after"] != _digest(source):
            raise UnsafeStore("Le dichiarazioni installate richiedono una verifica manuale")
        document = _hook_document(source)["hooks"]
        entries = managed._entries(record)
        for event, entry in entries.items():
            groups = document.get(event, [])
            index = receipt["positions"][event]
            if groups[index:index + 1] != [entry]:
                raise UnsafeStore("Le dichiarazioni Guard differiscono dalla ricevuta")
        if launcher_info is not None and (not stat.S_ISREG(launcher_info.st_mode)
                                         or launcher_info.st_mode & 0o022):
            raise UnsafeStore("Il percorso del launcher non contiene un file regolare")

    profile_issue = None
    try:
        Deployment.load(root)
    except UnsafeStore as error:
        profile_issue = str(error)
    except (OSError, ValueError):
        profile_issue = "Configurazione o profilo dedicato da verificare prima di usare refresh."
    return {
        "action": ("review_upgrade" if (requested_pins is not None and requested_pins != installed_pins)
                   or (source_digest is not None and source_digest != installed_pins[1])
                   else "keep" if launcher_info is not None else "restore_launcher"),
        "hooks": list(entries),
        "profile_issue": profile_issue,
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("root", type=Path)
    parser.add_argument("launcher", type=Path)
    parser.add_argument("pins", nargs="*")
    args = parser.parse_args()
    try:
        digest = None
        if not args.pins:
            bundle = io.BytesIO()
            build_guard_bundle(Path(__file__).resolve().parents[2] / "codex_quota_guard", bundle)
            digest = hashlib.sha256(bundle.getbuffer()).hexdigest()
        report = existing_installation(args.root, args.launcher, args.pins or None, source_digest=digest)
    except (BusyStore, UnsafeStore, OSError, ValueError, TypeError, KeyError) as error:
        message = str(error) if isinstance(error, UnsafeStore) else "Installazione esistente da verificare."
        print(message, file=sys.stderr)
        return 1
    print(json.dumps(report))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
