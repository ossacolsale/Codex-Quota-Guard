"""Pure quota decisions and recovery of guarded admission."""

from dataclasses import dataclass
from enum import Enum

from .quota import Failure, Snapshot, Window, valid_identifier, valid_time


class State(Enum):
    READY = "ready"
    WARNING = "warning"
    CHECKPOINT = "checkpoint"
    HELD = "held"
    SUSPENDED = "suspended"
    MAINTENANCE = "maintenance"


class Observation(Enum):
    FRESH = "fresh"
    RESET_DETECTED = "reset_detected"
    STALE = "stale"
    MISSING = "missing"
    INVALID = "invalid"
    UNSUPPORTED = "unsupported"
    AUTH_UNAVAILABLE = "auth_unavailable"
    BINDING_MISMATCH = "binding_mismatch"
    UNAVAILABLE = "unavailable"
    GRACE = "grace"


@dataclass(frozen=True)
class Thresholds:
    warning: int = 80
    checkpoint: int = 85
    suspension: int = 90

    def __post_init__(self):
        values = (self.warning, self.checkpoint, self.suspension)
        if (
            any(type(value) is not int for value in values)
            or not 0 <= self.warning < self.checkpoint < self.suspension <= 100
        ):
            raise ValueError("Require ordered integer thresholds from 0 to 100")


@dataclass(frozen=True)
class WindowThresholds:
    five_hour: Thresholds = Thresholds()
    weekly: Thresholds = Thresholds()

    def __post_init__(self):
        if not isinstance(self.five_hour, Thresholds) or not isinstance(self.weekly, Thresholds):
            raise ValueError("Require thresholds for both quota windows")

    def for_window(self, window: Window) -> Thresholds:
        return {Window.FIVE_HOUR: self.five_hour, Window.WEEKLY: self.weekly}[window]


@dataclass(frozen=True)
class Decision:
    state: State
    observation: Observation
    triggering_windows: tuple[Window, ...] = ()
    checkpoint: bool = False
    failure: Failure | None = None

    @property
    def allows_operation(self) -> bool:
        return self.state in (State.READY, State.WARNING, State.CHECKPOINT)

    @property
    def stop_requested(self) -> bool:
        return not self.allows_operation


_FAILURE_OBSERVATIONS = {
    Failure.MISSING: Observation.MISSING,
    Failure.INVALID: Observation.INVALID,
    Failure.UNSUPPORTED: Observation.UNSUPPORTED,
    Failure.MODEL_INCOMPATIBLE: Observation.UNSUPPORTED,
    Failure.AUTH_UNAVAILABLE: Observation.AUTH_UNAVAILABLE,
    Failure.BINDING_MISMATCH: Observation.BINDING_MISMATCH,
    Failure.OVERSIZED: Observation.INVALID,
    Failure.UNEXPECTED_MESSAGE: Observation.INVALID,
    Failure.SUPERSEDED: Observation.INVALID,
    Failure.STALE: Observation.STALE,
    Failure.UNSAFE_STATE: Observation.INVALID,
}


def failure_observation(failure: Failure) -> Observation:
    return _FAILURE_OBSERVATIONS.get(failure, Observation.UNAVAILABLE)


def _classify(
    reading: Snapshot | Failure,
    binding_id: str,
    now: float,
    max_age: float,
    previous: Snapshot | None,
) -> Observation:
    if isinstance(reading, Failure):
        return failure_observation(reading)
    if not isinstance(reading, Snapshot):
        return Observation.INVALID
    if reading.binding_id != binding_id:
        return Observation.BINDING_MISMATCH
    if not 0 <= now - reading.sampled_at < max_age or any(
        item.resets_at <= now for item in reading.windows
    ):
        return Observation.STALE
    if (
        previous is not None
        and previous.binding_id == reading.binding_id
        and previous.sampled_at < reading.sampled_at
        and any(
            old.resets_at <= reading.sampled_at < new.resets_at and new.used_percent < old.used_percent
            for old, new in zip(previous.windows, reading.windows, strict=True)
        )
    ):
        return Observation.RESET_DETECTED
    return Observation.FRESH


def evaluate(
    reading: Snapshot | Failure,
    thresholds: Thresholds | WindowThresholds,
    *,
    binding_id: str,
    now: float,
    max_age: float,
    state: State = State.READY,
    previous: Snapshot | None = None,
    security_hold: bool = False,
) -> Decision:
    """Reauthorize on fresh quota evidence unless manual review is required."""
    if not isinstance(state, State) or not isinstance(thresholds, (Thresholds, WindowThresholds)):
        raise ValueError("Invalid decision state or thresholds")
    if isinstance(thresholds, Thresholds):
        thresholds = WindowThresholds(thresholds, thresholds)
    if not valid_identifier(binding_id) or not valid_time(now) or not valid_time(max_age) or max_age == 0:
        raise ValueError("Invalid freshness or binding parameters")

    observation = _classify(reading, binding_id, now, max_age, previous)
    failure = reading if isinstance(reading, Failure) else None
    if observation not in (Observation.FRESH, Observation.RESET_DETECTED):
        latched = state if state in (State.SUSPENDED, State.MAINTENANCE) else State.HELD
        return Decision(latched, observation, failure=failure)

    assert isinstance(reading, Snapshot)
    suspension = tuple(
        item.window for item in reading.windows
        if item.used_percent >= thresholds.for_window(item.window).suspension
    )
    if state is State.MAINTENANCE:
        return Decision(state, observation)
    if suspension or not reading.ordinary_usage_allowed:
        return Decision(State.SUSPENDED, observation, suspension, checkpoint=state is not State.SUSPENDED)
    if security_hold and state in (State.HELD, State.SUSPENDED):
        return Decision(state, observation)

    for level in (State.CHECKPOINT, State.WARNING):
        triggering = tuple(
            item.window for item in reading.windows
            if item.used_percent >= getattr(thresholds.for_window(item.window), level.value)
        )
        if triggering:
            return Decision(level, observation, triggering, checkpoint=level is State.CHECKPOINT and state is not level)
    return Decision(State.READY, observation)


def resume(
    state: State,
    reading: Snapshot | Failure,
    thresholds: Thresholds | WindowThresholds,
    *,
    binding_id: str,
    requested_at: float,
    now: float,
    max_age: float,
) -> Decision:
    """Handle a caller-authorized local resume. This function never dispatches work."""
    if not valid_time(requested_at) or not valid_time(now) or requested_at > now:
        raise ValueError("Invalid manual resume timestamp")
    decision = evaluate(reading, thresholds, binding_id=binding_id, now=now, max_age=max_age)
    if decision.allows_operation:
        assert isinstance(reading, Snapshot)
        if reading.sampled_at < requested_at:
            return Decision(state if state in (State.HELD, State.SUSPENDED, State.MAINTENANCE) else State.HELD,
                            Observation.STALE, failure=Failure.STALE)
        return decision
    return evaluate(reading, thresholds, binding_id=binding_id, now=now, max_age=max_age, state=state,
                    security_hold=True)
