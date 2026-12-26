"""Offline deployment preview and operator lifecycle for disposable Linux profiles."""

from dataclasses import replace
import hashlib
import json
import os
from pathlib import Path
import re
import shlex
import secrets
import sys
import tempfile
import tomllib

from ._deployment_files import _require_current, read_private, write_private
from ._files import BusyStore, LockedFiles, UnsafeStore, _check_mount, _identity, locked
from ._json import strict_loads
from ._record import Record
from .app_server import OPERATOR_PREPARATION_TIMEOUT, PREPARATION_TIMEOUT, RuntimeVersion
from .decision import Thresholds, WindowThresholds
from .deployment import Deployment, _SHADOW_MODELS, _SOL_MODEL, require_production_qualification
from .hooks import HookEvent, LEGACY_EVENTS, _CANDIDATE_TOOLS, unavailable_response
from .launcher import BoundReader, ReaderProfile, Release, _directory, check_platform, pinned_file
from .quota import Binding, Failure, PairedBinding, Snapshot, Window, normalize_quota, valid_identifier
from .state_store import Profile, StateStore


_REHEARSAL = re.compile(r"cqg-phase6-[a-z0-9_]{8}")
_HOOK_FILE = f"hook-{RuntimeVersion.ALPHA_17.value}.py"
_MODEL = "cqg-rehearsal"
_SYNTHETIC_USER = "cqg-synthetic-user"
_SYNTHETIC_ACCOUNT = "cqg-synthetic-account"
_WINDOWS = ("five_hour", "weekly")
_DEFAULTS = WindowThresholds()
_DEFAULT_HOOK_TIMEOUT = 8
_SHADOW_HOOK_TIMEOUT = 15
_LIVE_HOOK_TIMEOUT = 20
_CURRENT_LIVE_HOOK_TIMEOUT = 30
_DEPLOYMENT_GATES = (
    "editor integration and native trust", "independent artifact provenance",
    "paired account and runtime qualification", "maintainer and privacy approval",
)
_HOOK_SCRIPT = (
    "import json, sys\n"
    f"responses = {repr({event.value: unavailable_response(event) for event in LEGACY_EVENTS})}\n"
    "print(json.dumps(responses[sys.argv[1]]))\n"
).encode()


def _json_bytes(value) -> bytes:
    return (json.dumps(value, ensure_ascii=True, allow_nan=False, separators=(",", ":"), sort_keys=True) + "\n").encode()


def _digest(content: bytes | None) -> str:
    return "absent" if content is None else hashlib.sha256(content).hexdigest()


def _dir_id(path: Path) -> list[int]:
    with _directory(path) as fd:
        return list(_identity(os.fstat(fd)))


def _threshold_values(thresholds: WindowThresholds) -> dict:
    return {name: vars(getattr(thresholds, name)) for name in _WINDOWS}


def _thresholds(data: object) -> WindowThresholds:
    if not isinstance(data, dict) or set(data) != set(_WINDOWS):
        raise ValueError("Invalid threshold windows")
    if any(not isinstance(value, dict) or set(value) != {"warning", "checkpoint", "suspension"} for value in data.values()):
        raise ValueError("Invalid thresholds")
    return WindowThresholds(**{name: Thresholds(**data[name]) for name in _WINDOWS})


def _hook_entries(command: str, *, tools: frozenset[str] = frozenset({"apply_patch"}), shadow=False,
                  timeout=_DEFAULT_HOOK_TIMEOUT, extended=False) -> dict:
    declarations = {}
    for event in (HookEvent if extended else LEGACY_EVENTS):
        handler = {"type": "command", "command": f"{command} {event.value}", "timeout": timeout}
        group = {"hooks": [handler]}
        if event is HookEvent.PRE_TOOL_USE and not shadow:
            handler["onFailure"] = "block"
        if not extended and event in (HookEvent.PRE_TOOL_USE, HookEvent.POST_TOOL_USE):
            group["matcher"] = "^apply_patch$" if tools == {"apply_patch"} else "^(" + "|".join(sorted(tools)) + ")$"
        declarations[event.value] = group
    return declarations


def _check_inline_config(editor: int):
    config = read_private(editor, "config.toml")
    if config.content is None:
        return config
    parsed = tomllib.loads(config.content.decode())
    features = parsed.get("features", {})
    hooks = parsed.get("hooks", {})
    # Native hook review state is owned by Codex. Accept its known receipt
    # fields, but refuse inline declarations and unknown configuration fields.
    if not isinstance(hooks, dict) or set(hooks) - {"state"}:
        raise UnsafeStore("Competing inline hook configuration")
    trust = hooks.get("state", {})
    if not isinstance(trust, dict) or any(
        not re.fullmatch(r"/[^\n]+:[a-z_]+:[0-9]+:[0-9]+", key)
        or not isinstance(receipt, dict) or not receipt or set(receipt) - {"trusted_hash", "enabled"}
        or ("enabled" in receipt and type(receipt["enabled"]) is not bool)
        or ("trusted_hash" in receipt and (not isinstance(receipt["trusted_hash"], str)
            or not re.fullmatch(r"sha256:[a-f0-9]{64}", receipt["trusted_hash"])))
        for key, receipt in trust.items()
    ):
        raise UnsafeStore("Unrecognized native hook trust state")
    if not isinstance(features, dict) or any(
        features.get(key, True) is not True for key in ("hooks", "codex_hooks")
    ):
        raise UnsafeStore("Competing inline hook configuration or disabled hooks")
    return config


def _native_hook_identity(event, group):
    """Identity for CQG's single synchronous command, verified with hooks/list.

    This is the 0.176.0-alpha.10 normalized declaration format, restricted to
    the groups generated by _managed_entries. It is a read-only diagnostic.
    """
    label = re.sub(r"(?<!^)(?=[A-Z])", "_", event).lower()
    handler = {**group["hooks"][0], "async": False}
    identity = {"event_name": label, "hooks": [handler]}
    if "matcher" in group:
        identity["matcher"] = group["matcher"]
    encoded = json.dumps(identity, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode()
    return label, "sha256:" + hashlib.sha256(encoded).hexdigest()


def _hook_document(content: bytes | None) -> dict:
    parsed = {} if content is None else strict_loads(content)
    if not isinstance(parsed, dict) or not isinstance(parsed.get("hooks", {}), dict):
        raise UnsafeStore("Invalid hooks.json structure")
    if any(not isinstance(groups, list) or any(not isinstance(group, dict) for group in groups)
           for groups in parsed.get("hooks", {}).values()):
        raise UnsafeStore("Invalid native hook groups")
    return parsed


# Native trust pins this short bootstrap and both digests in the command itself.
_BOOTSTRAP = """
import hashlib, os, stat, sys
python_pin, bundle_pin, bundle_path = sys.argv[1:4]
with open("/proc/self/exe", "rb") as interpreter:
    if hashlib.file_digest(interpreter, "sha256").hexdigest() != python_pin:
        sys.exit(1)
fd = os.open(bundle_path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
with os.fdopen(fd, "rb") as source:
    info = os.fstat(fd)
    if not stat.S_ISREG(info.st_mode) or info.st_size > 4194304:
        sys.exit(1)
    data = source.read(4194305)
if len(data) != info.st_size or hashlib.sha256(data).hexdigest() != bundle_pin:
    sys.exit(1)
with os.fdopen(os.memfd_create("cqg-bundle"), "w+b") as archive:
    archive.write(data)
    archive.flush()
    sys.path.insert(0, "/proc/self/fd/" + str(archive.fileno()))
    from codex_quota_guard.__main__ import main
    sys.exit(main(sys.argv[4:]))
"""


def _bootstrap_pins(release):
    files = dict(release.files)
    return [files["python3"], files["guard.pyz"]]


def _managed_entries(root, approval, shadow, pins=None, *, timeout=_DEFAULT_HOOK_TIMEOUT, extended=False):
    packages = root / "packages"
    argv = [str(packages / "python3"), "-I", "-S", str(packages / "guard.pyz"), "hook",
            "--deployment", str(root), "--approval", approval]
    if shadow:
        argv.append("--shadow")
    if pins is None:
        # Original declaration format is retained solely for matching old rollback receipts.
        return _hook_entries(shlex.join(argv), tools=frozenset({"Bash", "apply_patch"}), shadow=shadow)
    command = shlex.join(["/usr/bin/python3",
                          "-I", "-S", "-c", _BOOTSTRAP, *pins, *argv[3:]])
    entries = _hook_entries(command, tools=_CANDIDATE_TOOLS, shadow=shadow, timeout=timeout, extended=extended)
    for event in (HookEvent if extended else LEGACY_EVENTS):
        handler = entries[event.value]["hooks"][0]
        if shadow:
            fallback_response = {}
        elif extended and timeout == _CURRENT_LIVE_HOOK_TIMEOUT:
            fallback_response = unavailable_response(event, "Codex Quota Guard: hook launcher failed (technical bootstrap error). Check cqg status.")
        else:
            fallback_response = unavailable_response(event)
        fallback = shlex.quote(_json_bytes(fallback_response).decode().strip())
        # Only the small, reviewed adapter response is captured. Handle a silent child,
        # including a successful exit before Python could write a native decision.
        if shadow:
            script = handler["command"] + ' >/dev/null; printf "%s" "{}"'
        else:
            script = (
                'if reply=$(' + handler["command"] + '); then case "$reply" in '
                '*[![:space:]]*) printf "%s" "$reply"; exit $?;; esac; fi; printf "%s" ' + fallback
            )
        handler["command"] = shlex.join(["/usr/bin/env", "-i", "PATH=/usr/bin:/bin", "/bin/sh", "-c", script])
    return entries


def preview_deployment(editor: Path | None, reader: Path | None, review: Path | None) -> dict:
    """Inspect candidate profiles and packages without changing editor configuration."""
    check_platform()
    if (editor is None) != (reader is None):
        raise ValueError("Specify both the editor and dedicated reader profile")
    report = {"armed": False, "production_installation": "blocked", "required": list(_DEPLOYMENT_GATES),
              "profile_reused": False, "artifacts_match_review": False}
    if editor is not None:
        if review is None:
            ReaderProfile.inspect(reader, editor)
        with _directory(editor) as fd:
            _check_inline_config(fd)
            _hook_document(read_private(fd, "hooks.json").content)
        report["profile_reused"] = True
        report["target"] = str(editor / "hooks.json")
    if review is not None:
        with _directory(review) as directory:
            data = read_private(directory, "cqg-approval.json").content
            configured = read_private(directory, "cqg-deployment.json").content is not None
        if data is None:
            raise UnsafeStore("Reviewed release record is missing")
        release = Release.decode(strict_loads(data), qualification_only=True)
        if editor is not None:
            ReaderProfile.inspect(reader, editor, runtime=release.runtime)
        release.verify(review / "packages")
        report["artifacts_match_review"] = True
        report["release_generation"] = release.generation
        if configured:
            deployment = Deployment.load(review)
            if editor is None or deployment.editor != editor or deployment.reader.profile.path != reader:
                raise UnsafeStore("Select the profiles recorded in the deployment")
            if deployment.reader.release.runtime is RuntimeVersion.ALPHA_10:
                report["candidate_declarations"] = _managed_entries(
                    review, deployment.approval, False, _bootstrap_pins(release),
                    extended=True, timeout=_CURRENT_LIVE_HOOK_TIMEOUT,
                )
            report["shadow_declarations"] = _managed_entries(
                review, deployment.approval, True, _bootstrap_pins(release), timeout=_SHADOW_HOOK_TIMEOUT,
            )
    return report


class Rehearsal:
    """One project-independent synthetic installation. All writable paths are internal."""

    def __init__(self, path: Path):
        check_platform()
        if path.parent != Path("/tmp") or not _REHEARSAL.fullmatch(path.name):
            raise UnsafeStore("Use a disposable directory returned by setup --rehearsal")
        self.path = path
        self.editor = path / "editor"
        self.quota = path / "quota"
        self.control = path / "control"

    @classmethod
    def create(cls):
        check_platform()
        rehearsal = cls(Path(tempfile.mkdtemp(prefix="cqg-phase6-", dir="/tmp")))
        for directory in (rehearsal.control, rehearsal.editor, rehearsal.quota):
            directory.mkdir(mode=0o700)
        interpreter = Path(sys.executable).resolve(strict=True)
        with interpreter.open("rb") as stream:
            interpreter_digest = hashlib.file_digest(stream, "sha256").hexdigest()
        pairing = PairedBinding.pair(Binding("rehearsal", _SYNTHETIC_USER, _SYNTHETIC_ACCOUNT, frozenset({_MODEL})))
        record = {
            "version": 1, "editor": _dir_id(rehearsal.editor), "quota": _dir_id(rehearsal.quota),
            "interpreter": str(interpreter), "interpreter_digest": interpreter_digest,
            "thresholds": _threshold_values(_DEFAULTS), "next_thresholds": None,
            "pairing": pairing.record(),
            "receipt": None, "uninstalled": False,
        }
        with _directory(rehearsal.path) as directory:
            write_private(directory, _HOOK_FILE, read_private(directory, _HOOK_FILE), _HOOK_SCRIPT, lambda: None)
        rehearsal._verify_artifacts(record)
        rehearsal._store(record).initialize()
        with locked(rehearsal.control, 1, create=True) as files:
            files.publish(record)
        return rehearsal

    def _verify_artifacts(self, record: dict) -> None:
        interpreter = Path(record["interpreter"])
        if interpreter != Path(sys.executable).resolve(strict=True):
            raise UnsafeStore("Interpreter upgrade requires a new reviewed preview")
        with (
            pinned_file(interpreter, record["interpreter_digest"], elf=True),
            pinned_file(self.path / _HOOK_FILE, _digest(_HOOK_SCRIPT)),
        ):
            pass

    def _load(self, files: LockedFiles) -> dict:
        record = files.read()
        if (
            not isinstance(record, dict)
            or set(record) != {"version", "editor", "quota", "interpreter", "interpreter_digest",
                               "thresholds", "next_thresholds", "pairing", "receipt", "uninstalled"}
            or type(record["version"]) is not int or record["version"] != 1
            or type(record["uninstalled"]) is not bool
            or not isinstance(record["interpreter"], str) or not Path(record["interpreter"]).is_absolute()
            or not isinstance(record["interpreter_digest"], str)
            or not re.fullmatch(r"[a-f0-9]{64}", record["interpreter_digest"])
            or record["editor"] != _dir_id(self.editor)
            or record["quota"] != _dir_id(self.quota)
        ):
            raise UnsafeStore("Invalid rehearsal record or replaced directory")
        _thresholds(record["thresholds"])
        self._binding(record)
        if record["next_thresholds"] is not None:
            _thresholds(record["next_thresholds"])
        receipt = record["receipt"]
        if receipt is not None:
            if (
                not isinstance(receipt, dict)
                or set(receipt) != {"before", "after", "removed", "had_hooks", "positions"}
                or any(not isinstance(receipt[key], str) or not re.fullmatch(r"(?:[a-f0-9]{64}|absent)", receipt[key])
                       for key in ("before", "after"))
                or (receipt["removed"] is not None and
                    (not isinstance(receipt["removed"], str) or not re.fullmatch(r"(?:[a-f0-9]{64}|absent)", receipt["removed"])))
                or type(receipt["had_hooks"]) is not bool
                or not isinstance(receipt["positions"], dict)
                or set(receipt["positions"]) != {event.value for event in LEGACY_EVENTS}
                or any(type(index) is not int or index < 0 for index in receipt["positions"].values())
            ):
                raise UnsafeStore("Invalid hook ownership receipt")
        return record

    @staticmethod
    def _binding(record):
        return PairedBinding.from_record("rehearsal", frozenset({_MODEL}), record["pairing"])

    def _store(self, record, sample=None):
        binding = self._binding(record)

        def read(model):
            if sample is None:
                return Failure.MISSING
            now = store.clock().wall
            bucket = {"limitId": "codex"}
            for slot, window, used in zip(("primary", "secondary"), Window, sample):
                bucket[slot] = {"windowDurationMins": window.value, "usedPercent": used,
                                "resetsAt": int(now) + window.value * 60}
            result = {"accountId": _SYNTHETIC_ACCOUNT, "ordinaryUsageAllowed": True, "rateLimits": bucket}
            return normalize_quota(result, binding, now, user=_SYNTHETIC_USER)

        profile = Profile(binding.local_id, binding.digest.hex(), record["interpreter_digest"], binding.models,
                          _thresholds(record["thresholds"]))
        store = StateStore(self.quota, profile, read)
        return store

    def _entries(self, record):
        return _hook_entries(shlex.join([record["interpreter"], "-I", "-S", str(self.path / _HOOK_FILE)]))

    def _verify_editor(self, files, record, editor):
        files.verify_state()
        if record["editor"] != _dir_id(self.editor) or tuple(record["editor"]) != _identity(os.fstat(editor)):
            raise UnsafeStore("Editor target was replaced")

    def _plan(self, record, editor):
        config = _check_inline_config(editor)
        original = read_private(editor, "hooks.json")
        document = _hook_document(original.content)
        had_hooks = "hooks" in document
        entries = self._entries(record)
        hooks = document.setdefault("hooks", {})
        positions = {}
        for event, group in entries.items():
            groups = hooks.setdefault(event, [])
            if group in groups:
                raise UnsafeStore("A matching declaration already exists without ownership")
            positions[event] = len(groups)
            groups.append(group)
        data = _json_bytes(document)
        token = _digest(_json_bytes([
            str(self.path), record["editor"], original.fingerprint, _digest(original.content),
            _digest(data), config.fingerprint, _digest(config.content),
            record.get("interpreter_digest"), _digest(_HOOK_SCRIPT), record.get("state_generation"),
        ]))
        summary = {
            "armed": False, "directory": str(self.path), "target": str(self.editor / "hooks.json"),
            "declarations": entries, "scope": "user-level declarations",
            "native_trust": "untouched", "approval": token, "installed": False,
        }
        return config, original, data, positions, had_hooks, summary

    def setup(self, approval: str | None = None) -> dict:
        with locked(self.control, 1) as files, _directory(self.editor) as editor:
            record = self._load(files)
            self._verify_editor(files, record, editor)
            if record["uninstalled"] or record["receipt"] is not None:
                raise UnsafeStore("Use status or disable before requesting another installation")
            self._verify_artifacts(record)
            config, original, data, positions, had_hooks, summary = self._plan(record, editor)
            token = summary["approval"]
            if approval is None:
                return summary
            if approval != token:
                raise UnsafeStore("Preview changed. Review it again before applying")
            before, after = _digest(original.content), _digest(data)
            # Save the inverse operation before publishing. Keep the original bytes only in memory.
            record["receipt"] = {"before": before, "after": after, "removed": None,
                                 "had_hooks": had_hooks, "positions": positions}
            files.publish(record)

            def verify():
                self._verify_editor(files, record, editor)
                self._verify_artifacts(record)
                if _check_inline_config(editor) != config:
                    raise UnsafeStore("Editor configuration changed since preview")

            try:
                write_private(editor, "hooks.json", original, data, verify)
            except (OSError, UnsafeStore):
                current = read_private(editor, "hooks.json")
                if _digest(current.content) == after:
                    write_private(editor, "hooks.json", current, original.content,
                                  lambda: self._verify_editor(files, record, editor))
                    current = read_private(editor, "hooks.json")
                if _digest(current.content) == before:
                    record["receipt"] = None
                    files.publish(record)
                raise
            summary["installed"] = True
            return summary

    def _remove_entries(self, files, record, editor):
        receipt = record["receipt"]
        if receipt is None:
            return
        original = read_private(editor, "hooks.json")
        current = _digest(original.content)
        if current not in (receipt["before"], receipt["removed"]):
            document = _hook_document(original.content)
            hooks = document.get("hooks", {})
            for event, group in self._entries(record).items():
                groups = hooks.get(event, [])
                if len(groups) != receipt["positions"][event] + 1 or groups[-1] != group:
                    raise UnsafeStore("Owned hook moved or changed, or removal would reindex unrelated hooks")
            for event, index in receipt["positions"].items():
                hooks[event].pop()
                if not index:
                    del hooks[event]
            if not hooks and not receipt["had_hooks"]:
                document.pop("hooks")
            data = _json_bytes(document) if document or receipt["before"] != "absent" else None
            record["receipt"]["removed"] = _digest(data)
            files.publish(record)
            write_private(editor, "hooks.json", original, data, lambda: self._verify_editor(files, record, editor))
        record["receipt"] = None
        files.publish(record)

    def disable(self, *, uninstall=False) -> dict:
        with locked(self.control, 1) as files, _directory(self.editor) as editor:
            record = self._load(files)
            self._verify_editor(files, record, editor)
            self._remove_entries(files, record, editor)
            if uninstall:
                record["uninstalled"] = True
                files.publish(record)
                self._uninstall_owned(files, record)
        return {"armed": False, "installed": False, "uninstalled": record["uninstalled"]}

    def _uninstall_owned(self, files, record):
        with _directory(self.path) as directory:
            original = read_private(directory, _HOOK_FILE)
            if original.content is not None and original.content != _HOOK_SCRIPT:
                raise UnsafeStore("Staged hook changed. Remove it manually after inspection")
            write_private(directory, _HOOK_FILE, original, None, files.verify_state)
        with locked(self.quota, 1) as quota_files:
            existing = read_private(quota_files.directory, "state.json")
            if existing.content is not None:
                # A partially completed threshold change can leave either approved generation.
                data = strict_loads(existing.content)
                store = self._store(record)
                candidates = [store.profile.generation]
                if record["next_thresholds"] is not None:
                    next_record = record | {"thresholds": record["next_thresholds"]}
                    candidates.append(self._store(next_record).profile.generation)
                if not isinstance(data, dict) or data.get("generation") not in candidates:
                    raise UnsafeStore("Quota record has unknown ownership")
                Record.decode(data, data["generation"], quota_files.lock_id, store.profile.binding_id)
                write_private(quota_files.directory, "state.json", existing, None, quota_files.verify)

    def status(self) -> dict:
        with locked(self.control, 1) as files, _directory(self.editor) as editor:
            record = self._load(files)
            self._verify_editor(files, record, editor)
            deployment = "uninstalled" if record["uninstalled"] else "unarmed"
            receipt = record["receipt"]
            thresholds = record["thresholds"]
            result = {"armed": False, "deployment": deployment, "installed": False, "thresholds": thresholds}
            if receipt is not None:
                current = _digest(read_private(editor, "hooks.json").content)
                result["configuration"] = "matching" if current == receipt["after"] else "changed_or_pending"
                result["installed"] = current == receipt["after"]
            if not record["uninstalled"]:
                try:
                    self._verify_artifacts(record)
                except (OSError, UnsafeStore):
                    result["deployment"] = "reapproval_required"
                if record["next_thresholds"] is not None:
                    result["threshold_update_pending"] = True
                else:
                    result["quota"] = self._store(record).status()
            return result

    def _finish_thresholds(self, files, record):
        if record["next_thresholds"] is not None:
            self._store(record).change_thresholds(_thresholds(record["next_thresholds"]))
            record["thresholds"] = record["next_thresholds"]
            record["next_thresholds"] = None
            files.publish(record)

    def operate(self, command, *, sample=None, window=None, values=None) -> dict:
        with locked(self.control, 1) as files:
            record = self._load(files)
            if record["uninstalled"]:
                raise UnsafeStore("Rehearsal was uninstalled")
            self._verify_artifacts(record)
            self._finish_thresholds(files, record)
            if command == "thresholds":
                proposed = record["thresholds"] | {window: vars(Thresholds(*values))}
                _thresholds(proposed)
                if proposed != record["thresholds"]:
                    if self._store(record).status()["refresh_in_progress"]:
                        raise UnsafeStore("Reconcile the unfinished reader before changing thresholds")
                    record["next_thresholds"] = proposed
                    files.publish(record)
                    self._finish_thresholds(files, record)
                return {"armed": False, "thresholds": record["thresholds"]}
            if (command not in ("refresh", "resume") or not isinstance(sample, (tuple, list)) or len(sample) != 2
                    or any(type(item) is not int or not 0 <= item <= 100 for item in sample)):
                raise ValueError("Require two explicit synthetic percentages between 0 and 100")
            store = self._store(record, sample)
            outcome = store.refresh(_MODEL) if command == "refresh" else store.recover(_MODEL)
            decision = outcome.decision
            return {
                "armed": False, "state": decision.state.value, "observation": decision.observation.value,
                "failure": decision.failure.value if decision.failure else None,
                "synthetic_allows_operation": decision.allows_operation,
            }


class _Enrollment:
    models = _SHADOW_MODELS

    def __init__(self):
        self.local_id = secrets.token_hex(16)
        self.pair = None

    def check_user(self, user):
        if not valid_identifier(user):
            raise ValueError("Invalid enrollment identity")

    def check_account(self, user, account):
        self.pair = PairedBinding.pair(Binding(self.local_id, user, account, self.models))


class ManagedDeployment(Rehearsal):
    """Reuse the reviewed hook transaction for a version-bound production deployment."""

    def __init__(self, path: Path):
        check_platform()
        self.path = path
        self.control = path / "control"
        self.editor = None

    def enroll(self, editor, reader, *, confirm_pairing=False, reviewed_release=None):
        """Pair the dedicated reader after the operator confirms the intended account."""
        if any(self.path == path or self.path in path.parents or path in self.path.parents
               for path in (editor, reader) if path is not None):
            raise UnsafeStore("Deployment and profiles must be independent")
        separation = editor if editor is not None else Path.home() / ".codex"
        if reader == separation or reader in separation.parents or separation in reader.parents:
            raise UnsafeStore("Require an independent dedicated reader profile")
        report = preview_deployment(editor, reader, self.path) if editor is not None else None
        with _directory(self.path) as root, _directory(self.path / "home"):
            _check_mount(root, require_disk=True)
            original = read_private(root, "cqg-deployment.json")
            if original.content is not None:
                raise UnsafeStore("A deployment is already enrolled")
            review = read_private(root, "cqg-approval.json")
            release = Release.decode(strict_loads(review.content), qualification_only=True)
            if (release.runtime is not RuntimeVersion.ALPHA_10
                    or (report is not None and release.generation != report["release_generation"])):
                raise UnsafeStore("Enrollment requires the qualified release")
            if report is None:
                release.verify(self.path / "packages")
            dedicated = ReaderProfile.inspect(reader, editor, runtime=release.runtime)
            editor_id = _dir_id(editor) if editor is not None else None
            if not confirm_pairing:
                return {"armed": False, "models": sorted(_SHADOW_MODELS), "release_generation": release.generation,
                        "reader": str(reader), "editor": str(editor) if editor is not None else None,
                        "authorization": "Confirm the intended ChatGPT user, billing workspace and codex meter "
                                         "and consent to one read and local salted pairing"}
            require_production_qualification(shadow=True)
            if reviewed_release != release.generation:
                raise UnsafeStore("Confirm the independently reviewed release generation before pairing")
            enrollment = _Enrollment()
            preparation = OPERATOR_PREPARATION_TIMEOUT if editor is None else PREPARATION_TIMEOUT
            observed = BoundReader(release, self.path / "packages", dedicated, self.path / "home",
                                   enrollment, preparation_timeout=preparation)(_SOL_MODEL)
            if not isinstance(observed, Snapshot) or enrollment.pair is None:
                raise UnsafeStore("Could not verify the account and quota for enrollment")
            record = {"version": 1, "release": release.generation, "editor": str(editor) if editor is not None else None,
                      "editor_id": editor_id,
                      "reader": str(reader), "reader_id": list(dedicated.directory_id), "models": sorted(enrollment.models),
                      "local_id": enrollment.local_id, "pairing": enrollment.pair.record(),
                      "thresholds": _threshold_values(_DEFAULTS)}

            def verify():
                dedicated.verify()
                if ((editor is not None and _dir_id(editor) != editor_id)
                        or read_private(root, "cqg-approval.json") != review):
                    raise UnsafeStore("Enrollment target or release changed")

            write_private(root, "cqg-deployment.json", original, _json_bytes(record), verify)
        return {"armed": False, "enrolled": True}

    def _entries(self, record):
        return _managed_entries(self.path, record["deployment"], record["shadow"], record.get("bootstrap"),
                                timeout=record.get("hook_timeout", _LIVE_HOOK_TIMEOUT if record["version"] == 3 else _DEFAULT_HOOK_TIMEOUT),
                                extended=record["version"] == 3)

    def _load(self, files: LockedFiles) -> dict:
        record = files.read()
        if (
            not isinstance(record, dict) or set(record) - {"bootstrap", "hook_timeout"} != {
                "version", "editor_path", "editor", "deployment", "shadow", "binding",
                "state_generation", "receipt", "uninstalled",
            }
            or type(record["version"]) is not int or record["version"] not in (1, 2, 3)
            or (record["version"] == 3 and record["shadow"] is not False)
            or ("hook_timeout" in record and (
                type(record["hook_timeout"]) is not int
                or (record["version"], record["shadow"], record["hook_timeout"]) not in (
                    (2, True, _SHADOW_HOOK_TIMEOUT), (3, False, _CURRENT_LIVE_HOOK_TIMEOUT))
            ))
            or ("bootstrap" in record) != (record["version"] >= 2)
            or ("bootstrap" in record and (not isinstance(record["bootstrap"], list)
                or len(record["bootstrap"]) != 2 or any(not isinstance(pin, str) or not re.fullmatch(r"[a-f0-9]{64}", pin)
                                                        for pin in record["bootstrap"])))
            or any(type(record[field]) is not bool for field in ("shadow", "uninstalled"))
            or any(not isinstance(record[field], str) or not re.fullmatch(r"[a-f0-9]{64}", record[field])
                   for field in ("deployment", "state_generation"))
            or not valid_identifier(record["binding"])
        ):
            raise UnsafeStore("Invalid managed deployment receipt")
        if record["editor_path"] is None:
            if (record["version"] != 2 or not record["shadow"] or record["editor"] is not None
                    or record["receipt"] is not None or "hook_timeout" in record):
                raise UnsafeStore("Invalid standalone observation receipt")
            return record
        if (not isinstance(record["editor_path"], str)
                or not isinstance(record["editor"], list) or len(record["editor"]) != 2
                or any(type(part) is not int or part < 0 for part in record["editor"])):
            raise UnsafeStore("Invalid recorded editor path")
        editor = Path(record["editor_path"])
        if not editor.is_absolute() or editor.as_posix() != record["editor_path"] or ".." in editor.parts:
            raise UnsafeStore("Invalid recorded editor path")
        if self.editor is not None and self.editor != editor:
            raise UnsafeStore("Recorded editor target changed")
        self.editor = editor
        self._verify_receipt(record["receipt"], extended=record["version"] == 3)
        return record

    @staticmethod
    def _verify_receipt(receipt, *, extended=False):
        if receipt is None:
            return
        if (
            not isinstance(receipt, dict)
            or set(receipt) != {"before", "after", "removed", "had_hooks", "positions"}
            or any(not isinstance(receipt[key], str) or not re.fullmatch(r"(?:[a-f0-9]{64}|absent)", receipt[key])
                   for key in ("before", "after"))
            or (receipt["removed"] is not None
                and (not isinstance(receipt["removed"], str)
                     or not re.fullmatch(r"(?:[a-f0-9]{64}|absent)", receipt["removed"])))
            or type(receipt["had_hooks"]) is not bool
            or not isinstance(receipt["positions"], dict)
            or set(receipt["positions"]) != {event.value for event in (HookEvent if extended else LEGACY_EVENTS)}
            or any(type(index) is not int or index < 0 for index in receipt["positions"].values())
        ):
            raise UnsafeStore("Invalid hook ownership receipt")

    def _verify_artifacts(self, record):
        deployment = Deployment.load(self.path)
        if deployment.approval != record["deployment"] or deployment.editor != self.editor:
            raise UnsafeStore("Deployment changed. Remove matching hooks and review a new deployment")
        deployment.reader.release.verify(deployment.reader.packages)

    def setup(self, approval: str | None = None, *, shadow=False) -> dict:
        if approval is not None:
            require_production_qualification(shadow=shadow)
        deployment = Deployment.load(self.path)
        if approval is not None and deployment.reader.release.runtime is not RuntimeVersion.ALPHA_10:
            raise UnsafeStore("Only the qualified runtime can be installed")
        self.editor = deployment.editor
        standalone = self.editor is None
        if standalone and not shadow:
            raise UnsafeStore("Standalone setup requires shadow mode")
        deployment.reader.release.verify(deployment.reader.packages)
        store = deployment._store(deployment.approval, shadow=shadow, operator=standalone)
        with _directory(self.path) as root:
            _check_mount(root, require_disk=True)
            try:
                os.stat("control", dir_fd=root, follow_symlinks=False)
            except FileNotFoundError:
                record = {
                    "version": 2 if shadow else 3, "bootstrap": _bootstrap_pins(deployment.reader.release),
                    "editor_path": None if standalone else str(self.editor),
                    "editor": None if standalone else _dir_id(self.editor),
                    "deployment": deployment.approval, "shadow": shadow, "binding": store.profile.binding_id,
                    "state_generation": store.profile.generation, "receipt": None, "uninstalled": False,
                }
                if shadow and not standalone:
                    record["hook_timeout"] = _SHADOW_HOOK_TIMEOUT
                elif not shadow:
                    record["hook_timeout"] = _CURRENT_LIVE_HOOK_TIMEOUT
                if standalone:
                    summary = {"approval": _digest(_json_bytes(record)), "hooks": False}
                else:
                    with _directory(self.editor) as editor:
                        _, _, _, _, _, summary = self._plan(record, editor)
                if approval is None:
                    return summary | {"shadow": shadow}
                if approval != summary["approval"]:
                    raise UnsafeStore("Preview changed. Review it again before applying")
                try:
                    os.stat(store.directory.name, dir_fd=root, follow_symlinks=False)
                except FileNotFoundError:
                    pass
                else:
                    raise UnsafeStore("State already exists. Review the existing state before installation")
                os.mkdir("control", mode=0o700, dir_fd=root)
                os.mkdir(store.directory.name, mode=0o700, dir_fd=root)
                os.fsync(root)
                store.initialize()
                with locked(self.control, 1, create=True) as files:
                    files.publish(record)
            else:
                with locked(self.control, 1) as files:
                    existing = self._load(files)
                    if existing["version"] != (2 if shadow else 3) or existing["bootstrap"] != _bootstrap_pins(deployment.reader.release):
                        raise UnsafeStore("Prepare a newly reviewed deployment after rollback")
                    if existing["shadow"] != shadow:
                        raise UnsafeStore("Use a separate reviewed deployment for a different mode")
                    if existing["version"] == 3 and approval is not None and not existing["receipt"]:
                        self._revoke(existing)
                    if standalone:
                        if existing["uninstalled"] or existing["deployment"] != deployment.approval:
                            raise UnsafeStore("Standalone deployment is disabled or changed")
                        return {"shadow": True, "observer_ready": True, "hooks": False}
        if standalone:
            return {"shadow": True, "observer_ready": True, "hooks": False}
        return super().setup(approval) | {"shadow": shadow}

    def _hook_status(self, files, record):
        result = {"hooks": "absent", "native_trust": "unverified"}
        receipt = record["receipt"]
        if receipt is None:
            if record["version"] == 3:
                result["native_trust"] = "not_installed"
            return result
        try:
            with _directory(self.editor) as editor:
                self._verify_editor(files, record, editor)
                config = _check_inline_config(editor)
                current = read_private(editor, "hooks.json")
                if _digest(current.content) != receipt["after"]:
                    return result | {"hooks": "changed"}
                result["hooks"] = "matching"
                if record["version"] != 3:
                    return result
                groups = _hook_document(current.content)["hooks"]
                parsed = tomllib.loads(config.content.decode()) if config.content else {}
                states = parsed.get("hooks", {}).get("state", {})
                pending, disabled = [], []
                for event, group in self._entries(record).items():
                    position = receipt["positions"][event]
                    if groups.get(event, [])[position:position + 1] != [group]:
                        raise UnsafeStore("Owned declaration does not match")
                    label, digest = _native_hook_identity(event, group)
                    native = states.get(f"{self.editor / 'hooks.json'}:{label}:{position}:0", {})
                    if native.get("enabled") is False:
                        disabled.append(event)
                    elif native.get("trusted_hash") != digest:
                        pending.append(event)
                _require_current(editor, "config.toml", config)
                _require_current(editor, "hooks.json", current)
                self._verify_editor(files, record, editor)
                state = "recorded"
                if pending:
                    state = "pending"
                elif disabled:
                    state = "disabled"
                return result | {"native_trust": state, "native_trust_pending": pending,
                                 "native_trust_disabled": disabled}
        except (UnsafeStore, OSError, ValueError, KeyError, RecursionError):
            return {"hooks": "unavailable", "native_trust": "unverified"}

    def native_hook_status(self):
        """Read the approved user profile independently of the quota reader."""
        with locked(self.control, 1) as files:
            record = self._load(files)
            if record["version"] != 3 or record["uninstalled"]:
                return {"native_trust": "not_installed"}
            return self._hook_status(files, record)

    def status(self) -> dict:
        with locked(self.control, 1) as files:
            record = self._load(files)
            result = self._hook_status(files, record)
        hooks = result["hooks"]
        result.update(installed=hooks == "matching", shadow=record["shadow"], uninstalled=record["uninstalled"])
        if record["version"] == 3:
            result["events"] = list(self._entries(record)) if hooks == "matching" else []
        if not record["uninstalled"]:
            result["configuration"] = "matching" if hooks in ("matching", "absent") else "changed_or_pending"
            try:
                store = Deployment.load(self.path, verify_editor=not record["shadow"])._store(
                    record["deployment"], shadow=record["shadow"], operator=True,
                )
                if record["state_generation"] != store.profile.generation:
                    raise UnsafeStore("Managed quota configuration changed")
                result["quota"] = store.status(shadow=record["shadow"])
                result["observer_ready"] = record["shadow"]
            except BusyStore:
                result["quota_failure"] = Failure.STORE_BUSY.value
            except TimeoutError:
                result["quota_failure"] = Failure.TIMEOUT.value
            except (UnsafeStore, OSError, ValueError):
                result["configuration"] = "unavailable_or_reapproval_required"
                result["quota_failure"] = Failure.UNSAFE_STATE.value
        return result

    def live_store(self, *, operator=False):
        """Keep the management lock out of the reader RPC and integrity pass."""
        with locked(self.control, 1) as files:
            record = self._load(files)
            require_production_qualification()
            if record["version"] != 3 or record["uninstalled"] or record["receipt"] is None:
                raise UnsafeStore("Serve una configurazione CQG con protezioni installate")
        deployment = Deployment.load(self.path, verify_editor=False)
        if deployment.reader.release.runtime is not RuntimeVersion.ALPHA_10:
            raise UnsafeStore("Runtime requires requalification")
        store = deployment._store(record["deployment"], operator=operator)
        if store.profile.generation != record["state_generation"]:
            raise UnsafeStore("Complete the pending configuration change")
        return store

    def _revoke(self, record):
        # Revocation must work even when reader verification is unavailable.
        with locked(self.path / "state", 6) as state:
            current = Record.decode(state.read(), record["state_generation"], state.lock_id, record["binding"])
            if current.override:
                state.publish(replace(current, override=None).encode(record["state_generation"], state.lock_id))

    def override(self, minutes, confirm):
        if minutes is not None and (type(minutes) is not int or not 1 <= minutes <= 60):
            raise ValueError("Invalid override duration")
        if minutes is None:
            with locked(self.control, 1) as files:
                record = self._load(files)
                if record["version"] == 3 and not record["uninstalled"]:
                    self._revoke(record)
            return None
        store = self.live_store()
        if store.status()["state"] != "suspended":
            raise UnsafeStore("Override disponibile solo durante una sospensione per quota")
        if confirm(minutes) is not True:
            raise UnsafeStore("Conferma desktop assente o rifiutata. Override non attivato")
        if store.refresh().decision.failure:
            raise UnsafeStore("Impossibile verificare le quote per l’override")
        with locked(self.control, 1) as files:
            record = self._load(files)
            if (record["version"] != 3 or record["uninstalled"] or not record["receipt"]
                    or record["state_generation"] != store.profile.generation):
                raise UnsafeStore("Deployment changed during confirmation")
            with _directory(self.editor) as editor:
                self._verify_editor(files, record, editor)
                _check_inline_config(editor)
                if _digest(read_private(editor, "hooks.json").content) != record["receipt"]["after"]:
                    raise UnsafeStore("Hook declarations changed")
            return store.set_override(minutes)

    def thresholds(self, window, values):
        """Under the operator lock, replay the same change safely after interruption."""
        with locked(self.control, 1) as files, _directory(self.path) as root:
            record = self._load(files)
            require_production_qualification(shadow=record["shadow"])
            if record["version"] != (2 if record["shadow"] else 3) or record["uninstalled"] or window not in _WINDOWS:
                raise UnsafeStore("Require a current managed deployment")
            original = read_private(root, "cqg-deployment.json")
            config = strict_loads(original.content)
            deployment = Deployment.load(self.path, verify_editor=not record["shadow"])
            store = deployment._store(record["deployment"], shadow=record["shadow"], operator=True)
            proposed = replace(store.profile.thresholds, **{window: Thresholds(*values)})
            store.change_thresholds(proposed)
            config["thresholds"] = _threshold_values(proposed)
            write_private(root, "cqg-deployment.json", original, _json_bytes(config), files.verify_state)
            record["state_generation"] = replace(store.profile, thresholds=proposed).generation
            files.publish(record)
        return {"thresholds": config["thresholds"]}

    def operate(self, command, *, model=None):
        with locked(self.control, 1) as files:
            record = self._load(files)
            require_production_qualification(shadow=record["shadow"])
            if (command not in ("refresh", "resume") or record["uninstalled"]
                    or record["version"] != (2 if record["shadow"] else 3)):
                raise UnsafeStore("Managed deployment is disabled")
            if not record["shadow"]:
                if record["receipt"] is None:
                    raise UnsafeStore("Managed deployment is disabled")
                with _directory(self.editor) as editor:
                    self._verify_editor(files, record, editor)
                    _check_inline_config(editor)
                    if _digest(read_private(editor, "hooks.json").content) != record["receipt"]["after"]:
                        raise UnsafeStore("Installed hooks changed. Inspect the deployment before operating")
        # Like the monitor, never hold the management lock while hashing the
        # runtime or waiting for the reader. The store verifies its generation
        # under the independent state lock before publishing any authorization.
        deployment = Deployment.load(self.path, verify_editor=not record["shadow"])
        if deployment.reader.release.runtime is not RuntimeVersion.ALPHA_10:
            raise UnsafeStore("Runtime requires requalification")
        store = deployment._store(record["deployment"], shadow=record["shadow"], operator=True)
        if store.profile.generation != record["state_generation"]:
            raise UnsafeStore("Complete the pending configuration change")
        if record["shadow"]:
            if command != "refresh":
                raise UnsafeStore("Shadow mode has no latch to clear")
            if model is None:
                model = _SOL_MODEL if _SOL_MODEL in store.profile.models else sorted(store.profile.models)[0]
            return store.observe_shadow(model, refresh=True, force=True)
        if command == "resume":
            outcome = store.recover(reconcile=store.reader.lease_is_free)
        else:
            outcome = store.refresh()
        decision = outcome.decision
        return {"state": decision.state.value, "observation": decision.observation.value,
                "failure": decision.failure.value if decision.failure else None,
                "allows_operation": decision.allows_operation or outcome.overridden, "override": outcome.overridden}

    def disable(self, *, uninstall=False) -> dict:
        # Rollback intentionally uses only its original private ownership receipt.
        with locked(self.control, 1) as files:
            record = self._load(files)
            if record["receipt"] is not None:
                if record["version"] == 3:
                    # Rollback must remain independent of a damaged installation.
                    try:
                        self._revoke(record)
                    except (BusyStore, UnsafeStore, OSError, ValueError):
                        pass
                with _directory(self.editor) as editor:
                    self._verify_editor(files, record, editor)
                    self._remove_entries(files, record, editor)
            if uninstall:
                record["uninstalled"] = True
                files.publish(record)
                self._uninstall_owned(files, record)
        return {"armed": False, "installed": False, "uninstalled": record["uninstalled"]}

    def _uninstall_owned(self, files, record):
        path = self.path / ("shadow" if record["shadow"] else "state")
        with locked(path, 1) as state:
            state_file = read_private(state.directory, "state.json")
            if state_file.content is not None:
                data = state.read()
                owned = Record.decode(data, record["state_generation"], state.lock_id, record["binding"])
                if owned.pending:
                    raise UnsafeStore("Reconcile the unfinished reader before removing its state")
                if record["shadow"]:
                    diagnostic = read_private(state.directory, "last-shadow.json")
                    write_private(state.directory, "last-shadow.json", diagnostic, None, state.verify_state)
                if not record["shadow"]:
                    responses = read_private(state.directory, "responses.json")
                    write_private(state.directory, "responses.json", responses, None, state.verify_state)
                notices = read_private(state.directory, "desktop-notices.json")
                write_private(state.directory, "desktop-notices.json", notices, None, state.verify_state)
                admission = read_private(state.directory, "admission.json")
                write_private(state.directory, "admission.json", admission, None, state.verify_state)
                write_private(state.directory, "state.json", state_file, None, state.verify_state)
