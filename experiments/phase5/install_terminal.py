"""Install a reviewed operator bundle without changing editor hook declarations."""

import argparse
from contextlib import ExitStack
import hashlib
import os
from pathlib import Path
import sys
import tempfile

from codex_quota_guard._files import BusyStore, UnsafeStore, _identity, locked
from codex_quota_guard._json import strict_loads
from codex_quota_guard._record import Record
from codex_quota_guard.app_server import RuntimeVersion
from codex_quota_guard.deployment import Deployment, _path, _profile_id
from codex_quota_guard.launcher import (
    Release, _directory, _QUALIFICATION_READER_CONFIG, _reader_lease, _UNAPPROVED_PROFILE_LAYERS,
)
from codex_quota_guard.management import ManagedDeployment, _bootstrap_pins
from experiments.phase5.upgrade_shadow import (
    OLD_CONFIG, PENDING, Target, _entry_identity, generation, launcher_bytes, verify_launcher,
)


def update(root, launcher, payload, python_pin, digest, confirm):
    if len(payload) > 4 * 1024 * 1024 or hashlib.sha256(payload).hexdigest() != digest:
        raise UnsafeStore("Impronta del bundle operatore inattesa")
    filename = f"operator-{digest}.pyz"
    managed = ManagedDeployment(root)
    with ExitStack() as stack:
        directory = stack.enter_context(_directory(root))
        control = stack.enter_context(locked(managed.control, 0))
        owner = managed._load(control)
        if owner["version"] != 2 or not owner["shadow"] or owner["uninstalled"]:
            raise UnsafeStore("Serve un’installazione shadow attiva")
        shadow = stack.enter_context(locked(root / "shadow", 0))
        state = Record.decode(shadow.read(), owner["state_generation"], shadow.lock_id, owner["binding"])
        if state.pending:
            raise UnsafeStore("Completa la riconciliazione del lettore prima dell’aggiornamento")
        try:
            os.stat(PENDING, dir_fd=directory, follow_symlinks=False)
        except FileNotFoundError:
            pass
        else:
            raise UnsafeStore("Completa prima la migrazione hook in sospeso con --hooks")

        config = strict_loads(Target(directory, "cqg-deployment.json").read())
        release = Release.decode(strict_loads(Target(directory, "cqg-approval.json").read()), qualification_only=True)
        pins = _bootstrap_pins(release)
        if (release.runtime is not RuntimeVersion.ALPHA_10 or pins[0] != python_pin
                or config["release"] != release.generation or owner["bootstrap"] != pins
                or owner["deployment"] != generation(root, directory, config)):
            raise UnsafeStore("La release del lettore o Python richiede una nuova verifica")
        reader = _path(config["reader"])
        if reader == root or reader in root.parents or root in reader.parents:
            raise UnsafeStore("Il profilo del lettore deve essere indipendente")
        reader_fd = stack.enter_context(_directory(reader))
        if _profile_id(config["reader_id"]) != _identity(os.fstat(reader_fd)):
            raise UnsafeStore("Il profilo del lettore è cambiato")
        for layer in _UNAPPROVED_PROFILE_LAYERS:
            if layer == "plugins":
                continue
            try:
                os.stat(layer, dir_fd=reader_fd, follow_symlinks=False)
            except FileNotFoundError:
                continue
            raise UnsafeStore(f"Livello inatteso nel lettore: {layer}")

        settings = Target(reader_fd, "config.toml")
        before = settings.read()
        if before not in (OLD_CONFIG, _QUALIFICATION_READER_CONFIG):
            raise UnsafeStore("Configurazione del lettore da verificare")
        plugins = _entry_identity(reader_fd, "plugins")
        needs_repair = plugins is not None or before != _QUALIFICATION_READER_CONFIG
        if plugins is not None and plugins[0] != os.fstat(directory).st_dev:
            raise UnsafeStore("Il backup dei plugin richiede lo stesso filesystem")

        launcher_fd = stack.enter_context(_directory(launcher.parent, private=False))
        published = Target(launcher_fd, launcher.name, mode=0o700)
        current = published.read()
        replacement = launcher_bytes(root, [python_pin, digest], filename)
        verify_launcher(root, current, pins)
        if current == replacement and not needs_repair:
            return "current"

        release.verify_payload(root / "packages")
        if not confirm(needs_repair, owner["receipt"] is not None):
            return "cancelled"

        stack.enter_context(_reader_lease(reader_fd))
        control.verify_state()
        shadow.verify_state()
        if _entry_identity(reader_fd, "plugins") != plugins or settings.read() != before:
            raise UnsafeStore("Il profilo del lettore è cambiato dopo l’approvazione")
        if needs_repair:
            saved = Path(tempfile.mkdtemp(prefix=".cqg-reader-backup-", dir=root))
            with _directory(saved) as backup:
                Target(backup, "config.toml").publish(None, before)
                os.fsync(directory)
                if plugins is not None:
                    os.rename("plugins", "plugins", src_dir_fd=reader_fd, dst_dir_fd=backup)
                    os.fsync(backup)
                    os.fsync(reader_fd)
                settings.publish(before, _QUALIFICATION_READER_CONFIG)

        deployment = Deployment.load(root, verify_editor=False)
        if deployment.approval != owner["deployment"]:
            raise UnsafeStore("L’abbinamento registrato è cambiato")
        artifact = Target(directory, filename, mode=0o400, limit=4 * 1024 * 1024)
        artifact.publish(None, payload)
        published.publish(current, replacement)
        return "updated"


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("root", "launcher", "bundle"):
        parser.add_argument(name, type=Path)
    parser.add_argument("revision")
    parser.add_argument("python_pin")
    parser.add_argument("guard_pin")
    args = parser.parse_args()

    def confirm(repair, hooks):
        print(f"Operatore CQG {args.revision}, SHA-256 {args.guard_pin}")
        print("Conservo abbinamento, soglie, stato e file degli hook.")
        if repair:
            print("Salvo un backup privato del profilo dedicato e disattivo i plugin del lettore.")
        if repair and hooks:
            print("Gli hook della vecchia release possono richiedere un aggiornamento separato del loro bundle.")
        return input("Scrivi AGGIORNA per approvare: ").strip() == "AGGIORNA"

    try:
        with args.bundle.open("rb") as stream:
            payload = stream.read(4 * 1024 * 1024 + 1)
        result = update(args.root, args.launcher, payload, args.python_pin, args.guard_pin, confirm)
    except (BusyStore, UnsafeStore, OSError, ValueError, TypeError, KeyError, EOFError) as error:
        print(f"Installazione operatore interrotta. {error}", file=sys.stderr)
        return 1
    if result == "cancelled":
        print("Aggiornamento annullato.")
        return 1
    print("CQG da terminale è già aggiornato." if result == "current" else "CQG da terminale aggiornato.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
