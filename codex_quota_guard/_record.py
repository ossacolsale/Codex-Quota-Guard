"""Types and wire schema for the single private state record."""

from dataclasses import dataclass
from enum import Enum
import re
import time

from ._files import UnsafeStore
from .decision import Observation, State
from .quota import Failure, SECURITY_FAILURES, TRANSIENT_FAILURES, Snapshot, Window, WindowReading, valid_identifier, valid_time


def _fields(value: object, names: str) -> dict:
    if type(value) is not dict or value.keys() != set(names.split()):
        raise UnsafeStore("Unexpected state fields")
    return value


@dataclass(frozen=True)
class Stamp:
    boot: str
    wall: float
    elapsed: float

    def __post_init__(self):
        if not valid_identifier(self.boot) or not valid_time(self.wall) or not valid_time(self.elapsed):
            raise ValueError("Invalid clock stamp")

    def follows(self, earlier: "Stamp") -> bool:
        wall_delta = self.wall - earlier.wall
        elapsed_delta = self.elapsed - earlier.elapsed
        return (
            self.boot == earlier.boot and wall_delta >= 0 and elapsed_delta >= 0
            and abs(wall_delta - elapsed_delta) <= 2
        )

    def encode(self) -> dict:
        return {"boot": self.boot, "wall": self.wall, "elapsed": self.elapsed}

    @classmethod
    def decode(cls, value: object) -> "Stamp":
        return cls(**_fields(value, "boot wall elapsed"))


def local_clock() -> Stamp:
    with open("/proc/sys/kernel/random/boot_id", encoding="ascii") as stream:
        boot = stream.read(80).strip()
    return Stamp(boot, time.time(), time.clock_gettime(time.CLOCK_BOOTTIME))


def _encode_window(reading: WindowReading) -> list:
    return [reading.window.value, reading.used_percent, reading.resets_at]


def _decode_window(value: object) -> WindowReading:
    if not isinstance(value, list) or len(value) != 3 or type(value[0]) is not int:
        raise UnsafeStore("Invalid window record")
    return WindowReading(Window(value[0]), value[1], value[2])


@dataclass(frozen=True)
class Cached:
    snapshot: Snapshot
    start: Stamp
    ttl: int

    def encode(self) -> dict:
        return {
            "sampled_at": self.snapshot.sampled_at,
            "allowed": self.snapshot.ordinary_usage_allowed,
            "windows": [_encode_window(item) for item in self.snapshot.windows],
            "start": self.start.encode(),
            "ttl": self.ttl,
            "single_meter": self.snapshot.single_meter,
            "separate_ids": list(self.snapshot.separate_ids),
            "identified_meters": self.snapshot.identified_meters,
        }

    @classmethod
    def decode(cls, value: object, binding: str) -> "Cached":
        fields = "sampled_at allowed windows start ttl"
        if isinstance(value, dict) and "single_meter" in value:
            fields += " single_meter separate_ids identified_meters"
        data = _fields(value, fields)
        windows = data["windows"]
        if not isinstance(windows, list) or len(windows) != 2 or type(data["ttl"]) is not int or data["ttl"] not in (8, 15, 30):
            raise UnsafeStore("Invalid cache record")
        start = Stamp.decode(data["start"])
        ids = data.get("separate_ids", [])
        if not isinstance(ids, list):
            raise UnsafeStore("Invalid cached meter identifiers")
        reading = Snapshot(binding, data["sampled_at"], data["allowed"], *map(_decode_window, windows),
                           data.get("single_meter", False), tuple(ids), data.get("identified_meters", False))
        if reading.sampled_at < start.wall or reading.sampled_at - start.wall > 5:
            raise UnsafeStore("Inconsistent sample time")
        return cls(reading, start, data["ttl"])


class CheckpointResponse(Enum):
    LOCAL_CHECK = "local_check"
    MANUAL_RECOVERY = "manual_recovery"
    ALLOW = "allow"
    WARNING_CONTEXT = "warning_context"
    STOP_CONTEXT = "stop_context"
    PROMPT_DENIAL = "prompt_denial"
    TOOL_DENIAL = "tool_denial"
    STOP_SUPPRESSION = "stop_suppression"
    OBSERVATION_ONLY = "observation_only"


@dataclass(frozen=True)
class Checkpoint:
    at: float
    state: State
    observation: Observation
    windows: tuple[WindowReading, ...]
    ordinary_usage_blocked: bool
    sampled_at: float | None = None
    guard_version: str | None = None
    response: CheckpointResponse | None = None

    @property
    def reason(self) -> str:
        if self.ordinary_usage_blocked:
            return "threshold_and_ordinary_usage" if self.windows else "ordinary_usage"
        return "threshold"

    def encode(self) -> dict:
        return {
            "at": self.at,
            "state": self.state.value,
            "observation": self.observation.value,
            "windows": [_encode_window(item) for item in self.windows],
            "ordinary_usage_blocked": self.ordinary_usage_blocked,
            "sampled_at": self.sampled_at,
            "guard_version": self.guard_version,
            "response": self.response.value if self.response else None,
            "reason": self.reason,
        }

    @classmethod
    def decode(cls, value: object, version: int) -> "Checkpoint":
        fields = "at state observation windows ordinary_usage_blocked"
        if version >= 2:
            fields += " sampled_at guard_version response reason"
        data = _fields(value, fields)
        windows = data["windows"]
        state = State(data["state"])
        if (
            not valid_time(data["at"]) or state not in (State.CHECKPOINT, State.SUSPENDED)
            or type(data["ordinary_usage_blocked"]) is not bool
        ):
            raise UnsafeStore("Invalid checkpoint")
        if not isinstance(windows, list) or len(windows) > 2:
            raise UnsafeStore("Invalid checkpoint window list")
        readings = tuple(map(_decode_window, windows))
        if len({item.window for item in readings}) != len(readings):
            raise UnsafeStore("Duplicate checkpoint window")
        observation = Observation(data["observation"])
        blocked = data["ordinary_usage_blocked"]
        if (
            observation not in (Observation.FRESH, Observation.RESET_DETECTED)
            or (not readings and not blocked)
            or (state is State.CHECKPOINT and blocked)
        ):
            raise UnsafeStore("Inconsistent checkpoint evidence")
        base = cls(data["at"], state, observation, readings, blocked)
        if version == 1:
            return base
        if data["reason"] != base.reason:
            raise UnsafeStore("Inconsistent checkpoint reason")
        sample, guard_version, response = data["sampled_at"], data["guard_version"], data["response"]
        # Older records do not establish this metadata.
        if sample is None and guard_version is None and response is None:
            return base
        if not valid_time(sample) or sample > base.at or not valid_identifier(guard_version):
            raise UnsafeStore("Incomplete checkpoint metadata")
        return cls(base.at, state, observation, readings, blocked, sample, guard_version, CheckpointResponse(response))


class Advisory(Enum):
    WARNING = "warning"
    STOP = "stop"


_MAX_TURNS = 64
_TURN_KEY = re.compile(r"[0-9a-f]{64}")
FALLBACK_TURN = "unknown"


@dataclass(frozen=True)
class Override:
    start: Stamp
    minutes: int

    def __post_init__(self):
        if type(self.minutes) is not int or not 1 <= self.minutes <= 60:
            raise ValueError("Override duration must be between 1 and 60 minutes")

    def expires(self, now: Stamp) -> float | None:
        if now.follows(self.start) and max(now.wall - self.start.wall,
                                          now.elapsed - self.start.elapsed) < 60 * self.minutes:
            return self.start.wall + 60 * self.minutes
        return None

    @classmethod
    def decode(cls, value):
        raw = _fields(value, "start minutes")
        return cls(Stamp.decode(raw["start"]), raw["minutes"])


@dataclass(frozen=True)
class Record:
    state: State = State.READY
    cached: Cached | None = None
    pending: bool = False
    warned: bool = False
    checkpointed: bool = False
    stop_turns: tuple[str, ...] = ()
    checkpoint: Checkpoint | None = None
    override: Override | None = None
    failure: Failure | None = None
    security_failure: Failure | None = None
    failed_at: Stamp | None = None

    def encode(self, generation: str, lock_id: tuple[int, int]) -> dict:
        return {
            "version": 5,
            "override": ({"start": self.override.start.encode(), "minutes": self.override.minutes}
                         if self.override else None),
            "failure": self.failure.value if self.failure else None,
            "security_failure": self.security_failure.value if self.security_failure else None,
            "failed_at": self.failed_at.encode() if self.failed_at else None,
            "generation": generation,
            "lock": list(lock_id),
            "state": self.state.value,
            "cached": self.cached.encode() if self.cached else None,
            "pending": self.pending,
            "warned": self.warned,
            "checkpointed": self.checkpointed,
            "stop_turns": list(self.stop_turns),
            "checkpoint": self.checkpoint.encode() if self.checkpoint else None,
        }

    @classmethod
    def decode(cls, value: object, generation: str, lock_id: tuple[int, int], binding: str) -> "Record":
        version = value.get("version") if isinstance(value, dict) else None
        extra = " override failure" if version in (3, 4, 5) else ""
        if version in (4, 5):
            extra += " security_failure"
        if version == 5:
            extra += " failed_at"
        data = _fields(value, "version generation lock state cached pending warned checkpointed stop_turns checkpoint" + extra)
        version = data["version"]
        if type(version) is not int or version not in (1, 2, 3, 4, 5) or data["generation"] != generation:
            raise UnsafeStore("Unapproved state generation")
        lock = data["lock"]
        if not isinstance(lock, list) or any(type(item) is not int for item in lock) or tuple(lock) != lock_id:
            raise UnsafeStore("Replaced profile lock")
        if any(type(data[field]) is not bool for field in ("pending", "warned", "checkpointed")):
            raise UnsafeStore("Invalid state flags")
        turns = data["stop_turns"]
        max_markers = _MAX_TURNS + 1 if version >= 2 else _MAX_TURNS
        if (
            not isinstance(turns, list) or len(turns) > max_markers
            or any(not isinstance(key, str) or (key != FALLBACK_TURN and not _TURN_KEY.fullmatch(key)) for key in turns)
            or len(set(turns)) != len(turns)
            or len(turns) - (FALLBACK_TURN in turns) > _MAX_TURNS
        ):
            raise UnsafeStore("Invalid advisory markers")
        failure = Failure(data["failure"]) if data.get("failure") is not None else None
        security = Failure(data["security_failure"]) if data.get("security_failure") is not None else None
        if version < 4 and failure in SECURITY_FAILURES:
            security = failure
        if security is not None and (security not in SECURITY_FAILURES
                                     or State(data["state"]) not in (State.HELD, State.SUSPENDED, State.MAINTENANCE)):
            raise UnsafeStore("Invalid security hold")
        if failure in SECURITY_FAILURES and security is None:
            raise UnsafeStore("Missing security hold")
        cached = Cached.decode(data["cached"], binding) if data["cached"] is not None else None
        failed_at = Stamp.decode(data["failed_at"]) if data.get("failed_at") is not None else None
        if failed_at is not None and (failure not in TRANSIENT_FAILURES or cached is None
                                      or not failed_at.follows(cached.start) or State(data["state"]) is not State.READY):
            raise UnsafeStore("Invalid transient failure record")
        return cls(
            State(data["state"]),
            cached,
            data["pending"], data["warned"], data["checkpointed"], tuple(turns),
            Checkpoint.decode(data["checkpoint"], version) if data["checkpoint"] is not None else None,
            Override.decode(data["override"]) if data.get("override") is not None else None,
            failure, security, failed_at,
        )

    def with_stop(self, key: str) -> tuple[str, ...]:
        if key in self.stop_turns:
            return self.stop_turns
        if key != FALLBACK_TURN and not _TURN_KEY.fullmatch(key):
            raise ValueError("Invalid advisory key")
        known_turns = len(self.stop_turns) - (FALLBACK_TURN in self.stop_turns)
        if known_turns >= _MAX_TURNS:
            key = FALLBACK_TURN
        if key in self.stop_turns:
            return self.stop_turns
        return (*self.stop_turns, key)
