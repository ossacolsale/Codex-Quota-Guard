"""Synthetic Phase 1.1 fixture. Run only from a disposable fixture copy."""

import json
from pathlib import Path
import sys

root = Path(__file__).parent
kind = sys.argv[1]
message = json.load(sys.stdin)
quota = json.loads((root / "quota.json").read_text())
blocked = max(quota.values()) >= 90


def mark(action):
    with (root / "hook-evidence.jsonl").open("a") as out:
        print(json.dumps({"hook": kind, "action": action}), file=out)


mark("invoked")
reply = {}
if kind == "prompt":
    prompt = message.get("prompt") or ""
    if "CQGDENYPROMPT" in prompt and blocked:
        mark("prompt-deny")
        reply = {"decision": "block", "reason": "CQG_SYNTHETIC_QUOTA"}
    elif "CQGCONTEXT" in prompt:
        mark("context")
        reply = {"hookSpecificOutput": {"hookEventName": "UserPromptSubmit", "additionalContext": "CQG_CONTEXT_MARKER"}}
elif kind == "tool":
    payload = json.dumps(message.get("tool_input"))
    if "cqg-block-marker.txt" in payload and blocked:
        mark("tool-deny")
        reply = {"hookSpecificOutput": {"hookEventName": "PreToolUse", "permissionDecision": "deny", "permissionDecisionReason": "CQG_SYNTHETIC_TOOL_DENY"}}
    elif "cqg-failure-marker.txt" in payload:
        mark("expected-failure")
        raise SystemExit(1)
elif message.get("last_assistant_message") == "CQG_STOP_BASE" and not message.get("stop_hook_active"):
    if kind == "stop-block":
        mark("request-continuation")
        reply = {"decision": "block", "reason": "CQG_UNEXPECTED_CONTINUATION"}
    elif kind == "stop-override" and blocked:
        mark("suppress-continuation")
        reply = {"continue": False, "stopReason": "CQG_SYNTHETIC_STOP"}
print(json.dumps(reply))
