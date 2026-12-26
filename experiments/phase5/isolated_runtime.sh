#!/usr/bin/env bash
# Native Codex experiment using only simulated quota and inference.
set -euo pipefail
export PATH=/usr/bin:/usr/sbin:/bin

mode=${1:-review}
if (( $# > 1 )) || [[ $mode != review && $mode != --preflight ]]; then
    printf '%s\n' 'Usage: bash experiments/phase5/isolated_runtime.sh [--preflight]' >&2
    exit 2
fi

project=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/../.." && pwd -P)
revision=openai.chatgpt-26.1201.41126-linux-x64
native="$HOME/.vscode/extensions/$revision/bin/linux-x86_64/codex"
expected=e18b4d036fcb5e49b978d31846234eb4090ebc71dfb22db6b4bfe914a23af670

umask 077
stage=$(mktemp -d /tmp/cqg-phase5-runtime-XXXXXXXX)
trap 'rm -rf -- "$stage"' EXIT
mkdir -- "$stage/profile" "$stage/home" "$stage/workspace"
install -m 500 -- "$native" "$stage/codex"
printf '%s  %s\n' "$expected" "$stage/codex" | sha256sum --check --status

cat > "$stage/profile/config.toml" <<'TOML'
model_provider = "cqg_fixture"
model = "gpt-5.4"
web_search = "disabled"
sandbox_mode = "workspace-write"
approval_policy = "never"
check_for_update_on_startup = false
[analytics]
enabled = false
[features]
hooks = true
apps = false
plugins = false
code_mode = false
[model_providers.cqg_fixture]
name = "CQG local fixture"
base_url = "http://127.0.0.1:8765/v1"
wire_api = "responses"
requires_openai_auth = false
supports_websockets = false
[mcp_servers.cqg_fixture]
command = "/usr/bin/python3"
args = ["-m", "experiments.phase5.editor_fixture", "/mnt", "mcp"]
[mcp_servers.cqg_fixture.env]
PYTHONPATH = "/probe"
TOML
touch "$stage/context-via-mcp"

/usr/bin/python3 - "$stage/profile/hooks.json" <<'PY'
import json
import sys
from pathlib import Path

hooks = {}
for event in ("UserPromptSubmit", "PreToolUse", "PostToolUse", "Stop"):
    handler = {
        "type": "command",
        "command": f"PYTHONPATH=/probe /usr/bin/python3 -m experiments.phase5.editor_fixture /mnt hook {event}",
        "timeout": 3,
    }
    group = {"hooks": [handler]}
    if event in ("PreToolUse", "PostToolUse"):
        group["matcher"] = "^(apply_patch|mcp__cqg_fixture__marker)$"
    if event == "PreToolUse":
        handler["onFailure"] = "block"
    hooks[event] = [group]
Path(sys.argv[1]).write_text(json.dumps({"hooks": hooks}, indent=2) + "\n")
PY

namespace=(
    /usr/bin/bwrap --unshare-net --unshare-pid --unshare-ipc --die-with-parent --cap-drop ALL --clearenv
    --ro-bind /usr /usr --symlink usr/bin /bin --symlink usr/lib /lib --symlink usr/lib64 /lib64
    --proc /proc --dev /dev --tmpfs /tmp --tmpfs /run
    --bind "$stage" /mnt --ro-bind "$stage/codex" /codex
    --ro-bind "$project/codex_quota_guard" /probe/codex_quota_guard
    --ro-bind "$project/experiments/phase5" /probe/experiments/phase5
    --setenv TERM "${TERM:-xterm}" --setenv LANG C.UTF-8 --setenv PATH /usr/bin:/usr/sbin:/bin
    --setenv HOME /mnt/home --setenv CODEX_HOME /mnt/profile --setenv PYTHONPATH /probe
    --chdir /mnt/workspace
)

"${namespace[@]}" /bin/bash -eu -c '
    test ! -e /home
    test -z "$(ip -4 route show table main)" && test -z "$(ip -6 route show table main)"
    fixture=(/usr/bin/python3 -m experiments.phase5.editor_fixture /mnt)
    "${fixture[@]}" init
    printf "baseline\n" >/mnt/case
    "${fixture[@]}" serve 8765 &
    mock=$!
    trap "kill $mock 2>/dev/null || true" EXIT
    for attempt in 1 2 3 4 5; do
        if curl -fsS --noproxy "*" --max-time 1 http://127.0.0.1:8765/v1/models >/dev/null 2>&1; then
            break
        fi
        sleep 0.1
    done
    kill -0 "$mock"
    curl -fsS --noproxy "*" --max-time 1 http://127.0.0.1:8765/v1/models >/dev/null
    run_case() {
        local status=0
        printf "%s\n" "$1" >/mnt/case
        timeout --kill-after=2s 20s /codex --no-daemon exec --ephemeral --skip-git-repo-check \
            "CQG synthetic $1" >/dev/null 2>&1 || status=$?
        printf "Case %s, CLI exit %s\n" "$1" "$status"
    }
    run_case baseline
    if ! test -s /mnt/mock.jsonl || test -s /mnt/hook.jsonl; then
        printf "%s\n" "Baseline did not reach the mock without hooks." >&2
        exit 1
    fi
    printf "%s\n" "Untrusted baseline reached the loopback mock."
    if [[ $1 == --preflight ]]; then exit 0; fi
    printf "%s\n" "Open /hooks, inspect and approve the four disposable commands, then exit with /exit."
    timeout --foreground --kill-after=2s 180s /codex --no-daemon --no-alt-screen
    run_case baseline
    if ! test -s /mnt/hook.jsonl; then
        printf "%s\n" "No approved hook ran in the disposable profile." >&2
        exit 1
    fi
    run_case warning
    run_case suspend
    run_case prompt
    run_case retry
    "${fixture[@]}" set-quota 75 20
    "${fixture[@]}" recover
    run_case recover
    run_case mcp
    for report in /mnt/hook.jsonl /mnt/mock.jsonl; do
        if test -f "$report"; then cat -- "$report"; fi
    done
    /usr/bin/python3 - <<"PY"
import json
from pathlib import Path

def records(name):
    path = Path("/mnt") / name
    return [json.loads(line) for line in path.read_text().splitlines()] if path.is_file() else []

def observed(rows, **expected):
    return any(all(row.get(key) == value for key, value in expected.items()) for row in rows)

hooks, mock = (records(name) for name in ("hook.jsonl", "mock.jsonl"))
warning_hooks = [hook for hook in hooks if hook["case"] == "warning" and hook["event"] == "PostToolUse"]
stop_rounds = sum(row["case"] == "suspend" for row in mock)
checks = {
    "prompt_suspension": observed(hooks, case="prompt", event="UserPromptSubmit", denied=True)
    and not observed(mock, case="prompt"),
    "persistent_suspension": observed(hooks, case="retry", event="UserPromptSubmit", denied=True)
    and not observed(mock, case="retry"),
    "manual_recovery": observed(hooks, case="recover", event="UserPromptSubmit", denied=False)
    and observed(mock, case="recover"),
    "mcp_denial": observed(hooks, case="mcp", event="PreToolUse", denied=True)
    and observed(mock, case="mcp", denial=True)
    and not observed(mock, case="mcp", mcp_returned_marker=True),
    "warning_context": len(warning_hooks) == 2 and sum(hook["warning"] for hook in warning_hooks) == 1
    and observed(mock, case="warning", warning=True, mcp_returned_marker=True),
    "stop_context": observed(hooks, case="suspend", event="PostToolUse", stop=True)
    and observed(mock, case="suspend", stop=True, mcp_returned_marker=True)
    and stop_rounds == 2,
}
print(json.dumps(checks))
raise SystemExit(0 if all(checks.values()) else 1)
PY
' isolated-runtime "$mode"
