"""Build the hook's bound reader and store from an explicitly pinned local deployment."""

from dataclasses import dataclass, replace
import hashlib
import hmac
import json
from pathlib import Path
import os
import time

from .app_server import (
    OPERATOR_PREPARATION_TIMEOUT, OPERATOR_READER_TIMEOUT, PREPARATION_TIMEOUT, READER_TIMEOUT, RuntimeVersion,
)
from ._deployment_files import read_private
from ._files import UnsafeStore, _identity, locked
from ._json import strict_loads
from .decision import Thresholds, WindowThresholds
from .launcher import BoundReader, ReaderProfile, Release, _directory, check_platform
from .quota import PairedBinding
from .state_store import Profile, StateStore


# Source-level qualification is separate from the operator's release and setup approvals.
_SHADOW_QUALIFIED = True
_PRODUCTION_QUALIFIED = True
_SOL_MODEL = "gpt-6.2-sol"
_SHADOW_MODELS = frozenset({_SOL_MODEL, "gpt-6.2-astra"})


def _configuration(directory: int, name: str):
    data = read_private(directory, name).content
    if data is None:
        raise UnsafeStore("Deployment configuration is missing")
    return strict_loads(data)


def _path(value: object) -> Path:
    if not isinstance(value, str):
        raise ValueError("Invalid deployment path")
    path = Path(value)
    if path.as_posix() != value or not path.is_absolute() or path.root != "/" or ".." in path.parts:
        raise ValueError("Invalid deployment path")
    return path


def _profile_id(value: object) -> tuple[int, int]:
    if not isinstance(value, list) or len(value) != 2 or any(type(part) is not int or part < 0 for part in value):
        raise ValueError("Invalid profile directory identity")
    return tuple(value)


def _thresholds(value: object) -> WindowThresholds:
    if not isinstance(value, dict) or set(value) != {"five_hour", "weekly"}:
        raise ValueError("Invalid deployment thresholds")
    for groups in value.values():
        if not isinstance(groups, dict) or set(groups) != {"warning", "checkpoint", "suspension"}:
            raise ValueError("Invalid deployment threshold values")
    return WindowThresholds(**{name: Thresholds(**groups) for name, groups in value.items()})


@dataclass(frozen=True)
class Deployment:
    directory: Path
    editor: Path | None
    approval: str
    reader: BoundReader
    profile: Profile

    @classmethod
    def load(cls, directory: Path, *, verify_editor: bool = True) -> "Deployment":
        """Resolve only owner-private, explicitly named configuration files."""
        check_platform()
        with _directory(directory) as fd:
            release = Release.decode(_configuration(fd, "cqg-approval.json"), qualification_only=True)
            record = _configuration(fd, "cqg-deployment.json")
            directory_id = _identity(os.fstat(fd))
        if (not isinstance(record, dict)
                or set(record) != {"version", "release", "editor", "editor_id", "reader", "reader_id",
                                   "local_id", "pairing", "models", "thresholds"}
                or type(record["version"]) is not int or record["version"] != 1
                or record["release"] != release.generation):
            raise UnsafeStore("Deployment release or configuration requires reapproval")
        editor = _path(record["editor"]) if record["editor"] is not None else None
        editor_id = _profile_id(record["editor_id"]) if editor is not None else None
        if editor is None and (record["editor_id"] is not None or release.runtime is not RuntimeVersion.ALPHA_10):
            raise UnsafeStore("Invalid standalone reader configuration")
        reader = _path(record["reader"])
        for path in (editor, reader):
            if path is not None and (directory == path or directory in path.parents or path in directory.parents):
                raise UnsafeStore("Deployment and profiles must be independent")
        if editor is not None:
            if reader == editor or reader in editor.parents or editor in reader.parents:
                raise UnsafeStore("Require an independent dedicated reader profile")
            if verify_editor:
                with _directory(editor) as editor_fd:
                    if _identity(os.fstat(editor_fd)) != editor_id:
                        raise UnsafeStore("Approved editor profile changed")
        dedicated = ReaderProfile.inspect(reader, None, runtime=release.runtime)
        if dedicated.directory_id != _profile_id(record["reader_id"]) or dedicated.directory_id == editor_id:
            raise UnsafeStore("Approved reader profile changed")
        models = record["models"]
        if (not isinstance(models, list) or not 1 <= len(models) <= 16
                or any(not isinstance(model, str) for model in models) or len(set(models)) != len(models)):
            raise ValueError("Invalid model allowlist")
        if release.runtime is RuntimeVersion.ALPHA_10 and not _SHADOW_MODELS.issuperset(models):
            raise UnsafeStore("Deployment contains an unsupported observation model")
        binding = PairedBinding.from_record(record["local_id"], frozenset(models), record["pairing"])
        # Keep threshold changes under StateStore's existing migration protocol.
        identity = {key: value for key, value in record.items() if key != "thresholds"}
        generation = hashlib.sha256(json.dumps(
            [str(directory), directory_id, identity], sort_keys=True, separators=(",", ":")
        ).encode()).hexdigest()
        profile = Profile(binding.local_id, binding.digest.hex(), generation, binding.models,
                          _thresholds(record["thresholds"]))
        return cls(directory, editor, generation,
                   BoundReader(release, directory / "packages", dedicated, directory / "home", binding), profile)

    def _store(self, approval: str, *, shadow: bool = False, operator: bool = False) -> StateStore:
        """Check the command's approval and live assets before consulting any cache."""
        if not isinstance(approval, str) or not approval.isascii() or not hmac.compare_digest(self.approval, approval):
            raise UnsafeStore("Hook approval changed")
        preparation = OPERATOR_PREPARATION_TIMEOUT if operator else PREPARATION_TIMEOUT
        reader = replace(self.reader, preparation_timeout=preparation)
        read_timeout = OPERATOR_READER_TIMEOUT if operator else READER_TIMEOUT
        if shadow and not operator:
            preparation = 3
            reader = replace(reader, preparation_timeout=preparation, exchange_timeout=5)
            read_timeout = 9
        reader.release.verify_payload(reader.packages, deadline=time.monotonic() + preparation)
        profile = self.profile
        if shadow:
            # Use a distinct cache generation even if the stores are moved later.
            profile = Profile(profile.binding_id, profile.binding_generation, "shadow-" + self.approval,
                              profile.models, profile.thresholds)

        return StateStore(self.directory / ("shadow" if shadow else "state"), profile, reader,
                          lock_timeout=1 if shadow else 14, read_timeout=read_timeout)


def require_production_qualification(*, shadow: bool = False) -> None:
    if not (_SHADOW_QUALIFIED if shadow else _PRODUCTION_QUALIFIED):
        raise UnsafeStore("Production qualification is pending")


def production_store(directory: Path, approval: str, *, shadow: bool = False) -> StateStore:
    require_production_qualification(shadow=shadow)
    from .hooks import HooksDisabled
    from .management import ManagedDeployment, _check_inline_config, _digest

    managed = ManagedDeployment(directory)
    with locked(managed.control, 1) as files:
        record = managed._load(files)
        if record["deployment"] != approval or record["shadow"] is not shadow:
            raise UnsafeStore("Hook ownership or mode changed")
        if record["receipt"] is None or record["uninstalled"]:
            raise HooksDisabled
        if record["version"] != (2 if shadow else 3):
            raise UnsafeStore("Legacy hook approval requires rollback")
        with _directory(managed.editor) as editor:
            managed._verify_editor(files, record, editor)
            _check_inline_config(editor)
            if _digest(read_private(editor, "hooks.json").content) != record["receipt"]["after"]:
                raise UnsafeStore("Installed hook configuration changed")
    deployment = Deployment.load(directory)
    if deployment.reader.release.runtime is not RuntimeVersion.ALPHA_10:
        raise UnsafeStore("Runtime requires requalification")
    store = deployment._store(approval, shadow=shadow)
    if store.profile.generation != record["state_generation"]:
        raise UnsafeStore("Managed quota configuration changed")
    return store
