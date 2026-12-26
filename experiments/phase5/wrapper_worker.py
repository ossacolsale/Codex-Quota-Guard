"""Disposable synthetic worker packaged only for the Phase 8 native wrapper check."""

import json
from pathlib import Path
import sys


ALLOW_CONTEXT = "CQG_SYNTHETIC_WRAPPER_ALLOW"


def main(argv):
    root = Path(argv[argv.index("--deployment") + 1])
    selected = (root / "case").read_text(encoding="ascii").strip()
    event = argv[-1]
    sys.stdin.buffer.read(256 * 1024 + 1)
    silent = selected == "empty" and event == "PreToolUse"
    with (root / "hook.jsonl").open("a", encoding="ascii") as output:
        print(json.dumps({"case": selected, "event": event, "fault": silent}), file=output)
    if selected == "patch-allow" and event == "UserPromptSubmit":
        print(json.dumps({"hookSpecificOutput": {
            "hookEventName": event, "additionalContext": ALLOW_CONTEXT,
        }}))
    elif not silent:
        print("{}")
    return 0
