"""Activate Linux enforcement on a verified, paired local release."""

from io import BytesIO
import os
from pathlib import Path
import subprocess
import sys
import tempfile

from codex_quota_guard._deployment_files import MAX_HOOKS, read_private
from codex_quota_guard._files import BusyStore, UnsafeStore, locked
from codex_quota_guard._json import strict_loads
from codex_quota_guard.deployment import Deployment, _path
from codex_quota_guard.hooks import HookEvent
from codex_quota_guard.launcher import _directory
from codex_quota_guard.management import ManagedDeployment, _digest
from codex_quota_guard.service import Service
from experiments.phase5.qualify_identity import build_guard_bundle
from experiments.phase5.upgrade_shadow import PENDING, Target, _require_idle, launcher_bytes, upgrade


def install(root, launcher, bundle, pins, revision, *, plan):
    managed = ManagedDeployment(root)
    service = Service(root)
    service.preflight()
    with _directory(root) as directory:
        config = strict_loads(read_private(directory, "cqg-deployment.json").content)
        try:
            os.stat(PENDING, dir_fd=directory, follow_symlinks=False)
        except FileNotFoundError:
            pending = False
        else:
            pending = True
    reader = _path(config["reader"])
    editor = _path(config["editor"]) if config["editor"] else Path.home() / ".codex"
    print(f"CQG Linux {revision} · SHA-256 {pins[1]}")
    print(f"Lettore dedicato {reader!r}\nComando {launcher!r}\nHook {editor / 'hooks.json'!r}")
    print(", ".join(event.value for event in HookEvent))
    print(f"Monitor systemd al login e notifiche desktop · {service.unit}")
    print("Sospensione per entrambe le finestre, ripresa manuale. Avviso per hook da approvare.")
    if pending and plan:
        print("Migrazione in sospeso. Rilancia la stessa release senza --plan.")
        return

    def approve(plugins):
        if plan:
            return False
        if plugins:
            print("Backup privato dei plugin del lettore e disattivazione nel profilo dedicato.")
        print("Chiudi Codex e VS Code. Conferma l'account e lo spazio di fatturazione associati,")
        print("la lettura periodica delle quote e della fiducia locale degli hook,")
        print("e il backup privato di hooks.json privo di credenziali.")
        if not sys.stdin.isatty() or input("Type ACTIVATE (or ATTIVA) to proceed: ").strip() not in ("ACTIVATE", "ATTIVA"):
            raise UnsafeStore("Installazione annullata")
        return True

    if not pending:
        with locked(managed.control, 1) as files:
            owner = managed._load(files)
        live = not owner["shadow"] and owner["bootstrap"] != pins
    else:
        with _directory(root / PENDING) as journal:
            previous = strict_loads(Target(journal, "plan").read())
        if previous["revision"] != revision or previous["pins"] != pins:
            raise UnsafeStore("Completa la migrazione in sospeso con la stessa release")
        live = "state" in previous["before"]
    if live:
        if plan:
            upgrade(root, launcher, editor, reader, bundle, pins, revision, lambda _: False,
                    enforce=True, live=True)
            print("Aggiornamento disponibile. Nessun file modificato.")
            return
        if not pending and not approve(False):
            return
        _require_idle()
        service.pause()
        backup = upgrade(root, launcher, editor, reader, bundle, pins, revision, lambda _: True,
                         enforce=True, live=True)
        print(f"Backup privato {backup}")
    elif pending or owner["shadow"]:
        backup = upgrade(root, launcher, editor, reader, bundle, pins, revision, approve, enforce=True)
        if plan:
            print("Migrazione disponibile. Nessun file modificato.")
            return
        print(f"Backup privato {backup}")
    else:
        deployment = Deployment.load(root)
        deployment.reader.release.verify(deployment.reader.packages)
        with _directory(launcher.parent, private=False) as directory:
            current = Target(directory, launcher.name, mode=0o700).read()
        if (owner["version"] != 3 or owner["bootstrap"] != pins or owner["uninstalled"]
                or owner["deployment"] != deployment.approval or current != launcher_bytes(root, pins)):
            raise UnsafeStore("Installazione differente dalla release selezionata")
        if owner["receipt"]:
            status = managed.status()
            if not status["installed"] or status["configuration"] != "matching":
                raise UnsafeStore("Configurazione da verificare")
            if service.status() == {"state": "active", "enabled": True}:
                print("CQG già attivo. Controlla la fiducia in /hooks.")
                return
        if not approve(False):
            return
        if not owner["receipt"]:
            _require_idle()
            preview = managed.setup()
            with _directory(editor) as profile:
                hooks = read_private(profile, "hooks.json").content
                if hooks is not None:
                    backup = Path(tempfile.mkdtemp(prefix=".cqg-backup-", dir=root))
                    with _directory(backup) as directory:
                        Target(directory, "hooks", limit=MAX_HOOKS).publish(None, hooks)
                    print(f"Backup privato {backup!r}")
            managed.setup(preview["approval"])
    service.enable()
    print("Servizio avviato. Approva solo i dieci hook CQG in /hooks e apri una nuova sessione.")
    print("Verifica con cqg status. Per rimuovere servizio e hook usa cqg disable.")


def main():
    revision, python_pin, digest, action = sys.argv[1:]
    home = Path.home()
    archive = BytesIO()
    build_guard_bundle(Path(__file__).resolve().parents[2] / "codex_quota_guard", archive)
    bundle = archive.getvalue()
    if _digest(bundle) != digest:
        raise UnsafeStore("Impronta inattesa del bundle")
    install(home / ".local/state/cqg-shadow", home / ".local/bin/cqg", bundle,
            [python_pin, digest], revision, plan=action == "--plan")


if __name__ == "__main__":
    try:
        main()
    except (BusyStore, UnsafeStore) as error:
        sys.exit(f"Installazione interrotta. {error}")
    except subprocess.SubprocessError:
        sys.exit("Verifica systemd --user e lo stato del servizio. Rilancia l'installer per completare.")
    except (ValueError, KeyError, TypeError, RecursionError, EOFError, OSError) as error:
        sys.exit(f"Controlla i profili, i file privati e la release. Errore {type(error).__name__}.")
