"""Native-hook response adapter."""

from enum import Enum
import hashlib
import json
import os
import select
import subprocess
import time
from typing import BinaryIO, Callable

from ._json import strict_loads
from ._record import Advisory, CheckpointResponse, FALLBACK_TURN
from ._files import BusyStore, UnsafeStore
from .quota import Failure, valid_identifier
from .decision import State
from .state_store import StateStore


class HookEvent(Enum):
    USER_PROMPT_SUBMIT = "UserPromptSubmit"
    PRE_TOOL_USE = "PreToolUse"
    POST_TOOL_USE = "PostToolUse"
    STOP = "Stop"
    PERMISSION = "PermissionRequest"
    SESSION_START = "SessionStart"
    PRE_COMPACT = "PreCompact"
    POST_COMPACT = "PostCompact"
    SUBAGENT_START = "SubagentStart"
    SUBAGENT_STOP = "SubagentStop"


LEGACY_EVENTS = (HookEvent.USER_PROMPT_SUBMIT, HookEvent.PRE_TOOL_USE, HookEvent.POST_TOOL_USE, HookEvent.STOP)
_END_EVENTS = (HookEvent.STOP, HookEvent.SUBAGENT_STOP)


_MAX_HOOK_BYTES = 256 * 1024
_HOOK_INPUT_TIMEOUT = 0.4
_CANDIDATE_TOOLS = frozenset({"Bash", "exec_command", "apply_patch"})


_STOP_CONTEXT = "Stop working now. Do not retry tools or continue this task. Wait for the user to resume."
_DENY_REASON = "Codex Quota Guard: operation denied while quota is suspended or unverified."
_WARNING_CONTEXT = "Codex Quota Guard: a quota window is near its configured limit."
_UNAVAILABLE_MESSAGE = "Codex Quota Guard could not verify quota state."
_CHECKPOINT_RESPONSES = {
    HookEvent.USER_PROMPT_SUBMIT: CheckpointResponse.PROMPT_DENIAL,
    HookEvent.PRE_TOOL_USE: CheckpointResponse.TOOL_DENIAL,
    HookEvent.POST_TOOL_USE: CheckpointResponse.OBSERVATION_ONLY,
    HookEvent.STOP: CheckpointResponse.STOP_SUPPRESSION,
}


class HooksDisabled(Exception):
    """The owner explicitly disabled the matching deployed hooks."""


def unavailable_response(event: HookEvent, reason: str = _DENY_REASON) -> dict:
    if event is HookEvent.USER_PROMPT_SUBMIT:
        return {"decision": "block", "reason": reason}
    if event is HookEvent.PRE_TOOL_USE:
        return {"hookSpecificOutput": {
            "hookEventName": event.value,
            "permissionDecision": "deny",
            "permissionDecisionReason": reason,
        }}
    if event is HookEvent.POST_TOOL_USE:
        return {"systemMessage": _UNAVAILABLE_MESSAGE if reason == _DENY_REASON else reason}
    if event is HookEvent.PERMISSION:
        return {"hookSpecificOutput": {"hookEventName": event.value,
                                       "decision": {"behavior": "deny", "message": reason}}}
    if event is HookEvent.SUBAGENT_START:
        return {"hookSpecificOutput": {"hookEventName": event.value, "additionalContext":
                                       _STOP_CONTEXT if reason == _DENY_REASON else f"{reason} {_STOP_CONTEXT}"}}
    if event in (*_END_EVENTS, HookEvent.SESSION_START, HookEvent.PRE_COMPACT, HookEvent.POST_COMPACT):
        return {"continue": False, "stopReason": reason}
    raise ValueError("Unsupported native hook entrypoint")


def _failure_reason(failure: Failure) -> str:
    if failure is Failure.MODEL_INCOMPATIBLE:
        return "Codex Quota Guard: model incompatible or shared Codex meter not verified (model_incompatible)."
    return f"Codex Quota Guard: quota verification failed ({failure.value}). Check cqg status."


def _denial_reason(decision) -> str:
    if decision.failure:
        return _failure_reason(decision.failure)
    if decision.state is State.SUSPENDED:
        if decision.triggering_windows:
            windows = ", ".join("5-hour" if window.value == 300 else "weekly" for window in decision.triggering_windows)
            return f"Codex Quota Guard: quota suspension threshold reached ({windows})."
        return "Codex Quota Guard: ordinary account quota unavailable."
    return "Codex Quota Guard: quota admission withheld. Check cqg status."


def _project(event: HookEvent, payload: bytes, qualified_tools: frozenset[str] | None) -> tuple[str, str, bool]:
    """Project only identifiers needed for the decision. Never retain hook content."""
    try:
        if len(payload) > _MAX_HOOK_BYTES:
            raise ValueError("Hook input exceeds its size limit")
        document = strict_loads(payload)
        if not isinstance(document, dict) or document.get("hook_event_name") != event.value:
            raise ValueError("Unexpected hook event")
        if event in (HookEvent.PRE_TOOL_USE, HookEvent.POST_TOOL_USE, HookEvent.PERMISSION):
            tool = document.get("tool_name")
            if not valid_identifier(tool) or (qualified_tools is not None and tool not in qualified_tools):
                raise ValueError("Unqualified tool event")
        model = document.get("model")
        if not valid_identifier(model):
            raise ValueError("Missing or invalid model")
        session, turn = document.get("session_id"), document.get("turn_id")
        key = FALLBACK_TURN
        if event is HookEvent.POST_TOOL_USE and valid_identifier(session) and valid_identifier(turn):
            encoded = json.dumps([session, turn], separators=(",", ":")).encode()
            key = hashlib.sha256(b"cqg-hook-turn\0" + encoded).hexdigest()
        return model, key, False
    except (ValueError, RecursionError):
        return "", FALLBACK_TURN, True


def hook_response(
    event: HookEvent,
    payload: bytes,
    store: StateStore,
    *,
    qualified_tools: frozenset[str] | None = frozenset({"apply_patch"}),
) -> dict:
    """Use a trusted event selected by the entrypoint, independent of stdin."""
    response, _ = _evaluate_hook(event, payload, store, qualified_tools)
    return response


def _evaluate_hook(event, payload, store, qualified_tools):
    if not isinstance(event, HookEvent):
        raise ValueError("Unsupported native hook entrypoint")
    model, key, invalid = _project(event, payload, qualified_tools)
    outcome = store.check(
        model, refresh=event not in _END_EVENTS,
        warning_context=event in (HookEvent.USER_PROMPT_SUBMIT, HookEvent.POST_TOOL_USE),
        stop_turn=key if event is HookEvent.POST_TOOL_USE else None,
        invalid_input=invalid,
        denial_response=_CHECKPOINT_RESPONSES.get(event, CheckpointResponse.OBSERVATION_ONLY),
    )

    failure = outcome.decision.failure
    if outcome.overridden:
        return {}, failure
    if outcome.advisory is not None:
        context = f"{_denial_reason(outcome.decision)} {_STOP_CONTEXT}" if outcome.advisory is Advisory.STOP else _WARNING_CONTEXT
        return {"hookSpecificOutput": {"hookEventName": event.value, "additionalContext": context}}, failure

    if event is HookEvent.POST_TOOL_USE:
        if failure in (Failure.STORE_BUSY, Failure.UNSAFE_STATE, Failure.INVALID,
                       Failure.UNSUPPORTED, Failure.MODEL_INCOMPATIBLE):
            return unavailable_response(event, _failure_reason(failure)), failure
        return {}, failure

    if outcome.decision.allows_operation:
        return {}, failure

    return unavailable_response(event, _denial_reason(outcome.decision)), failure


def run_hook(event: HookEvent, stdin: BinaryIO, stdout: BinaryIO, store: StateStore) -> None:
    """Read one bounded native input and emit a single JSON response.

    The native caller is responsible for closing stdin and enforcing its hook timeout.
    """
    try:
        payload = stdin.read(_MAX_HOOK_BYTES + 1)
    except OSError:
        payload = b""
    _write_response(stdout, hook_response(event, payload, store))


def _read_input(stdin: BinaryIO, timeout: float) -> bytes:
    fd = stdin.fileno()
    deadline = time.monotonic() + timeout
    waiter = select.poll()
    waiter.register(fd, select.POLLIN)
    received = bytearray()
    os.set_blocking(fd, False)
    while len(received) <= _MAX_HOOK_BYTES:
        remaining = deadline - time.monotonic()
        if remaining <= 0 or not waiter.poll(max(1, int(remaining * 1000))):
            return b""
        try:
            block = os.read(fd, min(65536, _MAX_HOOK_BYTES + 1 - len(received)))
        except BlockingIOError:
            continue
        if not block:
            return bytes(received)
        received.extend(block)
    return b""


def hook_entry(event: HookEvent, stdin: BinaryIO, stdout: BinaryIO, open_store: Callable[[], StateStore],
               *, shadow: bool = False, notify=None) -> None:
    """Run one synchronous command hook with a bounded input and a single response."""
    store = None
    failure = None
    try:
        payload = _read_input(stdin, _HOOK_INPUT_TIMEOUT)
        if shadow:
            model, _, invalid = _project(event, payload, _CANDIDATE_TOOLS)
            if not invalid:
                store = open_store()
                store.observe_shadow(model, refresh=event is not HookEvent.STOP)
            result = {}
        elif payload:
            store = open_store()
            result, failure = _evaluate_hook(event, payload, store, None)
        else:
            result = unavailable_response(event, _failure_reason(Failure.INVALID))
    except HooksDisabled:
        result = {}
    except (BusyStore, TimeoutError, UnsafeStore, OSError, ValueError, RecursionError) as error:
        failure = (Failure.STORE_BUSY if isinstance(error, BusyStore) else
                   Failure.TIMEOUT if isinstance(error, TimeoutError) else Failure.UNSAFE_STATE)
        result = {} if shadow else unavailable_response(event, _failure_reason(failure))
        store = None
    _write_response(stdout, result)
    if store is not None and not shadow:
        try:
            if event is HookEvent.POST_TOOL_USE or event is HookEvent.SUBAGENT_START:
                action = "advisory" if result else "neutral"
            elif "additionalContext" in result.get("hookSpecificOutput", {}):
                action = "advisory"
            else:
                action = "deny" if result else "neutral"
            store.record_response(event.value, action, failure=failure)
        except (BusyStore, UnsafeStore, OSError, ValueError, RecursionError):
            pass
    if store is not None and notify is not None:
        try:
            model, _, invalid = _project(event, payload, _CANDIDATE_TOOLS if shadow else None)
            if not invalid and (message := store.claim_desktop_notice(model)):
                notify(message, shadow=shadow)
        except (BusyStore, UnsafeStore, OSError, ValueError, RecursionError, subprocess.SubprocessError):
            pass


def _write_response(stdout: BinaryIO, response: dict) -> None:
    data = (json.dumps(response, separators=(",", ":")) + "\n").encode()
    if stdout.write(data) != len(data):
        raise OSError("Incomplete hook response")
    stdout.flush()
