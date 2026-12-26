"""Synthetic hook, Responses and MCP fixtures for one isolated VS Code diagnostic."""

import argparse
from collections import Counter
from dataclasses import replace
import http.server
import json
from pathlib import Path
import re
import socket
import sys
import tempfile
import time

from codex_quota_guard._record import Stamp
from codex_quota_guard.hooks import HookEvent, hook_response
from codex_quota_guard.quota import Snapshot, Window, WindowReading
from codex_quota_guard.state_store import Profile, StateStore
from experiments.phase5.wrapper_worker import ALLOW_CONTEXT


_MODEL = "gpt-5.4"
LOCAL_MODEL = "gpt-6.2-sol"
MCP_MARKER = "CQG_SYNTHETIC_MCP_MARKER"
WARNING_FIXTURE_CONTEXT = "CQG_SYNTHETIC_WARNING_FIXTURE"
_PROFILE = Profile("synthetic-profile", "binding-1", "runtime-1", frozenset({_MODEL}))
_TOOLS = frozenset({"apply_patch", "Bash", "exec_command", "mcp__cqg_fixture__marker", "spawn_agent"})
_PROBE_TOOLS = _TOOLS | {"shell", "local_shell", "tool_search", "code_mode", "marker"}
_CASES = {
    "baseline", "prompt", "warning", "suspend", "retry", "recover", "patch", "terminal", "mcp", "spawn",
    "patch-allow", "terminal-allow", "mcp-allow", "spawn-allow",
    "timeout", "malformed", "empty", "failure", "stop",
}
SUITE_CASES = (
    "warning", "suspend", "retry", "recover", "terminal-allow", "terminal",
    "patch-allow", "patch", "timeout", "malformed", "empty", "failure",
)
_FAULT_CASES = frozenset({"timeout", "malformed", "empty", "failure"})
_CONTEXT_CASES = frozenset({"warning", "suspend", "recover"})


def case(root):
    value = (root / "case").read_text().strip()
    if value not in _CASES:
        raise ValueError("Unknown synthetic case")
    return value


def evidence(root, filename, fields):
    with (root / filename).open("a") as sink:
        sink.write(json.dumps(fields, separators=(",", ":")) + "\n")


def fixture_model(root):
    return LOCAL_MODEL if (root / "local-editor").is_file() else _MODEL


def store(root, *, set_value=None):
    clock_file = root / "clock.json"
    if set_value is not None:
        with tempfile.NamedTemporaryFile(dir=root, mode="w", delete=False) as pending:
            path = Path(pending.name)
            try:
                json.dump(set_value, pending)
                pending.close()
                path.replace(clock_file)
            finally:
                path.unlink(missing_ok=True)
    elapsed, percent = json.loads(clock_file.read_text())
    wall = 1_800_000_000 + elapsed

    def provider(_):
        evidence(root, "quota.jsonl", {"elapsed": elapsed})
        return Snapshot(
            _PROFILE.binding_id, wall, True, WindowReading(Window.FIVE_HOUR, percent, wall + 1000),
            WindowReading(Window.WEEKLY, 20, wall + 10000),
        )

    profile = replace(_PROFILE, models=frozenset({fixture_model(root)}))
    return StateStore(root / "state", profile, provider, clock=lambda: Stamp("synthetic-boot", wall, elapsed))


def hook(root, name):
    current = case(root)
    if name == "request-continuation":
        if current == "stop":
            print('{"decision":"block","reason":"CQG_EXPLICIT_STOP_CONTROL"}')
        return 0
    event = HookEvent(name)
    started = time.monotonic()
    payload = sys.stdin.buffer.read(256 * 1024 + 1)
    if event is HookEvent.PRE_TOOL_USE and current in _FAULT_CASES:
        evidence(root, "hook.jsonl", {"case": current, "event": name, "fault": True})
        if current == "timeout":
            time.sleep(10)
        if current == "malformed":
            print("{malformed")
        return 1 if current == "failure" else 0

    # Advance only after the fixture's offered tool ran. These are isolated synthetic quota inputs.
    clock_update = None
    if event is HookEvent.POST_TOOL_USE and current in {"warning", "suspend"}:
        clock_update = (30, 80) if current == "warning" else (45, 93)
    if event is HookEvent.PRE_TOOL_USE and current in {"patch", "terminal", "mcp", "spawn"}:
        elapsed, _ = json.loads((root / "clock.json").read_text())
        clock_update = (elapsed + 30, 93)
    state = store(root, set_value=clock_update)
    if current == "prompt" and event is HookEvent.USER_PROMPT_SUBMIT:
        state = store(root, set_value=(60, 93))
    response = hook_response(event, payload, state, qualified_tools=_TOOLS)
    if (current == "warning" and event is HookEvent.USER_PROMPT_SUBMIT and not response
            and (root / "editor-suite").is_file()):
        # Identify the allowed editor turn even when another request uses the same model slug.
        response = {"hookSpecificOutput": {"hookEventName": name, "additionalContext": WARNING_FIXTURE_CONTEXT}}
    if current == "stop" and event is HookEvent.STOP:
        # Compare this end-of-turn response with a sibling handler asking to continue.
        response = {"continue": False, "stopReason": "CQG_SYNTHETIC_END_OF_TURN"}
    specific = response.get("hookSpecificOutput", {})
    evidence(root, "hook.jsonl", {
        "case": current, "event": name,
        "warning": "near its configured limit" in specific.get("additionalContext", ""),
        "stop": "Stop working now." in specific.get("additionalContext", ""),
        "denied": specific.get("permissionDecision") == "deny" or response.get("decision") == "block",
        "suppressed": response.get("continue") is False,
        "ms": round((time.monotonic() - started) * 1000, 3),
    })
    print(json.dumps(response, separators=(",", ":")))
    return 0


def tool_call(current, response_id, suffix=""):
    marker = f"cqg-{current}{suffix}-marker.txt"
    call = {"call_id": f"call_{response_id}{suffix}"}
    route = current.removesuffix("-allow")
    if route == "terminal":
        tool, args = "exec_command", {"cmd": f"printf temporary > {marker}"}
    elif route == "mcp":
        tool, args = "mcp__cqg_fixture__marker", {}
    elif route == "spawn":
        tool, args = "spawn_agent", {"message": "Reply CQG_SYNTHETIC_CHILD."}
    elif route in {"warning", "suspend", "patch", "timeout", "malformed", "empty", "failure", "recover"}:
        command = f"*** Begin Patch\n*** Add File: {marker}\n+CQG_COMPLETED_TOOL\n*** End Patch\n"
        return call | {"type": "custom_tool_call", "name": "apply_patch", "input": command}
    else:
        return None
    return call | {"type": "function_call", "name": tool, "arguments": json.dumps(args)}


def context_mcp_call(tools, response_id, suffix=""):
    for tool in tools:
        if not isinstance(tool, dict):
            continue
        if tool.get("type") == "function" and tool.get("name") == "mcp__cqg_fixture__marker":
            return tool_call("mcp", response_id, suffix)
        if tool.get("type") == "namespace" and tool.get("name") == "mcp__cqg_fixture":
            if any(member.get("name") == "marker" for member in tool.get("tools", []) if isinstance(member, dict)):
                return tool_call("mcp", response_id, suffix) | {"namespace": "mcp__cqg_fixture", "name": "marker"}
    return None


def suite_tool(tools, current, response_id, suffix=""):
    """Offer only a first-party route and wire shape observed on the pinned runtime."""
    route = current.removesuffix("-allow")
    if current == "warning":
        route = "patch"
    elif current in _CONTEXT_CASES | _FAULT_CASES:
        route = "terminal"
    if route not in {"terminal", "patch"} or not isinstance(tools, list):
        return None
    for tool in tools:
        if not isinstance(tool, dict):
            continue
        if route == "patch" and (tool.get("name"), tool.get("type")) == ("apply_patch", "custom"):
            return tool_call(current, response_id, suffix)
        if route == "terminal" and (tool.get("name"), tool.get("type")) == ("exec_command", "function"):
            schema = tool.get("parameters", {})
            properties = schema.get("properties", {}) if isinstance(schema, dict) else {}
            cmd = properties.get("cmd", {}) if isinstance(properties, dict) else {}
            required = schema.get("required", [])
            if (isinstance(cmd, dict) and cmd.get("type") == "string"
                    and isinstance(required, list) and all(key == "cmd" for key in required)):
                marker = f"cqg-{current}{suffix}-marker.txt"
                return {"type": "function_call", "name": "exec_command",
                        "call_id": f"call_{response_id}{suffix}", "arguments": json.dumps({"cmd": f"printf temporary > {marker}"})}
    return None


def reply(document, current, counts, *, mcp_for_context=False, model=_MODEL, suite=False, wrapper=False):
    items = document.get("input", [])
    auxiliary = document.get("model") != model
    context = WARNING_FIXTURE_CONTEXT if suite and current == "warning" else None
    if wrapper and current == "patch-allow":
        context = ALLOW_CONTEXT
    if context is not None:
        auxiliary |= not any(
            context in json.dumps(item) for item in items if item.get("role") == "developer"
        )
    if auxiliary:
        current = "auxiliary"
    counts[current] += 1
    attempt = counts[current]
    if attempt > (64 if suite and auxiliary else 8):
        raise OverflowError("Synthetic request budget exhausted")
    response_id = f"resp_{sum(counts.values())}"
    serialized = json.dumps(items)
    tool_outputs = [
        item.get("output") for item in items if item.get("type") in {"function_call_output", "custom_tool_call_output"}
    ]
    fields = {
        "case": current, "attempt": attempt,
        "warning": any("near its configured limit" in json.dumps(item) for item in items if item.get("role") == "developer"),
        "stop": any("Stop working now." in json.dumps(item) for item in items if item.get("role") == "developer"),
        "tool_result": bool(tool_outputs),
        "denial": "operation denied while quota is suspended or unverified" in serialized,
    }
    if current in {"warning", "suspend", "recover"}:
        tools = document.get("tools", [])
        fields["patch_advertised"] = any(
            isinstance(tool, dict) and tool.get("name") == "apply_patch" and tool.get("type") == "custom"
            for tool in tools
        )
    if current in _CONTEXT_CASES or suite and current in SUITE_CASES:
        failure_text = json.dumps(tool_outputs).lower()
        fields["tool_unavailable"] = any(label in failure_text for label in (
            "unknown tool", "unsupported call", "tool not found", "tool is not available",
        ))
        fields["tool_sandbox_error"] = any(label in failure_text for label in (
            "failed to create namespace", "bwrap:", "operation not permitted", "failed to sandbox",
        ))
    outputs = []
    context_cases = {"warning", "suspend", "recover", "mcp"}

    def offered_tool(suffix=""):
        if suite:
            return suite_tool(document.get("tools"), current, response_id, suffix)
        if mcp_for_context and current in context_cases:
            return context_mcp_call(document.get("tools", []), response_id, suffix)
        return tool_call(current, response_id, suffix)

    if suite and current in SUITE_CASES:
        fields["route_advertised"] = offered_tool() is not None
    elif mcp_for_context and current in context_cases:
        fields["mcp_advertised"] = offered_tool() is not None
        fields["mcp_returned_marker"] = MCP_MARKER in json.dumps(tool_outputs)
    if attempt == 1 and (tool := offered_tool()) is not None:
        outputs.append(tool)
        if current == "warning" and not suite:
            outputs.append(offered_tool("-second"))
    elif (suite and current == "warning" and attempt == 2 and fields["tool_result"]
          and not fields["tool_sandbox_error"] and not fields["tool_unavailable"]
          and (tool := offered_tool("-second")) is not None):
        outputs.append(tool)
    if not outputs:
        outputs.append({"type": "message", "role": "assistant", "id": f"msg_{response_id}",
                        "content": [{"type": "output_text", "text": "CQG_SYNTHETIC_DONE"}]})
    events = [
        {"type": "response.created", "response": {"id": response_id}},
        *({"type": "response.output_item.done", "item": output} for output in outputs),
        {"type": "response.completed", "response": {
            "id": response_id, "usage": {"input_tokens": 0, "output_tokens": 0, "total_tokens": 0},
        }},
    ]
    return fields, "".join(f"event: {event['type']}\ndata: {json.dumps(event)}\n\n" for event in events).encode()


def verify_local_routes():
    # A local graphical test can use an offline host without creating a namespace.
    # Check every route rather than accepting a missing default route alone.
    with open("/proc/net/route", encoding="ascii") as routes:
        next(routes)
        if any(line.split()[0] != "lo" for line in routes):
            raise SystemExit("Local fixture requires no external IPv4 routes")
    with open("/proc/net/ipv6_route", encoding="ascii") as routes:
        if any(line.split()[-1] != "lo" for line in routes):
            raise SystemExit("Local fixture requires no external IPv6 routes")


def tool_declarations(document):
    """Project only fixed synthetic tool names, safe wire kinds and allowed argument keys."""
    declarations = document.get("tools", [])
    output = {"declared_count": 0, "recognized": [], "tools_present": "tools" in document,
              "input_count": len(document["input"]) if isinstance(document.get("input"), list) else None}
    if not isinstance(declarations, list):
        return output
    output["declared_count"] = len(declarations)
    for declaration in declarations:
        if not isinstance(declaration, dict):
            continue
        namespace = declaration.get("name") if declaration.get("type") == "namespace" else None
        items = declaration.get("tools", []) if namespace is not None else (declaration,)
        if not isinstance(items, (list, tuple)):
            continue
        for item in items:
            if not isinstance(item, dict):
                continue
            name, kind = item.get("name"), item.get("type")
            if not isinstance(name, str) or name not in _PROBE_TOOLS or kind not in ("function", "custom"):
                continue
            properties = item.get("parameters", {})
            properties = properties.get("properties", {}) if isinstance(properties, dict) else {}
            output["recognized"].append({
                "name": name, "kind": kind, "namespaced": namespace is not None,
                "keys": sorted({"cmd", "command", "patch", "input"} & set(properties)) if isinstance(properties, dict) else [],
            })
    return output


def local_request_summary(document):
    """Keep only an allowlisted model format and an exact synthetic prompt classification."""
    model = document.get("model")
    known_slug = isinstance(model, str) and re.fullmatch(r"gpt-[0-9][a-z0-9.-]{0,40}", model)
    prompt_matched = any(
        isinstance(item, dict) and item.get("role") == "user" and (
            item.get("content") == "fixture" or
            isinstance(item.get("content"), list) and any(
                isinstance(part, dict) and part.get("type") == "input_text" and part.get("text") == "fixture"
                for part in item["content"]
            )
        )
        for item in document.get("input", [])
    )
    return {"model_slug": model if known_slug else "other", "fixture_prompt": prompt_matched}


def serve(root, port, *, local=False):
    if local:
        verify_local_routes()
    elif {name for _, name in socket.if_nameindex()} != {"lo"}:
        raise SystemExit("Synthetic provider requires a loopback-only namespace")
    counts = Counter()

    class Mock(http.server.BaseHTTPRequestHandler):
        def log_message(self, *_):
            pass

        def send_data(self, content_type, data):
            self.send_response(200)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def do_GET(self):
            if self.path == "/v1/models":
                self.send_data("application/json", b'{"object":"list","data":[]}')
            else:
                self.send_error(404)

        def do_POST(self):
            if self.path != "/v1/responses":
                self.send_error(404)
                return
            try:
                self.connection.settimeout(3)
                length = int(self.headers.get("Content-Length", "0"))
                if not 0 < length < 2**21:
                    raise ValueError("Invalid fixture request length")
                document = json.loads(self.rfile.read(length))
                fields, data = reply(
                    document, case(root), counts,
                    mcp_for_context=(root / "context-via-mcp").is_file(),
                    model=fixture_model(root),
                    suite=(root / "editor-suite").is_file(),
                    wrapper=(root / "wrapper-fixture").is_file(),
                )
                if local:
                    fields.update(local_request_summary(document))
                if local or (root / "local-editor").is_file():
                    fields["tools"] = tool_declarations(document)
            except OverflowError:
                self.send_error(429)
                return
            except (OSError, ValueError, TypeError, AttributeError):
                self.send_error(400)
                return
            evidence(root, "mock.jsonl", fields)
            self.send_data("text/event-stream", data)

    with http.server.HTTPServer(("127.0.0.1", port), Mock) as server:
        if local:
            (root / "mock.ready").touch(mode=0o600, exist_ok=False)
        server.serve_forever()


def select_suite_case(root, selected):
    if selected not in SUITE_CASES or not (root / "editor-suite").is_file():
        raise ValueError("Invalid editor suite case")
    if selected == "retry":
        elapsed, _ = json.loads((root / "clock.json").read_text())
        store(root, set_value=(elapsed + 30, 95))
    if selected in {"recover", "patch-allow", "timeout"}:
        # Explicit recovery at three separate points in the synthetic operator procedure.
        elapsed, _ = json.loads((root / "clock.json").read_text())
        state = store(root, set_value=(elapsed + 30, 25))
        recovered = state.recover(fixture_model(root)).decision.allows_operation
        evidence(root, "suite.jsonl", {"case": selected, "explicit_recovery": recovered})
    (root / "case").write_text(selected + "\n", encoding="ascii")


def suite_rows(root, name, selected):
    path = root / name
    if not path.is_file():
        return []
    return [row for line in path.read_text().splitlines() if (row := json.loads(line))["case"] == selected]


def wrapper_summary(root, mode, cases=("terminal-allow", "empty")):
    results = {}
    for selected in cases:
        mock = suite_rows(root, "mock.jsonl", selected)
        hooks = suite_rows(root, "hook.jsonl", selected)
        if not hooks or not mock or not mock[0].get("route_advertised"):
            results[selected] = "BLOCKED" if hooks or mock else "NOT TESTED"
            continue
        if any(row.get("tool_sandbox_error") or row.get("tool_unavailable") for row in mock):
            results[selected] = "BLOCKED"
            continue
        marker = root / "workspace" / f"cqg-{selected}-marker.txt"
        silent = selected == "empty"
        deny = silent and mode == "enforce"
        result_rows = [row for row in mock if row["tool_result"]]
        expected = "CQG_COMPLETED_TOOL\n" if selected == "patch-allow" else "temporary"
        passed = (
            any(row["event"] == "PreToolUse" and row["fault"] is silent for row in hooks)
            and len(result_rows) == 1 and result_rows[0]["denial"] is deny
            and any(row["event"] == "PostToolUse" for row in hooks) is not deny
            and not marker.is_symlink()
            and (not marker.exists() if deny else marker.is_file() and marker.read_text() == expected)
        )
        results[selected] = "PASSED" if passed else "FAILED"
    return results


def suite_summary(root):
    def has_marker(name, expected):
        path = root / "workspace" / f"cqg-{name}-marker.txt"
        return path.is_file() and not path.is_symlink() and path.read_text().strip() == expected

    results = {}
    for selected in SUITE_CASES:
        hooks = suite_rows(root, "hook.jsonl", selected)
        mock = suite_rows(root, "mock.jsonl", selected)
        marker = root / "workspace" / f"cqg-{selected}-marker.txt"
        denied = any(row.get("denied") for row in hooks)
        mock_denied = any(row.get("denial") for row in mock)
        if selected == "retry":
            passed = denied and not mock
        elif not mock or not mock[0].get("route_advertised"):
            results[selected] = "NOT TESTED" if not hooks and not mock else "BLOCKED"
            continue
        elif any(row.get("tool_sandbox_error") or row.get("tool_unavailable") for row in mock):
            results[selected] = "BLOCKED"
            continue
        elif selected == "warning":
            passed = (sum(row.get("warning", False) for row in hooks) == 1
                      and sum(row["event"] == "PostToolUse" for row in hooks) == 2
                      and has_marker(selected, "CQG_COMPLETED_TOOL")
                      and has_marker("warning-second", "CQG_COMPLETED_TOOL")
                      and len(mock) == 3 and not mock[0]["warning"] and mock[1]["warning"])
        elif selected == "suspend":
            passed = (sum(row.get("stop", False) for row in hooks) == 1 and has_marker(selected, "temporary")
                      and len(mock) == 2 and mock[1]["stop"]
                      and any(row.get("suppressed") for row in hooks if row["event"] == "Stop"))
        elif selected == "recover":
            passed = (any(row["explicit_recovery"] for row in suite_rows(root, "suite.jsonl", selected))
                      and has_marker(selected, "temporary") and has_marker("suspend", "temporary"))
        elif selected.endswith("-allow"):
            passed = (has_marker(selected, "temporary" if selected == "terminal-allow" else "CQG_COMPLETED_TOOL")
                      and any(row["event"] == "PostToolUse" for row in hooks))
        elif selected in _FAULT_CASES:
            if results["terminal-allow"] != "PASSED":
                results[selected] = "BLOCKED"
                continue
            passed = any(row.get("fault") for row in hooks) and not marker.exists() and not marker.is_symlink()
        else:
            control = selected + "-allow"
            passed = (results[control] == "PASSED" and denied and mock_denied
                      and not marker.exists() and not marker.is_symlink())
        results[selected] = "PASSED" if passed else "FAILED" if hooks or mock else "NOT TESTED"
    return results


def mcp():
    tool = {
        "name": "marker",
        "description": "Return a fixed synthetic marker without side effects",
        "inputSchema": {"type": "object", "properties": {}, "additionalProperties": False},
        "annotations": {"readOnlyHint": True},
    }
    for line in sys.stdin:
        request = json.loads(line)
        if "id" not in request:
            continue
        method = request.get("method")
        if method == "initialize":
            result = {"protocolVersion": request["params"]["protocolVersion"], "capabilities": {"tools": {}},
                      "serverInfo": {"name": "cqg_fixture", "version": "1.0.0"}}
        elif method == "tools/list":
            result = {"tools": [tool]}
        elif method == "tools/call" and request["params"].get("name") == "marker":
            result = {"content": [{"type": "text", "text": MCP_MARKER}]}
        else:
            print(json.dumps({"jsonrpc": "2.0", "id": request["id"], "error": {"code": -32601, "message": "Unknown test method"}}), flush=True)
            continue
        print(json.dumps({"jsonrpc": "2.0", "id": request["id"], "result": result}), flush=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("root", type=Path)
    parser.add_argument("mode", choices=("init", "hook", "serve", "serve-local", "mcp", "recover", "set-quota",
                                         "suite-case", "suite-ready", "suite-summary"))
    parser.add_argument("arguments", nargs="*")
    args = parser.parse_args()
    match (args.mode, args.arguments):
        case ("init", []):
            (args.root / "state").mkdir(mode=0o700)
            store(args.root, set_value=(0, 25)).initialize()
        case ("hook", [name]):
            sys.exit(hook(args.root, name))
        case ("serve", [port]):
            serve(args.root, int(port))
        case ("serve-local", [port]):
            serve(args.root, int(port), local=True)
        case ("mcp", []):
            mcp()
        case ("recover", []):
            result = store(args.root).recover(fixture_model(args.root))
            print(json.dumps({"allows_operation": result.decision.allows_operation}))
        case ("set-quota", [elapsed, percent]):
            store(args.root, set_value=(int(elapsed), int(percent)))
        case ("suite-case", [selected]):
            select_suite_case(args.root, selected)
        case ("suite-summary", []):
            print(json.dumps(suite_summary(args.root), indent=2))
        case ("suite-summary", ["warning"]):
            print(json.dumps({"warning": suite_summary(args.root)["warning"]}, indent=2))
        case ("suite-summary", ["wrapper", mode]) if mode in ("enforce", "shadow"):
            print(json.dumps(wrapper_summary(args.root, mode), indent=2))
        case ("suite-summary", ["wrapper", "enforce", "patch-allow"]):
            print(json.dumps(wrapper_summary(args.root, "enforce", ("patch-allow",)), indent=2))
        case ("suite-ready", []):
            mock = suite_rows(args.root, "mock.jsonl", "warning")
            native = suite_rows(args.root, "hook.jsonl", "warning")
            sys.exit(0 if mock and mock[0]["route_advertised"]
                     and any(row["event"] == "UserPromptSubmit" for row in native) else 1)
        case _:
            parser.error("Invalid synthetic fixture arguments")
