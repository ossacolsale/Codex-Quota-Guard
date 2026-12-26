"""Recovered Phase 1.1 Responses mock. Use only in a loopback-only test namespace."""

import argparse
from collections import Counter
import http.server
import json
from pathlib import Path
import socket


CASES = (
    "CQGDENYPROMPT", "CQGCONTEXT", "CQGTOOLDENY", "CQGTOOLFAILURE", "CQGSTOP",
)
TOOL_MARKERS = {
    "CQGTOOLDENY": "cqg-block-marker.txt",
    "CQGTOOLFAILURE": "cqg-failure-marker.txt",
}


def make_reply(payload, counts):
    items = payload.get("input", [])
    users = [item.get("content") for item in items if item.get("role") == "user"]
    last_user = users[-1] if users else None
    if isinstance(last_user, list):
        last_user = "".join(str(part.get("text", "")) for part in last_user)
    case = next((name for name in CASES if isinstance(last_user, str) and name in last_user), "ancillary")
    if payload.get("model") == "gpt-6-luna":
        case = "auxiliary"

    counts[case] += 1
    attempt = counts[case]
    if attempt > 8:
        raise OverflowError("Synthetic request budget exhausted")

    evidence = {
        "case": case,
        "attempt": attempt,
        "context": any(
            item.get("role") == "developer" and "CQG_CONTEXT_MARKER" in json.dumps(item)
            for item in items
        ),
        "deny_feedback": "CQG_SYNTHETIC_TOOL_DENY" in json.dumps(items),
        "unexpected_continuation": "CQG_UNEXPECTED_CONTINUATION" in json.dumps(items),
    }
    response_id = f"resp_{sum(counts.values())}"
    marker = TOOL_MARKERS.get(case)
    if marker and attempt == 1 and not any(item.get("type") == "custom_tool_call_output" for item in items):
        output = {
            "type": "custom_tool_call",
            "name": "apply_patch",
            "call_id": f"call_{response_id}",
            "input": f"*** Begin Patch\n*** Add File: {marker}\n+temporary marker\n*** End Patch\n",
        }
    else:
        text = "CQG_STOP_BASE" if case == "CQGSTOP" and attempt == 1 else "CQG_MOCK_DONE"
        output = {
            "type": "message",
            "role": "assistant",
            "id": f"msg_{response_id}",
            "content": [{"type": "output_text", "text": text}],
        }
    events = [
        {"type": "response.created", "response": {"id": response_id}},
        {"type": "response.output_item.done", "item": output},
        {
            "type": "response.completed",
            "response": {
                "id": response_id,
                "usage": {"input_tokens": 0, "output_tokens": 0, "total_tokens": 0},
            },
        },
    ]
    reply = "".join(f"event: {event['type']}\ndata: {json.dumps(event)}\n\n" for event in events)
    return evidence, reply.encode()


def serve(port, evidence_path):
    if {name for _, name in socket.if_nameindex()} != {"lo"}:
        raise SystemExit("Run this synthetic server in a private loopback-only namespace")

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
                fields, reply = make_reply(json.loads(self.rfile.read(length)), counts)
            except OverflowError:
                self.send_error(429)
                return
            except (OSError, ValueError, TypeError, AttributeError):
                self.send_error(400)
                return
            with evidence_path.open("a", encoding="utf-8") as evidence:
                evidence.write(json.dumps(fields) + "\n")
            self.send_data("text/event-stream", reply)

    with http.server.HTTPServer(("127.0.0.1", port), Mock) as server:
        server.serve_forever()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--port", type=int, required=True)
    parser.add_argument("--evidence", type=Path, required=True)
    args = parser.parse_args()
    serve(args.port, args.evidence)
