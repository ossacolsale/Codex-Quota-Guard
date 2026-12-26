"""Codex Quota Guard operator commands."""

import argparse
import json
from pathlib import Path
import platform
import sys
import subprocess


def main(argv=None) -> int:
    if sys.platform != "linux" or platform.machine() != "x86_64" or sys.version_info < (3, 11):
        print("Codex Quota Guard requires x86-64 Linux and Python 3.11 or later.", file=sys.stderr)
        return 1
    from ._files import BusyStore, UnsafeStore
    from .deployment import production_store
    from .desktop import confirm_override, desktop_sender
    from .service import Service, monitor
    from .hooks import HookEvent, hook_entry
    from .management import ManagedDeployment, Rehearsal, preview_deployment

    parser = argparse.ArgumentParser(description=__doc__)
    target = parser.add_mutually_exclusive_group()
    target.add_argument("--directory", type=Path, help="directory printed by setup --rehearsal")
    target.add_argument("--managed", type=Path, help="absolute reviewed deployment directory")
    commands = parser.add_subparsers(dest="command", required=True)
    setup = commands.add_parser("setup", help="preview deployment, or rehearse with disposable files")
    options = setup.add_mutually_exclusive_group()
    options.add_argument("--rehearsal", action="store_true", help="create a private disposable preview")
    options.add_argument("--approve", metavar="PREVIEW", help="apply the matching disposable preview")
    setup.add_argument("--editor-profile", type=Path, help="inspect a user-level Codex configuration")
    setup.add_argument("--reader-profile", type=Path, help="reuse a dedicated profile in the read-only preview")
    setup.add_argument("--review", type=Path, help="directory holding a local reviewed release and packages")
    setup.add_argument("--shadow", action="store_true", help="preview a managed observation-only installation")
    enroll = commands.add_parser("enroll", help="preview a managed reader pairing")
    enroll.add_argument("--reader-profile", type=Path, required=True)
    target_profile = enroll.add_mutually_exclusive_group(required=True)
    target_profile.add_argument("--editor-profile", type=Path)
    target_profile.add_argument("--standalone", action="store_true", help="configure a reader without editor hooks")
    enroll.add_argument("--confirm-pairing", action="store_true",
                        help="confirm matching account and authorize one quota read and private salted pairing")
    enroll.add_argument("--reviewed-release", metavar="GENERATION",
                        help="independently reviewed release generation printed by the enrollment preview")
    status = commands.add_parser("status", help="show local state and deployment gates")
    status.add_argument("--human", action="store_true", help="show operator status in Italian")
    commands.add_parser("monitor", help="run the foreground quota monitor for systemd")
    override = commands.add_parser("override", help="request a desktop-confirmed override for 1–60 minutes")
    override.add_argument("action", choices=("off",), nargs="?")
    override.add_argument("--minutes", type=int, default=30)
    for action, description in (("refresh", "read a fresh quota sample"), ("resume", "explicitly clear a latch")):
        command = commands.add_parser(action, help=description)
        provider = command.add_mutually_exclusive_group()
        provider.add_argument("--sample", type=int, nargs=2, metavar=("FIVE_HOUR", "WEEKLY"))
        provider.add_argument("--model", help="model for shadow observation; account refresh and resume are model-independent")
    thresholds = commands.add_parser("thresholds", help="change warning, checkpoint and suspension percentages")
    thresholds.add_argument("window", choices=("five_hour", "weekly"))
    thresholds.add_argument("values", nargs=3, type=int, metavar="PERCENT")
    grace = commands.add_parser("grace", help="configure temporary quota read tolerance (0–120 seconds)")
    grace.add_argument("seconds", type=int, choices=range(121), metavar="SECONDS")
    qualify = commands.add_parser("qualify-model", help="qualify a model with independently verified shared Codex quota")
    qualify.add_argument("model")
    qualification = qualify.add_mutually_exclusive_group(required=True)
    qualification.add_argument("--confirm-shared-meter", action="store_true",
                         help="confirm official evidence that this model shares the paired ordinary Codex meter")
    qualification.add_argument("--revoke", action="store_true", help="revoke an operator model qualification")
    commands.add_parser("disable", help="remove owned declarations and retain local configuration")
    commands.add_parser("rollback", help="remove owned declarations using the local ownership receipt")
    commands.add_parser("uninstall", help="remove owned declarations, staged hook and quota state")
    hook = commands.add_parser("hook", help="native command entry point for a qualified deployment")
    hook.add_argument("event", type=HookEvent, choices=list(HookEvent), metavar="EVENT")
    hook.add_argument("--deployment", type=Path, required=True)
    hook.add_argument("--approval", required=True)
    hook.add_argument("--shadow", action="store_true")
    args = parser.parse_args(argv)
    if args.command in ("monitor", "override", "grace", "qualify-model") and args.managed is None:
        parser.error("Use an installed managed deployment")
    if args.command == "hook":
        try:
            hook_entry(args.event, sys.stdin.buffer, sys.stdout.buffer,
                       lambda: production_store(args.deployment, args.approval, shadow=args.shadow),
                       shadow=args.shadow, notify=desktop_sender())
        except OSError:
            # A broken output pipe is a native handler failure.
            return 1
        return 0
    try:
        if args.managed is not None:
            managed = ManagedDeployment(args.managed)
            if args.command == "setup":
                if args.rehearsal or any((args.editor_profile, args.reader_profile, args.review)):
                    parser.error("Use --managed alone to select a reviewed deployment")
                result = managed.setup(args.approve, shadow=args.shadow)
            elif args.command == "enroll":
                result = managed.enroll(args.editor_profile, args.reader_profile,
                                        confirm_pairing=args.confirm_pairing, reviewed_release=args.reviewed_release)
            elif args.command == "status":
                result = managed.status()
                result["service"] = Service(args.managed).status()
                result["desktop_available"] = desktop_sender() is not None
            elif args.command == "monitor":
                monitor(managed)
                return 0
            elif args.command == "override":
                from .operator_status import _when
                if args.action != "off":
                    if not sys.stdin.isatty() or not sys.stdout.isatty() or not 1 <= args.minutes <= 60:
                        parser.error("Usa un terminale interattivo e una durata di 1–60 minuti")
                    print("Conferma sul desktop. Codex potrebbe consumare crediti extra.", flush=True)
                until = managed.override(None if args.action == "off" else args.minutes, confirm_override)
                print(f"Override autorizzato fino al {_when(until)}." if until else "Override disattivato.")
                return 0
            elif args.command in ("disable", "rollback", "uninstall"):
                result = managed.disable(uninstall=args.command == "uninstall")
                try:
                    Service(args.managed).remove()
                except (OSError, UnsafeStore, ValueError, subprocess.SubprocessError):
                    print("Hook rimossi. Verifica la rimozione del servizio systemd utente.", file=sys.stderr)
                    return 1
            elif args.command == "thresholds":
                result = managed.thresholds(args.window, args.values)
            elif args.command == "grace":
                result = managed.live_store(operator=True).configure_admission(grace_seconds=args.seconds)
            elif args.command == "qualify-model":
                store = managed.live_store(operator=True)
                if args.revoke:
                    result = store.configure_admission(revoke_model=args.model)
                else:
                    outcome = store.refresh()
                    if outcome.decision.failure:
                        raise UnsafeStore("Shared meter verification failed")
                    result = store.configure_admission(confirm_model=args.model)
            elif args.command in ("refresh", "resume") and args.sample is None:
                result = managed.operate(args.command, model=args.model)
            else:
                parser.error("Use --model for managed refresh or resume")
        elif args.command == "enroll":
            parser.error("Enrollment requires --managed")
        elif args.command == "setup":
            if args.shadow:
                parser.error("Shadow setup requires --managed")
            preview_arguments = (args.editor_profile, args.reader_profile, args.review)
            if args.rehearsal or args.directory is not None:
                if any(value is not None for value in preview_arguments) or (args.rehearsal and args.directory is not None):
                    parser.error("Choose either a disposable rehearsal or a deployment preview")
                rehearsal = Rehearsal.create() if args.rehearsal else Rehearsal(args.directory)
                result = rehearsal.setup(args.approve)
            elif args.approve is not None:
                parser.error("An approval requires a disposable --directory")
            else:
                result = preview_deployment(*preview_arguments)
        elif args.directory is None:
            if args.command != "status":
                parser.error("This command requires a disposable --directory")
            result = preview_deployment(None, None, None)
        else:
            rehearsal = Rehearsal(args.directory)
            if args.command == "status":
                result = rehearsal.status()
            elif args.command in ("disable", "rollback", "uninstall"):
                result = rehearsal.disable(uninstall=args.command == "uninstall")
            elif args.command == "thresholds":
                result = rehearsal.operate(args.command, window=args.window, values=args.values)
            else:
                if args.sample is None:
                    parser.error("Use --sample in a rehearsal")
                result = rehearsal.operate(args.command, sample=args.sample)
    except UnsafeStore as error:
        print(json.dumps({"armed": False, "error": str(error)}), file=sys.stderr)
        return 1
    except BusyStore:
        print(json.dumps({"armed": False, "error": "Local state is busy"}), file=sys.stderr)
        return 1
    except (OSError, ValueError, RecursionError):
        print(json.dumps({"armed": False, "error": "Invalid input or unavailable local file"}), file=sys.stderr)
        return 1
    if args.command == "status" and args.human:
        from .operator_status import format_status
        print(format_status(result))
    else:
        print(json.dumps(result, indent=2))
    if args.managed is not None and args.command in ("refresh", "resume"):
        if result.get("failure") or (args.command == "resume" and not result.get("allows_operation")):
            return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
