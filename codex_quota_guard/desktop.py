"""Optional notifications over the current user's local desktop session bus."""

import os
from pathlib import Path
import stat
import subprocess


def _desktop():
    executable = Path("/usr/bin/notify-send")
    uid = os.getuid()
    runtime = Path("/run/user") / str(uid)
    bus = runtime / "bus"
    try:
        program = executable.lstat()
        directory = runtime.lstat()
        socket = bus.lstat()
    except OSError:
        return None
    if not (stat.S_ISREG(program.st_mode) and program.st_uid == 0 and not program.st_mode & 0o6022
            and program.st_mode & 0o111 and stat.S_ISDIR(directory.st_mode)
            and directory.st_uid == uid and stat.S_IMODE(directory.st_mode) == 0o700
            and stat.S_ISSOCK(socket.st_mode) and socket.st_uid == uid):
        return None

    return str(executable), {"PATH": "/usr/bin:/bin", "DBUS_SESSION_BUS_ADDRESS": f"unix:path={bus}"}


def confirm_override(minutes):
    desktop = _desktop()
    if not desktop:
        return False
    executable, env = desktop
    try:
        result = subprocess.run(
            [executable, "--app-name=Codex Quota Guard", "--urgency=critical", "--expire-time=60000",
             "--action=cancel=Annulla", "--action=accept=Autorizzo anche crediti extra", "--",
             "Codex Quota Guard · Conferma override",
             f"Sospendere il blocco CQG per {minutes} minuti in tutte le sessioni? "
             "Codex potrebbe utilizzare crediti extra a pagamento."],
            env=env, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
            timeout=65, check=False,
        )
        return result.returncode == 0 and result.stdout.strip() == b"accept"
    except (OSError, subprocess.SubprocessError):
        return False


def desktop_sender():
    desktop = _desktop()
    if not desktop:
        return None
    executable, env = desktop

    def send(message, *, shadow, critical=False):
        title = "Codex Quota Guard (shadow)" if shadow else "Codex Quota Guard"
        urgency = ["--urgency=critical"] if critical else []
        subprocess.run(
            [str(executable), "--app-name=Codex Quota Guard", *urgency, "--", title, message],
            env=env,
            stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            timeout=0.3, check=True,
        )

    return send
