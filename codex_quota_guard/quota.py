"""Typed quota readings and strict validation of the pinned account RPC contract."""

from dataclasses import dataclass, field
from enum import Enum
import hashlib
import hmac
import math
import re
import secrets
from typing import Protocol


class Window(Enum):
    FIVE_HOUR = 300
    WEEKLY = 10_080


class Failure(Enum):
    STALE = "stale"
    MISSING = "missing"
    INVALID = "invalid"
    UNSUPPORTED = "unsupported"
    MODEL_INCOMPATIBLE = "model_incompatible"
    AUTH_UNAVAILABLE = "auth_unavailable"
    BINDING_MISMATCH = "binding_mismatch"
    TIMEOUT = "timeout"
    TIMEOUT_WITH_QUOTA = "timeout_with_quota_evidence"
    OVERSIZED = "oversized"
    UNEXPECTED_MESSAGE = "unexpected_message"
    RPC_ERROR = "rpc_error"
    IO = "io_error"
    IO_WITH_QUOTA = "io_error_with_quota_evidence"
    CLEANUP = "cleanup_error"
    SUPERSEDED = "superseded_observation"
    STORE_BUSY = "store_busy"
    UNSAFE_STATE = "unsafe_state"
    ORPHANED_REFRESH = "orphaned_refresh"


# A later successful bound observation is sufficient for ordinary read failures.
# Security failures require explicit recovery, except a monitor-reconciled orphan
# with independently verified cleanup and a new valid bound observation.
SECURITY_FAILURES = frozenset({
    Failure.BINDING_MISMATCH, Failure.UNSAFE_STATE, Failure.CLEANUP, Failure.ORPHANED_REFRESH,
})

# Only failures that establish no new contradictory evidence may use a
# previously validated observation. Generic RPC errors can also mean denial.
TRANSIENT_FAILURES = frozenset({Failure.TIMEOUT, Failure.IO, Failure.STORE_BUSY})


class ReadError(Exception):
    """Abort one read without propagating peer-provided text."""

    def __init__(self, failure: Failure):
        super().__init__(failure.value)
        self.failure = failure


def valid_identifier(value: object) -> bool:
    return (
        isinstance(value, str)
        and 0 < len(value) <= 256
        and value.isascii()
        and value.isprintable()
        and not any(char.isspace() for char in value)
    )


def valid_time(value: object) -> bool:
    return type(value) in (int, float) and 0 <= value <= 253_402_300_799 and math.isfinite(value)


@dataclass(frozen=True)
class Binding:
    """An in-memory binding for synthetic tests. Enrollment is outside Phase 3."""

    local_id: str
    user_id: str = field(repr=False)
    account_id: str = field(repr=False)
    models: frozenset[str]

    def __post_init__(self):
        if not all(valid_identifier(value) for value in (self.local_id, self.user_id, self.account_id)):
            raise ValueError("Invalid binding identifier")
        if type(self.models) is not frozenset or not self.models or not all(map(valid_identifier, self.models)):
            raise ValueError("Require a nonempty set of qualified model slugs")

    def check_user(self, user: str) -> None:
        if self.user_id != user:
            raise ReadError(Failure.BINDING_MISMATCH)

    def check_account(self, user: str | None, account: object) -> None:
        if self.account_id != account:
            raise ReadError(Failure.BINDING_MISMATCH)


def _identity_digest(salt: bytes, user: str, account: str) -> bytes:
    parts = (user.encode("ascii"), account.encode("ascii"))
    return hashlib.sha256(b"cqg-account-binding-v1\0" + salt + b"".join(
        len(part).to_bytes(2, "big") + part for part in parts
    )).digest()


@dataclass(frozen=True)
class PairedBinding:
    """Salted pairing format. Real-data enrollment remains subject to deployment approval."""

    local_id: str
    models: frozenset[str]
    salt: bytes = field(repr=False)
    digest: bytes = field(repr=False)

    def __post_init__(self):
        if not valid_identifier(self.local_id):
            raise ValueError("Invalid local binding identifier")
        if type(self.models) is not frozenset or not self.models or not all(map(valid_identifier, self.models)):
            raise ValueError("Require a nonempty set of qualified model slugs")
        if any(type(part) is not bytes or len(part) != 32 for part in (self.salt, self.digest)):
            raise ValueError("Invalid version 1 pairing")

    @classmethod
    def pair(cls, authorized: Binding) -> "PairedBinding":
        salt = secrets.token_bytes(32)
        return cls(authorized.local_id, authorized.models, salt,
                   _identity_digest(salt, authorized.user_id, authorized.account_id))

    def record(self) -> dict:
        return {"version": 1, "salt": self.salt.hex(), "digest": self.digest.hex()}

    @classmethod
    def from_record(cls, local_id: str, models: frozenset[str], data: object) -> "PairedBinding":
        if (not isinstance(data, dict) or set(data) != {"version", "salt", "digest"}
                or type(data["version"]) is not int or data["version"] != 1
                or any(not isinstance(data[key], str) or not re.fullmatch(r"[a-f0-9]{64}", data[key])
                       for key in ("salt", "digest"))):
            raise ValueError("Invalid pairing record")
        return cls(local_id, models, bytes.fromhex(data["salt"]), bytes.fromhex(data["digest"]))

    def check_user(self, user: str) -> None:
        # The exchange validates both reads; only their tuple with accountId is persisted.
        if not valid_identifier(user):
            raise ReadError(Failure.BINDING_MISMATCH)

    def check_account(self, user: str | None, account: object) -> None:
        if not valid_identifier(user) or not valid_identifier(account) or not hmac.compare_digest(
            self.digest, _identity_digest(self.salt, user, account)
        ):
            raise ReadError(Failure.BINDING_MISMATCH)


class AccountBinding(Protocol):
    @property
    def local_id(self) -> str: ...

    @property
    def models(self) -> frozenset[str]: ...

    def check_user(self, user: str) -> None: ...
    def check_account(self, user: str | None, account: object) -> None: ...


@dataclass(frozen=True)
class WindowReading:
    window: Window
    used_percent: int
    resets_at: int

    def __post_init__(self):
        if not isinstance(self.window, Window):
            raise ValueError("Unknown quota window")
        if type(self.used_percent) is not int or not 0 <= self.used_percent <= 100:
            raise ValueError("Invalid percentage consumed")
        if type(self.resets_at) is not int or not 0 < self.resets_at <= 253_402_300_799:
            raise ValueError("Invalid reset timestamp")


@dataclass(frozen=True)
class Snapshot:
    binding_id: str
    sampled_at: float
    ordinary_usage_allowed: bool
    five_hour: WindowReading
    weekly: WindowReading
    single_meter: bool = False
    separate_ids: tuple[str, ...] = ()
    identified_meters: bool = False

    def __post_init__(self):
        if not valid_identifier(self.binding_id) or not valid_time(self.sampled_at):
            raise ValueError("Invalid snapshot metadata")
        if type(self.ordinary_usage_allowed) is not bool:
            raise ValueError("Ordinary usage must be a boolean")
        if (type(self.single_meter) is not bool or type(self.identified_meters) is not bool
                or type(self.separate_ids) is not tuple
                or len(self.separate_ids) > 96 or not all(map(valid_identifier, self.separate_ids))
                or (self.single_meter and self.separate_ids)
                or (self.identified_meters and not (self.single_meter or self.separate_ids))):
            raise ValueError("Invalid meter metadata")
        if (
            not isinstance(self.five_hour, WindowReading)
            or not isinstance(self.weekly, WindowReading)
            or self.five_hour.window is not Window.FIVE_HOUR
            or self.weekly.window is not Window.WEEKLY
        ):
            raise ValueError("Both independent quota windows are required")
        for reading in self.windows:
            if reading.resets_at > self.sampled_at + reading.window.value * 60 + 60:
                raise ValueError("Reset timestamp exceeds its window bound")

    @property
    def windows(self) -> tuple[WindowReading, WindowReading]:
        return self.five_hour, self.weekly


def validate_user(result: dict, binding: Binding | None = None) -> str:
    if not isinstance(result, dict):
        raise ReadError(Failure.INVALID)
    account = result.get("account")
    if account is None:
        raise ReadError(Failure.AUTH_UNAVAILABLE)
    if not isinstance(account, dict):
        raise ReadError(Failure.INVALID)
    if account.get("type") != "chatgpt":
        raise ReadError(Failure.UNSUPPORTED)
    if type(result.get("requiresOpenaiAuth")) is not bool:
        raise ReadError(Failure.INVALID)
    if not result["requiresOpenaiAuth"]:
        raise ReadError(Failure.UNSUPPORTED)
    user = result.get("userId")
    if not valid_identifier(user):
        raise ReadError(Failure.BINDING_MISMATCH)
    if binding is not None:
        binding.check_user(user)
    return user


def normalize_quota(result: dict, binding: AccountBinding, sampled_at: float, *, user: str | None = None) -> Snapshot:
    if not isinstance(result, dict):
        raise ReadError(Failure.INVALID)
    if not valid_identifier(result.get("accountId")):
        raise ReadError(Failure.BINDING_MISMATCH)
    binding.check_account(user, result["accountId"])
    usage_allowed = result.get("ordinaryUsageAllowed")
    if type(usage_allowed) is not bool:
        raise ReadError(Failure.BINDING_MISMATCH)

    single_meter = False
    separate_ids = set()
    identified_meters = False
    if "rateLimitsByLimitId" in result:
        buckets = result["rateLimitsByLimitId"]
        if not isinstance(buckets, dict):
            raise ReadError(Failure.INVALID)
        if buckets and "codex" not in buckets:
            raise ReadError(Failure.UNSUPPORTED)
        bucket = buckets.get("codex")
        if len(buckets) > 32:
            raise ReadError(Failure.INVALID)
        single_meter = set(buckets) == {"codex"}
        identified_meters = bool(buckets)
        for key, other in buckets.items():
            if key == "codex":
                continue
            if not valid_identifier(key) or not isinstance(other, dict) or other.get("limitId") != key:
                raise ReadError(Failure.INVALID)
            separate_ids.add(key)
            # The normal slug describes a quota alias; the pair is useful
            # only to exclude a named separate meter, never to prove sharing.
            if not (valid_identifier(other.get("limitName")) and valid_identifier(other.get("normalModelSlug"))):
                identified_meters = False
            for field in ("limitName", "normalModelSlug"):
                if valid_identifier(other.get(field)):
                    separate_ids.add(other[field])
    else:
        bucket = result.get("rateLimits")

    if bucket is None:
        raise ReadError(Failure.MISSING)
    if not isinstance(bucket, dict):
        raise ReadError(Failure.INVALID)
    if bucket.get("limitId") != "codex":
        raise ReadError(Failure.BINDING_MISMATCH)

    windows = _quota_windows(bucket)
    if "rateLimitsByLimitId" in result and isinstance(result.get("rateLimits"), dict):
        legacy = result["rateLimits"]
        if legacy.get("limitId") == "codex" and (
            _quota_windows(legacy) != windows
            or legacy.get("rateLimitReachedType") != bucket.get("rateLimitReachedType")
        ):
            raise ReadError(Failure.SUPERSEDED)
        if legacy.get("limitId") != "codex":
            # The compatibility view has exposed another or unidentified meter.
            single_meter = identified_meters = False
            for field in ("limitId", "limitName", "normalModelSlug"):
                if valid_identifier(legacy.get(field)):
                    separate_ids.add(legacy[field])
    if usage_allowed and bucket.get("rateLimitReachedType") is not None:
        raise ReadError(Failure.SUPERSEDED)
    try:
        return Snapshot(
            binding.local_id, sampled_at, usage_allowed, windows[Window.FIVE_HOUR], windows[Window.WEEKLY],
            single_meter, tuple(sorted(separate_ids)), identified_meters,
        )
    except ValueError:
        raise ReadError(Failure.INVALID) from None


def _quota_windows(bucket: dict) -> dict[Window, WindowReading]:
    windows = {}
    for slot in ("primary", "secondary"):
        reading = bucket.get(slot)
        if reading is None:
            continue
        if not isinstance(reading, dict):
            raise ReadError(Failure.INVALID)

        duration = reading.get("windowDurationMins")
        percent = reading.get("usedPercent")
        reset = reading.get("resetsAt")
        if duration is None or percent is None or reset is None:
            raise ReadError(Failure.MISSING)
        if type(duration) is not int or duration <= 0:
            raise ReadError(Failure.INVALID)
        try:
            window = Window(duration)
        except ValueError:
            raise ReadError(Failure.UNSUPPORTED) from None
        if window in windows:
            raise ReadError(Failure.INVALID)
        try:
            windows[window] = WindowReading(window, percent, reset)
        except ValueError:
            raise ReadError(Failure.INVALID) from None

    if len(windows) != len(Window):
        raise ReadError(Failure.MISSING)
    return windows
