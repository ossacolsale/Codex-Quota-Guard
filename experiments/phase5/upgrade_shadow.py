"""Migrate a reviewed Guard bundle while retaining the qualified native release."""

import argparse
from contextlib import ExitStack
from dataclasses import dataclass, replace
import hashlib
import json
import os
from pathlib import Path
import re
import secrets
import shlex
import stat
import subprocess
import sys
import tempfile

from codex_quota_guard._deployment_files import MAX_HOOKS, _publish_new
from codex_quota_guard._files import BusyStore, LockedFiles, UnsafeStore, _identity, locked
from codex_quota_guard._json import strict_loads
from codex_quota_guard._record import Record
from codex_quota_guard.app_server import RuntimeVersion
from codex_quota_guard.deployment import Deployment, _SHADOW_MODELS, require_production_qualification, _path, _profile_id, _thresholds
from codex_quota_guard.launcher import (
    ReaderProfile, Release, _directory, _QUALIFICATION_READER_CONFIG, _READER_CONFIG,
    _UNAPPROVED_PROFILE_LAYERS, _reader_lease, pinned_file,
)
from codex_quota_guard.management import (
    ManagedDeployment, _BOOTSTRAP, _CURRENT_LIVE_HOOK_TIMEOUT, _SHADOW_HOOK_TIMEOUT, _bootstrap_pins,
    _check_inline_config, _digest, _hook_document, _json_bytes,
)
from codex_quota_guard.quota import PairedBinding
from codex_quota_guard.state_store import Profile


PENDING = ".cqg-upgrade"
OLD_CONFIG = _READER_CONFIG + b"[skills.bundled]\nenabled = false\n"


@dataclass(frozen=True)
class Target:
    directory: int
    name: str
    mode: int = 0o600
    limit: int = 64 * 1024

    def read(self):
        try:
            fd = os.open(self.name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=self.directory)
        except FileNotFoundError:
            return None
        with os.fdopen(fd, "rb") as stream:
            info = os.fstat(fd)
            if (info.st_uid != os.getuid() or info.st_nlink != 1
                    or info.st_mode != (stat.S_IFREG | self.mode) or info.st_size > self.limit):
                raise UnsafeStore(f"File non idoneo per la migrazione: {self.name}")
            data = stream.read(self.limit + 1)
            fingerprint = LockedFiles._fingerprint(info)
            if (len(data) != info.st_size or LockedFiles._fingerprint(os.fstat(fd)) != fingerprint
                    or LockedFiles._fingerprint(os.stat(self.name, dir_fd=self.directory,
                                                       follow_symlinks=False)) != fingerprint):
                raise UnsafeStore(f"File cambiato durante la lettura: {self.name}")
            return data

    def publish(self, before, after):
        current = self.read()
        if current == after:
            return
        if current != before or after is None or len(after) > self.limit:
            raise UnsafeStore(f"File cambiato durante la migrazione: {self.name}")
        temporary = ".cqg-write-" + secrets.token_hex(16)
        fd = os.open(temporary, os.O_CREAT | os.O_EXCL | os.O_WRONLY, self.mode, dir_fd=self.directory)
        try:
            with os.fdopen(fd, "wb") as stream:
                os.fchmod(stream.fileno(), self.mode)
                stream.write(after)
                stream.flush()
                os.fsync(stream.fileno())
            if self.read() != before:
                raise UnsafeStore(f"File cambiato durante la migrazione: {self.name}")
            if before is None:
                _publish_new(self.directory, temporary, self.name)
            else:
                os.replace(temporary, self.name, src_dir_fd=self.directory, dst_dir_fd=self.directory)
            os.fsync(self.directory)
        finally:
            try:
                os.unlink(temporary, dir_fd=self.directory)
            except FileNotFoundError:
                pass


def launcher_bytes(root, pins, bundle_name="packages/guard.pyz"):
    command = shlex.join([
        "/usr/bin/env", "-i", "PATH=/usr/bin:/bin", "/usr/bin/python3", "-I", "-S", "-c",
        _BOOTSTRAP, *pins, str(root / bundle_name), "--managed", str(root),
    ])
    return (
        "#!/bin/bash\nset -euo pipefail\n"
        "if (( $# == 0 )); then set -- status; fi\n"
        'if [[ $1 == status && $# == 1 ]]; then set -- status --human; fi\n'
        f'exec {command} "$@"\n'
    ).encode()


def verify_launcher(root, current, pins):
    """Refuse foreign launcher contents even when the file is owner-private."""
    if current is None or current == launcher_bytes(root, pins):
        return
    matches = set(re.findall(rb"operator-([0-9a-f]{64})\.pyz", current))
    if len(matches) == 1:
        digest = matches.pop().decode("ascii")
        filename = f"operator-{digest}.pyz"
        if current == launcher_bytes(root, [pins[0], digest], filename):
            with pinned_file(root / filename, digest):
                return
    raise UnsafeStore("Il launcher esistente non appartiene a questa installazione")


def generation(root, root_fd, config):
    identity = {key: value for key, value in config.items() if key != "thresholds"}
    return hashlib.sha256(json.dumps(
        [str(root), _identity(os.fstat(root_fd)), identity], sort_keys=True, separators=(",", ":")
    ).encode()).hexdigest()


def _replacement(root, root_fd, before, bundle, pins, quota_lock, *, attach=None, live=False):
    release_doc = strict_loads(before["approval"])
    release = Release.decode(release_doc, qualification_only=True)
    old_pins = _bootstrap_pins(release)
    if release.runtime is not RuntimeVersion.ALPHA_10 or old_pins[0] != pins[0]:
        raise UnsafeStore("La migrazione supporta il solo bundle Guard con Python e runtime invariati")
    if _digest(before["bundle"]) != old_pins[1] or _digest(bundle) != pins[1]:
        raise UnsafeStore("Impronta del bundle inattesa")
    verify_launcher(root, before["launcher"], old_pins)
    allowed_configs = (_QUALIFICATION_READER_CONFIG,) if live else (OLD_CONFIG, _QUALIFICATION_READER_CONFIG)
    if before["reader_config"] not in allowed_configs:
        raise UnsafeStore("Configurazione del lettore modificata. Serve una verifica manuale")

    receipt = strict_loads(before["control"])
    declaration = receipt["receipt"]
    ManagedDeployment._verify_receipt(declaration, extended=live)
    config = strict_loads(before["deployment"])
    old_generation = generation(root, root_fd, config)
    models = frozenset(config["models"])
    binding = PairedBinding.from_record(config["local_id"], models, config["pairing"])
    thresholds = _thresholds(config["thresholds"])
    state_key = "state" if live else "shadow"
    prefix = "" if live else "shadow-"
    old_state = Profile(binding.local_id, binding.digest.hex(), prefix + old_generation, models, thresholds)
    if declaration is None and (attach is not None or live):
        declaration = {"positions": {}, "had_hooks": "hooks" in _hook_document(before["hooks"]),
                       "before": _digest(before["hooks"]), "after": _digest(before["hooks"]), "removed": None}
    if (receipt["version"] != (3 if live else 2) or receipt["shadow"] is not (not live) or receipt["uninstalled"] is not False
            or declaration is None or declaration["after"] != _digest(before["hooks"])
            or receipt["bootstrap"] != old_pins or receipt["deployment"] != old_generation
            or config["release"] != release.generation or receipt["binding"] != binding.local_id
            or receipt["state_generation"] != old_state.generation or declaration["removed"] is not None):
        raise UnsafeStore("Installazione o ricevuta di proprietà incoerente")

    state = Record.decode(strict_loads(before[state_key]), old_state.generation, quota_lock, binding.local_id)
    if state.pending:
        raise UnsafeStore("Completa la riconciliazione del lettore prima dell’aggiornamento")

    release_doc["files"]["guard.pyz"] = pins[1]
    config["release"] = Release.decode(release_doc, qualification_only=True).generation
    if attach is not None:
        if not models <= _SHADOW_MODELS:
            raise UnsafeStore("Modelli da verificare")
        config.update(editor=attach[0], editor_id=attach[1])
    new_generation = generation(root, root_fd, config)
    new_state = replace(old_state, provenance_generation=prefix + new_generation)
    updated = receipt | {"deployment": new_generation, "bootstrap": pins,
                         "state_generation": new_state.generation, "hook_timeout": _SHADOW_HOOK_TIMEOUT}
    if live:
        updated["hook_timeout"] = _CURRENT_LIVE_HOOK_TIMEOUT
    elif attach is not None:
        new_state = replace(old_state, provenance_generation=new_generation)
        updated.update(version=3, shadow=False, editor_path=attach[0], editor=attach[1],
                       state_generation=new_state.generation)
        updated["hook_timeout"] = _CURRENT_LIVE_HOOK_TIMEOUT
    owned = ManagedDeployment(root)
    document = _hook_document(before["hooks"])
    new_entries = owned._entries(updated)
    previous_entries = owned._entries(receipt) if receipt["receipt"] is not None else {}
    for event, previous in previous_entries.items():
        groups = document["hooks"].get(event, [])
        index = declaration["positions"][event]
        if groups[index:index + 1] != [previous] or len(groups) != index + 1:
            raise UnsafeStore("Un hook Guard è stato modificato o spostato")
        groups[index] = new_entries[event]
    for event, group in new_entries.items():
        if event not in previous_entries:
            groups = document.setdefault("hooks", {}).setdefault(event, [])
            if group in groups:
                raise UnsafeStore("Dichiarazione già presente senza ricevuta")
            declaration["positions"][event] = len(groups)
            groups.append(group)
    hooks = _json_bytes(document)
    if len(hooks) > MAX_HOOKS:
        raise UnsafeStore("File hook troppo grande")
    updated["receipt"] = declaration | {"after": _digest(hooks)}
    return {
        "reader_config": _QUALIFICATION_READER_CONFIG, "approval": _json_bytes(release_doc),
        "deployment": _json_bytes(config), state_key: before[state_key] if attach else _json_bytes(
            replace(state, cached=None, override=None, failed_at=None).encode(new_state.generation, quota_lock)),
        "control": _json_bytes(updated), "hooks": hooks,
        "bundle": bundle, "launcher": launcher_bytes(root, pins),
    }


def _journal_read(journal, key, limit):
    return Target(journal, key, limit=limit).read()


def _entry_identity(directory, name):
    try:
        info = os.stat(name, dir_fd=directory, follow_symlinks=False)
    except FileNotFoundError:
        return None
    if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid():
        raise UnsafeStore(f"Directory non idonea per la migrazione: {name}")
    return list(_identity(info))


def _prepare_journal(root, root_fd, before, targets, metadata):
    with tempfile.TemporaryDirectory(prefix=".cqg-stage-", dir=root) as work:
        staging = Path(work) / "backup"
        staging.mkdir(mode=0o700)
        with _directory(staging) as directory:
            for key, data in before.items():
                if data is not None:
                    Target(directory, key, limit=targets[key].limit).publish(None, data)
            Target(directory, "plan").publish(None, _json_bytes(metadata))
        with _directory(Path(work)) as parent:
            _publish_new(root_fd, f"{Path(work).name}/backup", PENDING)
            os.fsync(parent)
        os.fsync(root_fd)


def _require_idle():
    result = subprocess.run(["/usr/bin/pgrep", "-u", str(os.getuid()), "-x", "code"],
                            stdout=subprocess.DEVNULL, check=False, timeout=5, env={"PATH": "/usr/bin:/bin"})
    if result.returncode != 1:
        raise UnsafeStore("Chiudi VS Code prima di aggiornare gli hook")


def _init_enforcement(root, root_fd, before, after, shadow):
    # The journal owns this new directory. A replay may only finish the exact
    # initial state. Never transfer shadow observations or an override.
    try:
        os.mkdir("state", mode=0o700, dir_fd=root_fd)
        os.fsync(root_fd)
    except FileExistsError:
        pass
    old = strict_loads(before["control"])
    record = Record.decode(strict_loads(before["shadow"]), old["state_generation"], shadow.lock_id, old["binding"])
    generation = strict_loads(after["control"])["state_generation"]
    with _directory(root / "state") as directory:
        try:
            os.stat("profile.lock", dir_fd=directory, follow_symlinks=False)
        except FileNotFoundError:
            create = True
        else:
            create = False
    with locked(root / "state", 0, create=create) as files:
        initial = replace(record, cached=None, override=None).encode(generation, files.lock_id)
        try:
            current = files.read()
        except FileNotFoundError:
            files.publish(initial)
        else:
            if current != initial:
                raise UnsafeStore("Stato di protezione modificato durante la migrazione")


def upgrade(root, launcher, editor, reader, bundle, pins, revision, confirm, *, enforce=False, live=False):
    """Apply or replay a private write-ahead backup for a single qualified update."""
    if enforce:
        require_production_qualification()
    if live and not enforce:
        raise ValueError("An enforcement upgrade requires enforcement qualification")
    managed = ManagedDeployment(root)
    if (root == reader or root in reader.parents or reader in root.parents
            or reader == editor or reader in editor.parents or editor in reader.parents
            or root == editor or root in editor.parents or editor in root.parents):
        raise UnsafeStore("I profili e l’installazione devono essere indipendenti")
    with ExitStack() as stack:
        root_fd = stack.enter_context(_directory(root))
        control = stack.enter_context(locked(managed.control, 0))
        state_key = "state" if live else "shadow"
        quota = stack.enter_context(locked(root / state_key, 0))
        editor_fd = stack.enter_context(_directory(editor))
        reader_fd = stack.enter_context(_directory(reader))
        packages = stack.enter_context(_directory(root / "packages"))
        bin_fd = stack.enter_context(_directory(launcher.parent, private=False))
        if not enforce:
            _require_idle()
        editor_config = _check_inline_config(editor_fd)
        targets = {
            "reader_config": Target(reader_fd, "config.toml"),
            "approval": Target(root_fd, "cqg-approval.json"),
            "deployment": Target(root_fd, "cqg-deployment.json"),
            state_key: Target(quota.directory, "state.json"),
            "control": Target(control.directory, "state.json"),
            "hooks": Target(editor_fd, "hooks.json", limit=MAX_HOOKS),
            "bundle": Target(packages, "guard.pyz", mode=0o400, limit=4 * 1024 * 1024),
            "launcher": Target(bin_fd, launcher.name, mode=0o700),
        }
        try:
            journal = stack.enter_context(_directory(root / PENDING))
        except FileNotFoundError:
            journal = None
        if journal is None:
            managed._load(control)
            before = {key: target.read() for key, target in targets.items()}
            plugins = _entry_identity(reader_fd, "plugins")
        else:
            before = {key: _journal_read(journal, key, target.limit) for key, target in targets.items()}
            plugins = strict_loads(_journal_read(journal, "plan", 64 * 1024))["plugins"]
        if live and plugins is not None:
            raise UnsafeStore("Livello plugin inatteso nell’installazione enforcement")

        metadata = {"revision": revision, "pins": pins, "plugins": plugins,
                    "directories": [list(_identity(os.fstat(target.directory))) for target in targets.values()],
                    "locks": [list(control.lock_id), list(quota.lock_id)],
                    "editor_config": _digest(editor_config.content),
                    "before": {key: _digest(value) for key, value in before.items()}}
        config = strict_loads(before["deployment"])
        standalone = config["editor"] is None and config["editor_id"] is None
        if (_path(config["reader"]) != reader or _profile_id(config["reader_id"]) != _identity(os.fstat(reader_fd))
                or (standalone and not enforce)
                or (not standalone and (_path(config["editor"]) != editor
                    or _profile_id(config["editor_id"]) != _identity(os.fstat(editor_fd))))):
            raise UnsafeStore("Il profilo registrato è cambiato")
        owner = strict_loads(before["control"])
        if (owner["editor_path"] != config["editor"] or owner["editor"] != config["editor_id"]):
            raise UnsafeStore("La ricevuta indica un altro profilo editor")
        for layer in _UNAPPROVED_PROFILE_LAYERS:
            if layer == "plugins":
                continue
            try:
                os.stat(layer, dir_fd=reader_fd, follow_symlinks=False)
            except FileNotFoundError:
                continue
            raise UnsafeStore(f"Livello inatteso nel lettore: {layer}")

        attach = (str(editor), list(_identity(os.fstat(editor_fd)))) if enforce and not live else None
        after = _replacement(root, root_fd, before, bundle, pins, quota.lock_id, attach=attach, live=live)
        metadata["after"] = {key: _digest(value) for key, value in after.items()}
        for key, target in targets.items():
            if target.read() not in (before[key], after[key]):
                raise UnsafeStore(f"File cambiato durante la migrazione: {target.name}")

        if journal is None:
            if enforce and not live and _entry_identity(root_fd, "state") is not None:
                raise UnsafeStore("Stato di protezione preesistente")
            installed = Release.decode(strict_loads(before["approval"]), qualification_only=True)
            installed.verify(root / "packages")
            if plugins is not None and plugins[0] != os.fstat(root_fd).st_dev:
                raise UnsafeStore("Il backup dei plugin richiede lo stesso filesystem")
            if not confirm(plugins is not None):
                return None
            _require_idle()
            stack.enter_context(_reader_lease(reader_fd))
            _prepare_journal(root, root_fd, before, targets, metadata)
            journal = stack.enter_context(_directory(root / PENDING))
        elif strict_loads(_journal_read(journal, "plan", 64 * 1024)) != metadata:
            raise UnsafeStore("C’è una migrazione in sospeso per un’altra release o un altro profilo")
        else:
            stack.enter_context(_reader_lease(reader_fd, create=False))

        if enforce and not live:
            _init_enforcement(root, root_fd, before, after, quota)
        current = _entry_identity(reader_fd, "plugins")
        saved = _entry_identity(journal, "plugins")
        if plugins is not None and current == plugins and saved is None:
            os.rename("plugins", "plugins", src_dir_fd=reader_fd, dst_dir_fd=journal)
            os.fsync(journal)
            os.fsync(reader_fd)
        elif current is not None or saved != plugins:
            raise UnsafeStore("La directory plugin è cambiata durante l’aggiornamento")
        for key, target in targets.items():
            if key == "hooks" and _check_inline_config(editor_fd) != editor_config:
                raise UnsafeStore("La configurazione VS Code è cambiata durante l’aggiornamento")
            if key == "bundle":
                ReaderProfile.inspect(reader, editor, runtime=RuntimeVersion.ALPHA_10)
                _require_idle()
            target.publish(before[key], after[key])

        deployed = Deployment.load(root)
        deployed._store(deployed.approval, shadow=not enforce, operator=True)
        backup = ".cqg-backup-" + secrets.token_hex(8)
        _publish_new(root_fd, PENDING, backup)
        os.fsync(root_fd)
        return root / backup


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("root", "launcher", "editor", "reader", "bundle"):
        parser.add_argument(name, type=Path)
    parser.add_argument("revision")
    parser.add_argument("python_pin")
    parser.add_argument("guard_pin")
    args = parser.parse_args()

    def confirm(plugins):
        print(f"Release Guard {args.revision}, SHA-256 {args.guard_pin}")
        print("Conservo abbinamento e soglie, salvo un backup e sostituisco solo i quattro hook Guard.")
        print("Conferma dopo aver verificato che il file hooks.json da salvare non contenga credenziali.")
        if plugins:
            print("Sposto la directory plugins del lettore nel backup privato e disattivo i plugin nel lettore.")
        return input("Scrivi AGGIORNA per approvare queste modifiche: ").strip() == "AGGIORNA"

    try:
        with args.bundle.open("rb") as stream:
            bundle = stream.read(4 * 1024 * 1024 + 1)
        backup = upgrade(args.root, args.launcher, args.editor, args.reader, bundle,
                         [args.python_pin, args.guard_pin], args.revision, confirm)
    except (BusyStore, UnsafeStore, OSError, ValueError, TypeError, KeyError, EOFError) as error:
        print(f"Aggiornamento interrotto. {error}", file=sys.stderr)
        return 1
    if backup is None:
        print("Aggiornamento annullato.")
        return 1
    print(f"Aggiornamento completato. Backup privato: {backup}")
    print("Riapri VS Code e approva solo le quattro dichiarazioni Guard nella revisione nativa.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
