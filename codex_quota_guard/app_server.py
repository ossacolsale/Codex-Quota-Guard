"""Versioned, bounded stdio exchange over an owned child."""

from enum import Enum
from dataclasses import replace
import json
import os
from pathlib import PurePosixPath
import selectors
import subprocess
import time
from typing import BinaryIO, Callable, Protocol

from . import __version__
from ._files import BusyStore, UnsafeStore
from ._json import strict_loads
from .quota import (
    AccountBinding, Failure, ReadError, Snapshot, normalize_quota, valid_identifier, valid_time, validate_user,
)


_FRAME_BYTES = 256 * 1024
_TOTAL_BYTES = 1024 * 1024
_FRAME_COUNT = 32


class RuntimeVersion(Enum):
    ALPHA_4_1 = "0.173.0-alpha.4.1"
    ALPHA_17 = "0.174.0-alpha.17"
    ALPHA_10 = "0.176.0-alpha.10"

    @property
    def requires_remote_control_status(self) -> bool:
        return self in (RuntimeVersion.ALPHA_17, RuntimeVersion.ALPHA_10)


class OwnedChild(Protocol):
    """The factory owns process creation and delegates only this child's cleanup.

    Use dedicated raw stdin/stdout pipes and discard stderr at launch.
    Future wrappers must also own and clean up any child process group.
    """

    stdin: BinaryIO
    stdout: BinaryIO

    def wait(self, timeout: float) -> int: ...
    def terminate(self) -> None: ...
    def kill(self) -> None: ...


class _Exchange:
    def __init__(self, child: OwnedChild, deadline: float, selector: selectors.BaseSelector, version: RuntimeVersion):
        self.child = child
        self.deadline = deadline
        self.selector = selector
        self.pending = bytearray()
        self.bytes_read = 0
        self.frames_read = 0
        self.auth_ready = False
        self.version = version
        self.remote_control_disabled = False
        self.configuration_warning = False
        self.rate_updates: list[dict] = []
        self.quota_received = False
        os.set_blocking(child.stdin.fileno(), False)
        os.set_blocking(child.stdout.fileno(), False)

    def _remaining(self) -> float:
        remaining = self.deadline - time.monotonic()
        if remaining <= 0:
            raise ReadError(Failure.TIMEOUT)
        return remaining

    def _wait(self, stream: BinaryIO, event: int) -> None:
        self.selector.register(stream, event)
        try:
            if not self.selector.select(self._remaining()):
                raise ReadError(Failure.TIMEOUT)
        finally:
            self.selector.unregister(stream)

    def send(self, message: dict) -> None:
        pending = memoryview((json.dumps(message, separators=(",", ":")) + "\n").encode())
        while pending:
            self._wait(self.child.stdin, selectors.EVENT_WRITE)
            try:
                count = os.write(self.child.stdin.fileno(), pending)
            except BlockingIOError:
                continue
            if count == 0:
                raise ReadError(Failure.IO)
            pending = pending[count:]

    def _read(self) -> dict | None:
        while True:
            self._remaining()
            end = self.pending.find(b"\n")
            if end >= 0:
                if end >= _FRAME_BYTES or self.frames_read >= _FRAME_COUNT:
                    raise ReadError(Failure.OVERSIZED)
                break
            if len(self.pending) >= _FRAME_BYTES:
                raise ReadError(Failure.OVERSIZED)
            self._wait(self.child.stdout, selectors.EVENT_READ)
            try:
                chunk = os.read(self.child.stdout.fileno(), min(65536, _TOTAL_BYTES - self.bytes_read + 1))
            except BlockingIOError:
                continue
            if not chunk:
                if self.pending:
                    raise ReadError(Failure.INVALID)
                return None
            self.bytes_read += len(chunk)
            if self.bytes_read > _TOTAL_BYTES:
                raise ReadError(Failure.OVERSIZED)
            self.pending.extend(chunk)

        line = bytes(self.pending[:end])
        del self.pending[:end + 1]
        self.frames_read += 1
        try:
            message = strict_loads(line)
        except (ValueError, RecursionError):
            raise ReadError(Failure.INVALID) from None
        if not isinstance(message, dict) or message.get("jsonrpc", "2.0") != "2.0":
            raise ReadError(Failure.INVALID)
        self._remaining()
        return message

    def _notification(self, message: dict) -> None:
        if self.version.requires_remote_control_status and "emittedAtMs" in message:
            emitted_at = message["emittedAtMs"]
            if type(emitted_at) is not int or emitted_at < 0:
                raise ReadError(Failure.INVALID)
            # This envelope timestamp does not date a quota observation.
            message = {key: value for key, value in message.items() if key != "emittedAtMs"}
        if not message.keys() <= {"jsonrpc", "method", "params"}:
            raise ReadError(Failure.UNEXPECTED_MESSAGE)
        params = message.get("params")
        if not isinstance(params, dict):
            raise ReadError(Failure.INVALID)
        method = message.get("method")
        if method == "account/updated":
            if self.auth_ready or params.get("reason") != "workspaceRoutingReady":
                raise ReadError(Failure.BINDING_MISMATCH)
            if params.get("authMode") is None:
                raise ReadError(Failure.AUTH_UNAVAILABLE)
            if params["authMode"] != "chatgpt":
                raise ReadError(Failure.UNSUPPORTED)
            self.auth_ready = True
        elif method == "account/rateLimits/updated":
            if not isinstance(params.get("rateLimits"), dict):
                raise ReadError(Failure.INVALID)
            self.rate_updates.append(params["rateLimits"])
        elif method == "configWarning":
            self.configuration_warning = True
            raise ReadError(Failure.INVALID)
        elif method == "remoteControl/status/changed" and self.version.requires_remote_control_status:
            if (
                params.keys() != {"status", "serverName", "installationId", "environmentId"}
                or params["status"] != "disabled"
                or params["environmentId"] is not None
                or not isinstance(params["serverName"], str)
                or not isinstance(params["installationId"], str)
            ):
                raise ReadError(Failure.UNEXPECTED_MESSAGE)
            self.remote_control_disabled = True
        elif method != "deprecationNotice":
            raise ReadError(Failure.UNEXPECTED_MESSAGE)

    def request(self, request_id: int, method: str, params: dict) -> dict:
        self.send({"id": request_id, "method": method, "params": params})
        while (message := self._read()) is not None:
            if "id" not in message:
                self._notification(message)
                continue
            if type(message["id"]) is not int or message["id"] != request_id or "method" in message:
                raise ReadError(Failure.UNEXPECTED_MESSAGE)
            fields = message.keys() - {"jsonrpc"}
            if fields == {"id", "result"}:
                result = message["result"]
                if not isinstance(result, dict):
                    raise ReadError(Failure.INVALID)
                if method == "account/rateLimits/read":
                    self.quota_received = True
                return result
            if fields == {"id", "error"}:
                error = message["error"]
                if not isinstance(error, dict) or type(error.get("code")) is not int or not isinstance(error.get("message"), str):
                    raise ReadError(Failure.INVALID)
                raise ReadError(Failure.RPC_ERROR)
            raise ReadError(Failure.INVALID)
        raise ReadError(Failure.IO)

    def finish(self) -> None:
        while not self.auth_ready:
            message = self._read()
            if message is None:
                raise ReadError(Failure.BINDING_MISMATCH)
            self._notification(message)
        self.child.stdin.close()
        # Prefer discarding a result over accepting it before a queued identity change.
        while (message := self._read()) is not None:
            self._notification(message)

    def reject_superseded(self, snapshot: Snapshot) -> None:
        windows = {item.window.value: item for item in snapshot.windows}
        for update in self.rate_updates:
            bucket = update.get("limitId")
            if not valid_identifier(bucket):
                raise ReadError(Failure.SUPERSEDED)
            if bucket != "codex":
                continue
            if update.get("rateLimitReachedType") is not None or (
                "ordinaryUsageAllowed" in update
                and update["ordinaryUsageAllowed"] is not snapshot.ordinary_usage_allowed
            ):
                raise ReadError(Failure.SUPERSEDED)
            seen = set()
            for slot in ("primary", "secondary"):
                item = update.get(slot)
                if item is None:
                    continue
                if not isinstance(item, dict):
                    raise ReadError(Failure.INVALID)
                duration = item.get("windowDurationMins")
                if type(duration) is not int or duration not in windows or duration in seen:
                    raise ReadError(Failure.SUPERSEDED)
                seen.add(duration)
                reading = windows[duration]
                used = item.get("usedPercent")
                if type(used) is not int or used != reading.used_percent:
                    raise ReadError(Failure.SUPERSEDED)
                if "resetsAt" in item and (
                    type(item["resetsAt"]) is not int or item["resetsAt"] != reading.resets_at
                ):
                    raise ReadError(Failure.SUPERSEDED)
            if not seen:
                raise ReadError(Failure.SUPERSEDED)


def identity_exchange(exchange: _Exchange, reader_home: str, validate_before, *, on_step=None):
    """Run the fixed allowlist. The diagnostic may record durations, never payloads."""
    def request(request_id, method, params, step):
        started = time.monotonic()
        try:
            return exchange.request(request_id, method, params)
        finally:
            if on_step is not None:
                on_step(step, started)

    result = request(1, "initialize", {"clientInfo": {"name": "codex_quota_guard", "version": __version__}}, "initialize")
    if result.get("platformOs") != "linux" or result.get("platformFamily") != "unix":
        raise ReadError(Failure.UNSUPPORTED)
    if result.get("codexHome") != reader_home:
        raise ReadError(Failure.BINDING_MISMATCH)
    if not isinstance(result.get("userAgent"), str) or not result["userAgent"].strip():
        raise ReadError(Failure.INVALID)
    exchange.send({"method": "initialized"})
    first = request(2, "account/read", {"refreshToken": False}, "account_before")
    if exchange.version.requires_remote_control_status and not exchange.remote_control_disabled:
        raise ReadError(Failure.UNSUPPORTED)
    user = validate_before(first)
    quota = request(3, "account/rateLimits/read", {"excludeResetCreditDetails": True}, "quota")
    last = request(4, "account/read", {"refreshToken": False}, "account_after")
    return user, quota, last


def _collect(child: OwnedChild, deadline: float, binding: AccountBinding, reader_home: str, sampled_at: float,
             version: RuntimeVersion) -> Snapshot:
    with selectors.DefaultSelector() as selector:
        exchange = _Exchange(child, deadline, selector, version)

        def verify_before(account):
            user = validate_user(account)
            binding.check_user(user)
            return user

        try:
            before, quota, last = identity_exchange(exchange, reader_home, verify_before)
            user = validate_user(last)
            if user != before:
                raise ReadError(Failure.BINDING_MISMATCH)
            binding.check_user(user)
            exchange.finish()
            snapshot = normalize_quota(quota, binding, sampled_at, user=user)
            exchange.reject_superseded(snapshot)
        except (ReadError, OSError) as error:
            failure = error.failure if isinstance(error, ReadError) else Failure.IO
            if failure in (Failure.IO, Failure.TIMEOUT) and (exchange.quota_received or exchange.rate_updates):
                # Do not fall back to older low usage if newer quota evidence
                # was received but could not be fully verified.
                raise ReadError(Failure.TIMEOUT_WITH_QUOTA if failure is Failure.TIMEOUT else Failure.IO_WITH_QUOTA) from None
            raise ReadError(failure) from None
        # A separate-meter notification can make a single-bucket poll
        # insufficient evidence for admitting a newly qualified model.
        extra_ids = {
            update[field] for update in exchange.rate_updates if update["limitId"] != "codex"
            for field in ("limitId", "limitName", "normalModelSlug") if valid_identifier(update.get(field))
        }
        if extra_ids:
            if len(set(snapshot.separate_ids) | extra_ids) > 96:
                raise ReadError(Failure.INVALID)
            snapshot = replace(snapshot, single_meter=False,
                               identified_meters=snapshot.identified_meters and extra_ids <= set(snapshot.separate_ids),
                               separate_ids=tuple(sorted(set(snapshot.separate_ids) | extra_ids)))
        return snapshot


def _cleanup(child: OwnedChild, budget: float) -> int | None:
    for stream in (child.stdin, child.stdout):
        try:
            stream.close()
        except OSError:
            pass
    deadline = time.monotonic() + budget
    for attempt in range(3):
        try:
            return child.wait(timeout=max(0.0, deadline - time.monotonic()) / (3 - attempt))
        except (OSError, subprocess.TimeoutExpired):
            if attempt < 2:
                try:
                    (child.terminate if attempt == 0 else child.kill)()
                except OSError:
                    pass
    return None


EXCHANGE_TIMEOUT = 8.0
CLEANUP_TIMEOUT = 1.0
PREPARATION_TIMEOUT = 4.0
READER_TIMEOUT = PREPARATION_TIMEOUT + EXCHANGE_TIMEOUT + CLEANUP_TIMEOUT
OPERATOR_PREPARATION_TIMEOUT = 12.0
OPERATOR_READER_TIMEOUT = OPERATOR_PREPARATION_TIMEOUT + EXCHANGE_TIMEOUT + CLEANUP_TIMEOUT


def read_quota(
    spawn: Callable[[], OwnedChild],
    binding: AccountBinding,
    *,
    model: str | None = None,
    reader_home: str,
    version: RuntimeVersion = RuntimeVersion.ALPHA_4_1,
    timeout: float = EXCHANGE_TIMEOUT,
    cleanup_timeout: float = CLEANUP_TIMEOUT,
    wall_clock: Callable[[], float] = time.time,
) -> Snapshot | Failure:
    """Perform one transaction after the factory's separately bounded preparation."""
    # The optional legacy argument has no bearing on the account RPC.
    if not isinstance(version, RuntimeVersion):
        return Failure.UNSUPPORTED
    if not isinstance(reader_home, str):
        raise ValueError("Require a normalized absolute reader path")
    path = PurePosixPath(reader_home)
    if not path.is_absolute() or path.root != "/" or len(path.parts) < 2 or ".." in path.parts or str(path) != reader_home:
        raise ValueError("Require a normalized absolute reader path")
    if (
        type(timeout) not in (int, float)
        or type(cleanup_timeout) not in (int, float)
        or not 0 < timeout <= EXCHANGE_TIMEOUT
        or not 0 < cleanup_timeout <= CLEANUP_TIMEOUT
    ):
        raise ValueError("Require positive timing budgets within the approved maximum")
    sampled_at = wall_clock()
    if not valid_time(sampled_at):
        return Failure.INVALID
    try:
        child = spawn()
    except BusyStore:
        return Failure.STORE_BUSY
    except UnsafeStore:
        return Failure.UNSAFE_STATE
    except TimeoutError:
        return Failure.TIMEOUT
    except OSError:
        return Failure.IO

    deadline = time.monotonic() + timeout
    try:
        try:
            result = _collect(child, deadline, binding, reader_home, sampled_at, version)
        except ReadError as error:
            result = error.failure
        except OSError:
            result = Failure.IO
        except ValueError:
            result = Failure.INVALID
    finally:
        exit_code = _cleanup(child, cleanup_timeout)

    if exit_code is None:
        return Failure.CLEANUP
    if isinstance(result, Snapshot) and exit_code != 0:
        return Failure.IO_WITH_QUOTA
    return result
