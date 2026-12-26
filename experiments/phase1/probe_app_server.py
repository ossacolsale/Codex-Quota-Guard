"""Offline diagnostic for an explicitly selected, reviewed local Codex executable."""

import argparse
import json
import os
from pathlib import Path
import selectors
import subprocess
import tempfile
import time
import uuid


def receive_reply(process, ready, pending, request_id):
    deadline = time.monotonic() + 10
    for _ in range(64):
        while (end := pending.find(b"\n")) < 0:
            if len(pending) >= 2**20:
                raise ValueError("Oversized App Server frame")
            remaining = deadline - time.monotonic()
            if remaining <= 0 or not ready.select(remaining):
                raise TimeoutError("App Server response deadline exceeded")
            chunk = os.read(process.stdout.fileno(), min(65536, 2**20 - len(pending)))
            if not chunk:
                raise EOFError("App Server closed its response stream")
            pending.extend(chunk)
        line = bytes(pending[:end])
        del pending[:end + 1]
        message = json.loads(line)
        if message.get("id") == request_id:
            return message
    raise ValueError("Too many unrelated App Server messages")


def inspect_schema(executable, scratch, environment):
    output = scratch / "schema"
    subprocess.run(
        [executable, "app-server", "generate-json-schema", "--out", output],
        cwd=scratch,
        env=environment,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        check=True,
        timeout=15,
    )
    expected_fields = {
        "GetAccountRateLimitsResponse": {"rateLimits", "rateLimitsByLimitId"},
        "AccountRateLimitsUpdatedNotification": {"rateLimits"},
        "TurnSteerParams": {"threadId", "expectedTurnId", "input"},
        "TurnInterruptParams": {"threadId", "turnId"},
        "HooksListResponse": {"data"},
    }
    for name, fields in expected_fields.items():
        (schema_path,) = output.rglob(f"{name}.json")
        schema = json.loads(schema_path.read_text(encoding="utf-8"))
        if not fields <= schema["properties"].keys():
            raise ValueError(f"{name}: required diagnostic fields missing")
        print(name, sorted(schema["properties"]))
        if name == "GetAccountRateLimitsResponse":
            definitions = schema["definitions"]
            snapshot = definitions["RateLimitSnapshot"]["properties"]
            window = definitions["RateLimitWindow"]["properties"]
            if not {"primary", "secondary", "limitId"} <= snapshot.keys():
                raise ValueError("Quota bucket schema is missing expected fields")
            if set(window) != {"usedPercent", "windowDurationMins", "resetsAt"}:
                raise ValueError("Quota window schema does not match the reviewed versions")
        if name == "HooksListResponse":
            events = schema["definitions"]["HookEventName"]["enum"]
            print("HookEventName", ", ".join(sorted(events)))


def probe(executable, scratch, environment):
    synthetic_id = str(uuid.uuid4())
    requests = (
        ("initialize", {"clientInfo": {"name": "cqg_phase1_probe", "version": "0.1.0"}}),
        ("account/rateLimits/read", None),
        (
            "turn/steer",
            {
                "threadId": synthetic_id,
                "expectedTurnId": synthetic_id,
                "input": [{"type": "text", "text": "synthetic input"}],
            },
        ),
        ("turn/interrupt", {"threadId": synthetic_id, "turnId": synthetic_id}),
        ("hooks/list", {"cwds": [str(scratch)]}),
    )
    with subprocess.Popen(
        [
            executable, "app-server", "--listen", "stdio://",
            "-c", 'cli_auth_credentials_store="file"',
            "-c", "analytics.enabled=false",
        ],
        cwd=scratch,
        env=environment,
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
        bufsize=0,
    ) as process, selectors.DefaultSelector() as ready:
        ready.register(process.stdout, selectors.EVENT_READ)
        pending = bytearray()
        try:
            for request_id, (method, params) in enumerate(requests, 1):
                request = {"method": method, "id": request_id}
                if params is not None:
                    request["params"] = params
                process.stdin.write(json.dumps(request).encode() + b"\n")
                reply = receive_reply(process, ready, pending, request_id)
                if method == "initialize":
                    if "result" not in reply:
                        raise ValueError("Initialization was rejected")
                    print("initialize: accepted")
                    process.stdin.write(b'{"method":"initialized"}\n')
                    continue
                if method == "hooks/list":
                    if not isinstance(reply.get("result", {}).get("data"), list):
                        raise ValueError("Hook discovery did not return a list")
                    print("hooks/list: accepted in isolated cwd")
                    continue
                error = reply.get("error", {})
                detail = error.get("message", "").lower()
                expected = "authentication required" if method == "account/rateLimits/read" else "not found"
                if error.get("code") != -32600 or expected not in detail:
                    raise ValueError(f"{method}: unexpected reply")
                print(f"{method}: rejected ({expected})")
        finally:
            process.stdin.close()
            try:
                process.wait(timeout=3)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait(timeout=3)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("executable", type=Path, help="Absolute path to the native Codex binary")
    args = parser.parse_args()
    if not args.executable.is_absolute() or not os.access(args.executable, os.X_OK):
        parser.error("Provide an absolute path to the reviewed local executable")
    with tempfile.TemporaryDirectory(prefix="cqg-phase1-") as directory:
        scratch = Path(directory)
        environment = {
            "HOME": directory,
            "CODEX_HOME": directory,
            "XDG_CONFIG_HOME": directory,
            "XDG_DATA_HOME": directory,
            "XDG_CACHE_HOME": directory,
            "XDG_STATE_HOME": directory,
            "PATH": "/usr/bin:/bin",
        }
        inspect_schema(args.executable, scratch, environment)
        probe(args.executable, scratch, environment)


if __name__ == "__main__":
    main()
