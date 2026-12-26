"""Visible per-user systemd service for the standard Linux installation."""

import fcntl
import os
from pathlib import Path
import pwd
import signal
import stat
import subprocess
import time
from threading import Event

from ._deployment_files import read_private, write_private
from ._files import BusyStore, UnsafeStore
from .desktop import desktop_sender
from .launcher import _directory
from .quota import TRANSIENT_FAILURES

NAME = "codex-quota-guard.service"
UNIT = b"""[Unit]
Description=Codex Quota Guard (local quota monitor)

[Service]
Type=simple
ExecStart=/usr/bin/env -i PATH=/usr/bin:/bin "%h/.local/bin/cqg" monitor
Restart=on-failure
RestartSec=30
TimeoutStopSec=45
KillMode=mixed
NoNewPrivileges=yes
UMask=0077
StandardOutput=null
StandardError=null

[Install]
WantedBy=default.target
"""


def _home():
    return Path(pwd.getpwuid(os.getuid()).pw_dir)


def _systemctl(*args, timeout=5):
    program = Path("/usr/bin/systemctl")
    info = program.lstat()
    if not stat.S_ISREG(info.st_mode) or info.st_uid != 0 or info.st_mode & 0o6022:
        raise UnsafeStore("Untrusted systemctl")
    runtime = Path("/run/user") / str(os.getuid())
    with _directory(runtime):
        return subprocess.run(
            [str(program), "--user", "--no-pager", *args],
            env={"PATH": "/usr/bin:/bin", "HOME": str(_home()), "XDG_RUNTIME_DIR": str(runtime),
                 "DBUS_SESSION_BUS_ADDRESS": f"unix:path={runtime}/bus"},
            stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
            check=True, timeout=timeout,
        ).stdout.decode("utf-8", "strict")


class Service:
    def __init__(self, root):
        home = _home()
        self.standard = root == home / ".local/state/cqg-shadow"
        self.units = home / ".config/systemd/user"
        self.wants = self.units / "default.target.wants"
        self.unit = self.units / NAME

    def _loaded(self):
        fields = _systemctl("show", "-p", "FragmentPath,DropInPaths,ActiveState,LoadState", NAME)
        values = dict(line.split("=", 1) for line in fields.splitlines())
        if (values.get("DropInPaths") != "" or values.get("FragmentPath") not in ("", str(self.unit))
                or values.get("LoadState") not in ("loaded", "not-found")):
            raise UnsafeStore("Conflicting systemd unit or drop-in")
        return values

    def _enabled(self, directory):
        try:
            info = os.stat(NAME, dir_fd=directory, follow_symlinks=False)
        except FileNotFoundError:
            return False
        if not (stat.S_ISLNK(info.st_mode) and info.st_uid == os.getuid()
                and os.readlink(NAME, dir_fd=directory) == str(self.unit)):
            raise UnsafeStore("Conflicting service enablement link")
        return True

    def status(self):
        if not self.standard:
            return {"state": "unmanaged"}
        try:
            with _directory(self.units, private=False) as directory:
                current = read_private(directory, NAME)
                if current.content is None:
                    return {"state": "absent"}
                if current.content != UNIT:
                    return {"state": "changed"}
            try:
                with _directory(self.wants, private=False) as directory:
                    enabled = self._enabled(directory)
            except FileNotFoundError:
                enabled = False
            values = self._loaded()
            active = values.get("ActiveState")
            if values["FragmentPath"] != str(self.unit) or active not in ("active", "inactive", "failed", "activating"):
                active = "unknown"
            return {"state": active, "enabled": enabled}
        except (OSError, UnsafeStore, ValueError, subprocess.SubprocessError):
            return {"state": "unknown"}

    def preflight(self):
        if not self.standard:
            raise UnsafeStore("Service requires the standard managed directory")
        self._loaded()
        for path in (self.units, self.wants):
            try:
                with _directory(path, private=False) as directory:
                    if path == self.units:
                        if read_private(directory, NAME).content not in (None, UNIT):
                            raise UnsafeStore("Existing unit is not owned by CQG")
                    else:
                        self._enabled(directory)
            except FileNotFoundError:
                pass

    def enable(self):
        self.preflight()
        parent = _home()
        for part in (".config", "systemd", "user", "default.target.wants"):
            with _directory(parent, private=False) as directory:
                try:
                    os.mkdir(part, mode=0o700, dir_fd=directory)
                except FileExistsError:
                    pass
            parent /= part
        with _directory(self.units, private=False) as directory, _directory(self.wants, private=False) as wants:
            original = read_private(directory, NAME)
            if original.content is None:
                write_private(directory, NAME, original, UNIT, lambda: None)
            elif original.content != UNIT:
                raise UnsafeStore("Service file changed")
            if not self._enabled(wants):
                os.symlink(str(self.unit), NAME, dir_fd=wants)
                os.fsync(wants)
            _systemctl("daemon-reload")
            if self._loaded()["FragmentPath"] != str(self.unit) or read_private(directory, NAME).content != UNIT:
                raise UnsafeStore("Unexpected systemd configuration")
            _systemctl("start", NAME)
            if self.status() != {"state": "active", "enabled": True}:
                raise UnsafeStore("Monitor startup not confirmed")

    def pause(self):
        """Stop the verified owned monitor during an explicitly approved upgrade."""
        self.preflight()
        values = self._loaded()
        if values.get("ActiveState") in ("inactive", "failed"):
            return
        with _directory(self.units, private=False) as directory:
            if values["FragmentPath"] != str(self.unit) or read_private(directory, NAME).content != UNIT:
                raise UnsafeStore("Cannot pause an unverified monitor")
            _systemctl("stop", NAME, timeout=50)

    def remove(self):
        if not self.standard:
            return
        try:
            with _directory(self.units, private=False) as directory:
                original = read_private(directory, NAME)
                if original.content is None:
                    return
                if original.content != UNIT:
                    raise UnsafeStore("Foreign service file")
                if self._loaded()["FragmentPath"] == str(self.unit):
                    _systemctl("stop", NAME, timeout=50)
                try:
                    with _directory(self.wants, private=False) as wants:
                        if self._enabled(wants):
                            os.unlink(NAME, dir_fd=wants)
                            os.fsync(wants)
                except FileNotFoundError:
                    pass
                write_private(directory, NAME, original, None, lambda: None)
                _systemctl("daemon-reload")
        except FileNotFoundError:
            if self.unit.exists():
                raise


def poll(managed):
    store = managed.live_store()
    outcome = store.refresh(reconcile_orphan=lambda: store.reader.lease_is_free())
    if outcome.decision.observation.value == "grace":
        return 5
    if outcome.decision.failure in TRANSIENT_FAILURES:
        return 15
    if outcome.decision.failure or outcome.decision.observation.value not in ("fresh", "reset_detected"):
        return None
    notify = desktop_sender()
    if notify:
        try:
            if message := store.claim_desktop_notice():
                notify(message, shadow=False)
        except (BusyStore, UnsafeStore, OSError, ValueError, subprocess.SubprocessError):
            pass
    return store.poll_delay()


HOOK_REVIEW_INTERVAL = 30


def notify_hook_review(managed, previous):
    """Deduplicate an actionable warning until the local review state changes."""
    try:
        report = managed.native_hook_status()
    except BusyStore:
        return previous
    except (UnsafeStore, OSError, ValueError, RecursionError):
        report = {"native_trust": "unverified"}
    state = report["native_trust"]
    if state in ("recorded", "not_installed"):
        return None
    pending = tuple(report.get("native_trust_pending", ()))
    disabled = tuple(report.get("native_trust_disabled", ()))
    current = (state, pending, disabled)
    if current == previous:
        return previous
    if pending or disabled:
        message = (f"Protezione CQG incompleta: {len(pending)} hook da approvare, "
                   f"{len(disabled)} disabilitati. Apri le impostazioni Hooks di Codex "
                   "oppure /hooks nel terminale, poi apri una nuova sessione.")
    else:
        message = ("Protezione CQG non verificabile. Controlla cqg status e gli hook "
                   "nelle impostazioni di Codex oppure con /hooks nel terminale.")
    notify = desktop_sender()
    if notify is None:
        return previous
    try:
        notify(message, shadow=False, critical=True)
    except (OSError, ValueError, subprocess.SubprocessError):
        return previous
    return current


def monitor(managed):
    # A directory lease prevents duplicate loops without blocking normal readers.
    with _directory(managed.control) as directory:
        try:
            fcntl.flock(directory, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise BusyStore("Quota monitor is already running") from None
        _run(managed)


def _run(managed):
    stopping = Event()
    signal.signal(signal.SIGTERM, lambda *_: stopping.set())
    backoff = 15
    previous_review = None
    next_poll = 0.0
    next_review = 0.0
    while not stopping.is_set():
        now = time.monotonic()
        if now >= next_review:
            previous_review = notify_hook_review(managed, previous_review)
            next_review = time.monotonic() + HOOK_REVIEW_INTERVAL
        if now < next_poll:
            stopping.wait(max(0.0, min(next_review, next_poll) - time.monotonic()))
            continue
        try:
            delay = poll(managed)
        except (BusyStore, UnsafeStore, OSError, ValueError, RecursionError):
            delay = None
        if delay is None:
            delay = backoff
            backoff = min(backoff * 2, 300)
        else:
            backoff = 15
        next_poll = time.monotonic() + delay
