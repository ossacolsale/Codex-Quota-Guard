"""Per-profile coordination, persistent latches and local recovery for synthetic readers."""

from dataclasses import dataclass, replace
import hashlib
import json
from pathlib import Path
import time
from typing import Callable

from . import __version__
from ._deployment_files import read_private, write_private
from ._files import BusyStore, LockedFiles, UnsafeStore, locked
from ._json import strict_loads
from ._record import Advisory, Cached, Checkpoint, CheckpointResponse, Override, Record, Stamp, local_clock
from .app_server import EXCHANGE_TIMEOUT, OPERATOR_READER_TIMEOUT
from .decision import Decision, Observation, State, WindowThresholds, evaluate, failure_observation, resume
from .quota import Failure, SECURITY_FAILURES, TRANSIENT_FAILURES, Snapshot, valid_identifier


_LATCHED = (State.HELD, State.SUSPENDED, State.MAINTENANCE)
_ASTRA = "gpt-6.3-astra"
_MAX_GRACE = 120
_RETRY_SECONDS = 5
_MAX_LOCK_WAIT_BEFORE_READ = 9


@dataclass(frozen=True)
class Admission:
    grace_seconds: int = 0
    confirmed_models: tuple[str, ...] = ()

    def __post_init__(self):
        if (type(self.grace_seconds) is not int or not 0 <= self.grace_seconds <= _MAX_GRACE
                or type(self.confirmed_models) is not tuple or len(self.confirmed_models) > 32
                or not all(map(valid_identifier, self.confirmed_models))
                or len(set(self.confirmed_models)) != len(self.confirmed_models)):
            raise ValueError("Invalid admission policy")


@dataclass(frozen=True)
class Profile:
    binding_id: str
    binding_generation: str
    provenance_generation: str
    models: frozenset[str]
    thresholds: WindowThresholds = WindowThresholds()

    def __post_init__(self):
        if not all(map(valid_identifier, (self.binding_id, self.binding_generation, self.provenance_generation))):
            raise ValueError("Invalid local profile generation")
        if type(self.models) is not frozenset or not self.models or not all(map(valid_identifier, self.models)):
            raise ValueError("Invalid qualified models")
        if not isinstance(self.thresholds, WindowThresholds):
            raise ValueError("Invalid profile thresholds")

    @property
    def generation(self) -> str:
        value = [
            self.binding_id, self.binding_generation, self.provenance_generation, sorted(self.models),
            [vars(self.thresholds.five_hour), vars(self.thresholds.weekly)],
        ]
        return hashlib.sha256(json.dumps(value, sort_keys=True).encode()).hexdigest()


@dataclass(frozen=True)
class Outcome:
    decision: Decision
    advisory: Advisory | None = None
    overridden: bool = False


def _denied(failure: Failure, state: State = State.HELD) -> Outcome:
    return Outcome(Decision(state if state in _LATCHED else State.HELD, failure_observation(failure), failure=failure))


def _cache_ttl(reading: Snapshot, thresholds: WindowThresholds, now: float) -> int:
    if any(item.resets_at - now <= 60 or
           item.used_percent >= thresholds.for_window(item.window).checkpoint for item in reading.windows):
        return 8
    if any(item.used_percent >= thresholds.for_window(item.window).warning - 5 for item in reading.windows):
        return 15
    return 30


class StateStore:
    """A trusted caller supplies the authorized private directory and synthetic reader.

    The reader owns its deadline and child cleanup. A cleanup failure or an exception
    leaves a durable in-progress marker; only verified reconciliation can recover it.
    """

    def __init__(
        self,
        directory: Path,
        profile: Profile,
        reader: Callable[[str | None], Snapshot | Failure],
        *,
        clock: Callable[[], Stamp] = local_clock,
        lock_timeout: float = 1.0,
        read_timeout: float = EXCHANGE_TIMEOUT,
    ):
        if type(lock_timeout) not in (int, float) or not 0 <= lock_timeout <= 14:
            raise ValueError("Invalid profile-lock budget")
        if type(read_timeout) not in (int, float) or not 0 < read_timeout <= OPERATOR_READER_TIMEOUT:
            raise ValueError("Invalid reader budget")
        self.directory = Path(directory)
        self.profile = profile
        self.reader = reader
        self.clock = clock
        self.lock_timeout = lock_timeout
        self.read_timeout = read_timeout

    def initialize(self) -> None:
        """Initialize a fresh private directory. Hook evaluation never creates state."""
        with locked(self.directory, self.lock_timeout, create=True) as files:
            self._publish(files, Record())

    def _publish(self, files: LockedFiles, record: Record) -> None:
        files.publish(record.encode(self.profile.generation, files.lock_id))

    def _current(self, files: LockedFiles) -> Record:
        return Record.decode(files.read(), self.profile.generation, files.lock_id, self.profile.binding_id)

    def _admission(self, files):
        original = read_private(files.directory, "admission.json")
        if original.content is None:
            return original, Admission()
        data = strict_loads(original.content)
        if (not isinstance(data, dict) or set(data) != {"binding", "grace_seconds", "confirmed_models"}
                or data["binding"] != self.profile.binding_generation
                or not isinstance(data["confirmed_models"], list)):
            raise UnsafeStore("Invalid admission policy binding")
        return original, Admission(data["grace_seconds"], tuple(data["confirmed_models"]))

    def configure_admission(self, *, grace_seconds=None, confirm_model=None, revoke_model=None):
        """Local operator action. A new model requires independently confirmed scope."""
        with locked(self.directory, self.lock_timeout) as files:
            record = self._current(files)
            original, policy = self._admission(files)
            if grace_seconds is not None:
                policy = replace(policy, grace_seconds=grace_seconds)
            if revoke_model is not None:
                if not valid_identifier(revoke_model):
                    raise ValueError("Invalid model identifier")
                policy = replace(policy, confirmed_models=tuple(model for model in policy.confirmed_models
                                                                 if model != revoke_model))
            if confirm_model is not None:
                if (not valid_identifier(confirm_model) or record.pending or record.security_failure
                        or record.failure or self._fresh_ttl(record.cached, self.clock()) is None
                        or not record.cached.snapshot.single_meter):
                    raise UnsafeStore("Require a fresh verified single codex meter before model qualification")
                policy = replace(policy, confirmed_models=tuple(sorted(set(policy.confirmed_models) | {confirm_model})))
            payload = {"binding": self.profile.binding_generation, "grace_seconds": policy.grace_seconds,
                       "confirmed_models": list(policy.confirmed_models)}
            write_private(files.directory, "admission.json", original, json.dumps(payload).encode(),
                          files.verify_state)
            return {"grace_seconds": policy.grace_seconds, "confirmed_models": list(policy.confirmed_models)}

    def _model_candidate(self, model, policy):
        return model in self.profile.models or model == _ASTRA or model in policy.confirmed_models

    def _model_compatible(self, model, cached):
        if cached is None:
            return False
        sample = cached.snapshot
        if model in sample.separate_ids:
            return False
        # Astra 6.3 is documented as part of the ordinary Codex allowance.
        # Its eligibility still requires the live meter inventory to be
        # unambiguous. Operator-qualified future models require a single meter.
        return (model in self.profile.models or sample.single_meter
                or (model == _ASTRA and sample.identified_meters))

    def _grace(self, record, now, policy):
        cached = record.cached
        if (record.pending or record.security_failure or record.state is not State.READY
                or record.override is not None or cached is None
                or not cached.snapshot.ordinary_usage_allowed or not now.follows(cached.start)):
            return False
        if not cached.snapshot.sampled_at <= now.wall < min(item.resets_at for item in cached.snapshot.windows):
            return False
        ttl = min(cached.ttl, _cache_ttl(cached.snapshot, self.profile.thresholds, now.wall))
        if max(now.elapsed - cached.start.elapsed, now.wall - cached.start.wall) >= ttl + policy.grace_seconds:
            return False
        return all(item.used_percent <= min(self.profile.thresholds.for_window(item.window).warning - 10,
                                           self.profile.thresholds.for_window(item.window).suspension - 20)
                   for item in cached.snapshot.windows)

    def _grace_active(self, record, now, policy):
        return (record.failed_at is not None and now.follows(record.failed_at)
                and record.failure in TRANSIENT_FAILURES and self._grace(record, now, policy))

    def _grace_decision(self, failure):
        return Decision(State.READY, Observation.GRACE, failure=failure)

    def _fresh_ttl(self, cached: Cached | None, now: Stamp) -> int | None:
        if cached is None or not now.follows(cached.start):
            return None
        ttl = min(cached.ttl, _cache_ttl(cached.snapshot, self.profile.thresholds, now.wall))
        if max(now.elapsed - cached.start.elapsed, now.wall - cached.start.wall) >= ttl:
            return None
        if not cached.snapshot.sampled_at <= now.wall < min(item.resets_at for item in cached.snapshot.windows):
            return None
        return ttl

    def _evaluate(self, reading: Snapshot | Failure, record: Record, now: Stamp, ttl: int, previous=None) -> Decision:
        decision = evaluate(
            reading, self.profile.thresholds, binding_id=self.profile.binding_id, now=now.wall,
            max_age=ttl, state=record.state, previous=previous, security_hold=record.security_failure is not None,
        )
        if record.security_failure and not decision.failure:
            return replace(decision, failure=record.security_failure)
        return decision

    def poll_delay(self):
        """Schedule earlier near thresholds and resets, slow down while suspended."""
        with locked(self.directory, self.lock_timeout) as files:
            record = self._current(files)
            now = self.clock()
            ttl = self._fresh_ttl(record.cached, now)
            if not ttl or record.pending:
                return None
            reset = min(item.resets_at for item in record.cached.snapshot.windows)
            grant = record.override and record.override.expires(now)
            if record.state is State.SUSPENDED and not grant:
                delay = 60
            else:
                try:
                    _, events = self._responses(files)
                    stamps = (Stamp.decode(info["at"]) for info in events.values())
                    recent = any(now.follows(at) and now.elapsed - at.elapsed < 120 for at in stamps)
                except (UnsafeStore, ValueError, OSError, RecursionError):
                    recent = True
                delays = {30: 22, 15: 9, 8: 4} if recent or grant else {30: 120, 15: 60, 8: 30}
                delay = delays[ttl]
            return max(2, min(delay, reset - now.wall + 1))

    def _responses(self, files):
        from .hooks import HookEvent
        original = read_private(files.directory, "responses.json")
        if original.content is None:
            return original, {}
        data = strict_loads(original.content)
        if not isinstance(data, dict) or set(data) != {"generation", "events"} or not isinstance(data["events"], dict):
            raise UnsafeStore("Malformed local response record")
        for name, response in data["events"].items():
            HookEvent(name)
            if (not isinstance(response, dict) or set(response) not in ({"at", "action"}, {"at", "action", "failure"})
                    or response["action"] not in ("deny", "neutral", "advisory")):
                raise UnsafeStore("Invalid hook response")
            Stamp.decode(response["at"])
            if response.get("failure") is not None:
                Failure(response["failure"])
        return original, data["events"] if data["generation"] == self.profile.generation else {}

    def record_response(self, name, action, *, failure: Failure | None = None):
        """One local response per event after stdout. Never infer native delivery."""
        with locked(self.directory, 0) as files:
            self._current(files)
            original, events = self._responses(files)
            events[name] = {"at": self.clock().encode(), "action": action}
            if failure is not None:
                events[name]["failure"] = failure.value
            payload = json.dumps({"generation": self.profile.generation, "events": events}).encode()
            write_private(files.directory, "responses.json", original, payload, files.verify_state)

    def set_override(self, minutes: int | None) -> float | None:
        """Only the operator can grant a lease. Never change the durable suspension."""
        with locked(self.directory, self.lock_timeout) as files:
            record = self._current(files)
            now = self.clock()
            grant = None
            if minutes is not None:
                if (record.pending or record.state is not State.SUSPENDED or record.failure is not None
                        or record.security_failure is not None
                        or self._fresh_ttl(record.cached, now) is None):
                    raise UnsafeStore("Override disponibile solo con sospensione e quote verificate")
                grant = Override(now, minutes)
            self._publish(files, replace(record, override=grant, stop_turns=() if grant else record.stop_turns))
            return grant.expires(now) if grant else None

    def status(self, *, shadow: bool = False) -> dict:
        """Read local state without refreshing, claiming an advisory, or changing the latch."""
        with locked(self.directory, self.lock_timeout) as files:
            record = self._current(files)
            now = self.clock()
            _, policy = self._admission(files)
            grace = self._grace_active(record, now, policy)
            ttl = None if record.pending else self._fresh_ttl(record.cached, now)
            sample = record.cached.snapshot if record.cached else None
            windows = {
                item.window.name.lower(): {"used_percent": item.used_percent, "resets_at": item.resets_at}
                for item in sample.windows
            } if sample else None
            state = State.HELD if record.pending and record.state not in _LATCHED else record.state
            if record.failure in TRANSIENT_FAILURES and state is State.READY and not grace:
                state = State.HELD
            failure = record.failure or (Failure.ORPHANED_REFRESH if record.pending else None)
            block_reason = None
            if record.security_failure:
                block_reason = record.security_failure.value
            elif state is State.SUSPENDED:
                block_reason = (record.checkpoint.reason if record.checkpoint and record.checkpoint.state is State.SUSPENDED
                                else "quota_exhausted")
            elif state is State.HELD and failure:
                block_reason = failure.value
            result = {"state": state.value, "refresh_in_progress": record.pending, "windows": windows,
                      "sampled_at": sample.sampled_at if sample else None,
                      "freshness": "grace" if grace else "fresh" if ttl is not None and not record.failed_at
                      else "stale" if sample else "missing"}
            result.update(
                override_until=record.override.expires(now) if record.override and ttl is not None
                and failure is None and not record.security_failure else None,
                failure=failure.value if failure else None,
                security_failure=record.security_failure.value if record.security_failure else None,
                checkpoint=record.checkpoint.encode() if record.checkpoint else None,
                ordinary_usage_allowed=sample.ordinary_usage_allowed if sample else None,
                thresholds={key: vars(getattr(self.profile.thresholds, key)) for key in ("five_hour", "weekly")},
                grace_seconds=policy.grace_seconds,
                confirmed_models=list(policy.confirmed_models),
                single_meter=sample.single_meter if sample else None,
                block_reason=block_reason,
            )
            if not shadow:
                try:
                    _, events = self._responses(files)
                    result["responses"] = {name: info | {"at": info["at"]["wall"]}
                                           for name, info in events.items() if now.follows(Stamp.decode(info["at"]))}
                except (UnsafeStore, ValueError, OSError, RecursionError):
                    result["responses"] = None
            if shadow:
                report = read_private(files.directory, "last-shadow.json").content
                result["simulated"] = None
                if report is not None:
                    summary = strict_loads(report)
                    if not isinstance(summary, dict) or set(summary) != {"state", "observation", "failure"}:
                        raise UnsafeStore("Malformed shadow report")
                    result["simulated"] = {
                        "state": State(summary["state"]).value, "observation": Observation(summary["observation"]).value,
                        "failure": Failure(summary["failure"]).value if summary["failure"] is not None else None,
                    }
            files.verify_state()
            return result

    def claim_desktop_notice(self, model: str | None = None) -> str | None:
        """Claim at most one notice per crossed severity and quota window reset."""
        with locked(self.directory, 0) as files:
            record = self._current(files)
            if record.pending or self._fresh_ttl(record.cached, self.clock()) is None:
                return None
            if model is not None:
                _, policy = self._admission(files)
                if not self._model_candidate(model, policy) or not self._model_compatible(model, record.cached):
                    return None
            original = read_private(files.directory, "desktop-notices.json")
            notices = {} if original.content is None else strict_loads(original.content)
            if not isinstance(notices, dict):
                raise UnsafeStore("Malformed desktop notice record")
            previous = notices.get("windows", {}) if notices.get("generation") == self.profile.generation else {}
            if not isinstance(previous, dict):
                raise UnsafeStore("Malformed desktop notice windows")
            updated = {}
            messages = []
            for item in record.cached.snapshot.windows:
                label = "5 ore" if item.window.value == 300 else "7 giorni"
                thresholds = self.profile.thresholds.for_window(item.window)
                level = sum(item.used_percent >= threshold for threshold in
                            (thresholds.warning, thresholds.checkpoint, thresholds.suspension))
                if not record.cached.snapshot.ordinary_usage_allowed:
                    level = 3
                key = item.window.name
                prior = previous.get(key)
                valid = (isinstance(prior, list) and len(prior) in (2, 3)
                         and all(type(value) is int and 0 <= value <= 3 for value in prior[1:]))
                high = prior[1] if valid and prior[0] == item.resets_at else 0
                updated[key] = [item.resets_at, max(high, level), level]
                if valid and prior[-1] > level and (prior[-1] == 3 or level == 0):
                    messages.append(f"{label}: disponibilità ripristinata ({item.used_percent}% utilizzato)")
                if level > high:
                    status = ("attenzione", "checkpoint", "soglia di sospensione")[level - 1]
                    if not record.cached.snapshot.ordinary_usage_allowed:
                        status = "quota ordinaria non disponibile"
                    messages.append(f"{label}: {item.used_percent}% utilizzato ({status})")
            if updated == previous:
                return None
            if messages and record.state is State.SUSPENDED:
                messages.append("Sospensione CQG registrata. Verifica cqg status prima di riprendere.")
            data = json.dumps({"generation": self.profile.generation, "windows": updated}).encode()
            write_private(files.directory, "desktop-notices.json", original, data, files.verify_state)
            return "\n".join(messages) or None

    def change_thresholds(self, thresholds: WindowThresholds) -> None:
        """Migrate only the cache generation. Preserve the latch and checkpoint."""
        updated = replace(self.profile, thresholds=thresholds)
        with locked(self.directory, self.lock_timeout) as files:
            data = files.read()
            if isinstance(data, dict) and data.get("generation") == updated.generation:
                # The management journal may replay a migration after publication.
                Record.decode(data, updated.generation, files.lock_id, updated.binding_id)
                files.verify_state()
                return
            record = Record.decode(data, self.profile.generation, files.lock_id, self.profile.binding_id)
            if record.pending:
                raise UnsafeStore("Reconcile the unfinished reader before changing thresholds")
            files.publish(replace(record, cached=None, override=None, failed_at=None).encode(updated.generation, files.lock_id))

    def refresh(self, model: str | None = None, *,
                reconcile_orphan: Callable[[], bool] | None = None) -> Outcome:
        """Take a fresh sample; only the trusted monitor may reconcile an orphan.

        The state lock serializes the lease probe and the new read with every
        other Guard reader. Manual refresh and hooks retain their denial behavior.
        """
        try:
            with locked(self.directory, self.lock_timeout) as files:
                record = self._current(files)
                _, policy = self._admission(files)
                orphan_recovery = record.pending
                if orphan_recovery:
                    if (reconcile_orphan is None or record.state is State.MAINTENANCE
                            or record.security_failure not in (None, Failure.ORPHANED_REFRESH)
                            or (record.failure in SECURITY_FAILURES
                                and record.failure is not Failure.ORPHANED_REFRESH)):
                        return _denied(Failure.ORPHANED_REFRESH, record.state)
                    try:
                        reconciled = reconcile_orphan() is True
                    except Exception:
                        reconciled = False
                    if not reconciled:
                        return _denied(Failure.ORPHANED_REFRESH, record.state)
                    # Keep the durable marker and orphan hold until the new
                    # account-bound read is validated. Never recover an override
                    # or apply grace to the abandoned observation.
                    record = replace(record, state=(State.SUSPENDED if record.state is State.SUSPENDED
                                                    else State.HELD),
                                     cached=None, override=None, failed_at=None, failure=None,
                                     security_failure=Failure.ORPHANED_REFRESH)
                record, decision, now = self._refresh(
                    files, record, self.clock(), policy=policy, orphan_recovery=orphan_recovery,
                )
                return self._finish(files, record, decision, now, publish=True)
        except BusyStore:
            return _denied(Failure.STORE_BUSY)
        except (UnsafeStore, OSError, ValueError, RecursionError):
            return _denied(Failure.UNSAFE_STATE)

    def observe_shadow(self, model: str, *, refresh: bool, force: bool = False) -> dict:
        """Record one decision summary in a dedicated shadow store without latching."""
        with locked(self.directory, self.lock_timeout) as files:
            record = self._current(files)
            now = self.clock()
            _, policy = self._admission(files)
            ttl = self._fresh_ttl(record.cached, now)
            if record.pending:
                decision = _denied(Failure.ORPHANED_REFRESH).decision
            elif not self._model_candidate(model, policy):
                decision = _denied(Failure.MODEL_INCOMPATIBLE).decision
            elif ttl is not None and not force:
                decision = self._evaluate(record.cached.snapshot, record, now, ttl)
            elif refresh:
                record, decision, now = self._refresh(files, record, now)
                self._publish(files, record)
            else:
                decision = Decision(State.HELD, Observation.STALE)
            if record.cached is not None and not self._model_compatible(model, record.cached):
                decision = _denied(Failure.MODEL_INCOMPATIBLE).decision
            diagnostic = {
                "state": decision.state.value, "observation": decision.observation.value,
                "failure": decision.failure.value if decision.failure else None,
            }
            original = read_private(files.directory, "last-shadow.json")
            data = (json.dumps(diagnostic, separators=(",", ":")) + "\n").encode()
            if original.content != data:
                write_private(files.directory, "last-shadow.json", original, data, files.verify_state)
            return diagnostic

    def check(
        self,
        model: str,
        *,
        refresh: bool = True,
        warning_context: bool = False,
        stop_turn: str | None = None,
        invalid_input: bool = False,
        denial_response: CheckpointResponse = CheckpointResponse.LOCAL_CHECK,
    ) -> Outcome:
        """Evaluate one guarded boundary and atomically claim any model advisory."""
        waiting_since = time.monotonic()
        try:
            with locked(self.directory, self.lock_timeout) as files:
                record = self._current(files)
                now = self.clock()
                _, policy = self._admission(files)
                ttl = self._fresh_ttl(record.cached, now)
                publish = False
                if record.pending:
                    return self._finish(files, record, _denied(Failure.ORPHANED_REFRESH, record.state).decision, now,
                                        warning_context, stop_turn, denial_response=denial_response)
                if invalid_input or not valid_identifier(model) or not self._model_candidate(model, policy):
                    failure = Failure.INVALID if invalid_input or not valid_identifier(model) else Failure.MODEL_INCOMPATIBLE
                    # Incompatible hook input cannot establish anything about the
                    # paired account. Deny this event without poisoning its cache.
                    if record.override:
                        self._publish(files, replace(record, override=None))
                    else:
                        files.verify_state()
                    return _denied(failure, record.state)
                grace = self._grace_active(record, now, policy)
                retry_due = (record.failed_at is None or not now.follows(record.failed_at)
                             or now.elapsed - record.failed_at.elapsed >= _RETRY_SECONDS)
                if grace and (not refresh or not retry_due or time.monotonic() - waiting_since > _MAX_LOCK_WAIT_BEFORE_READ):
                    decision = self._grace_decision(record.failure)
                elif ttl is not None and record.failed_at is None:
                    decision = self._evaluate(record.cached.snapshot, record, now, ttl)
                elif not refresh:
                    # Stop can suppress continuation using local evidence without latching
                    # the whole deployment for a cache miss it cannot refresh.
                    if record.override:
                        self._publish(files, replace(record, override=None))
                    else:
                        files.verify_state()
                    state = record.state if record.state in _LATCHED else State.HELD
                    return Outcome(Decision(state, Observation.STALE,
                                            failure=record.security_failure or record.failure or Failure.STALE))
                elif time.monotonic() - waiting_since > _MAX_LOCK_WAIT_BEFORE_READ:
                    # The first reader consumed most of our native hook budget.
                    # Do not start a second transaction if there is no usable sample.
                    return _denied(record.security_failure or record.failure or Failure.STORE_BUSY, record.state)
                else:
                    record, decision, now = self._refresh(files, record, now, policy=policy)
                    publish = True
                if (record.cached is not None and decision.failure not in SECURITY_FAILURES
                        and not record.security_failure and not self._model_compatible(model, record.cached)):
                    # Retain the account observation, but never authorize a model
                    # for which the shared meter is not sufficiently established.
                    self._finish(files, replace(record, override=None), decision, now, publish=publish or record.override is not None)
                    return _denied(Failure.MODEL_INCOMPATIBLE)
                return self._finish(
                    files, record, decision, now, warning_context, stop_turn, publish=publish,
                    denial_response=denial_response,
                )
        except BusyStore:
            return _denied(Failure.STORE_BUSY)
        except (UnsafeStore, OSError, ValueError, RecursionError):
            return _denied(Failure.UNSAFE_STATE)

    def _refresh(self, files: LockedFiles, record: Record, start: Stamp,
                 requested_at=None, *, policy=Admission(), orphan_recovery=False):
        self._publish(files, replace(record, pending=True))
        try:
            reading = self.reader(None)
        except Exception:
            # An arbitrary provider error cannot confirm that its child exited.
            return replace(record, pending=True, cached=None, failed_at=None), _denied(Failure.ORPHANED_REFRESH, record.state).decision, start

        now = self.clock()
        if isinstance(reading, Failure) and reading in TRANSIENT_FAILURES:
            if requested_at is None and now.follows(start) and self._grace(record, now, policy):
                return replace(record, failed_at=now), self._grace_decision(reading), now
        cached = None
        if isinstance(reading, Snapshot):
            if reading.binding_id != self.profile.binding_id:
                reading = Failure.BINDING_MISMATCH
            elif not now.follows(start) or not start.wall <= reading.sampled_at <= now.wall:
                reading = Failure.INVALID
            elif max(now.elapsed - start.elapsed, now.wall - start.wall) > self.read_timeout:
                reading = Failure.TIMEOUT
            else:
                cached = Cached(reading, start, _cache_ttl(reading, self.profile.thresholds, start.wall))
        elif not isinstance(reading, Failure):
            return replace(record, pending=True, cached=None, failed_at=None), _denied(Failure.ORPHANED_REFRESH, record.state).decision, now

        ttl = self._fresh_ttl(cached, now)
        if orphan_recovery:
            if cached is not None and ttl is not None:
                # The verified lease and fresh bound reading resolve exactly the
                # orphan hold, even if the quota itself is still exhausted.
                record = replace(record, security_failure=None)
            elif isinstance(reading, Failure) and reading in SECURITY_FAILURES and reading is not Failure.ORPHANED_REFRESH:
                # Never hide a newly discovered integrity/account/cleanup failure
                # behind the earlier recoverable orphan marker.
                record = replace(record, security_failure=reading)
        if cached is not None and ttl is None:
            decision = Decision(record.state if record.state in _LATCHED else State.HELD,
                                Observation.STALE, failure=Failure.STALE)
            cached = None
        elif requested_at is not None:
            decision = resume(
                record.state, reading, self.profile.thresholds, binding_id=self.profile.binding_id,
                requested_at=requested_at, now=now.wall, max_age=ttl or 1,
            )
        else:
            previous = record.cached.snapshot if record.cached and now.follows(record.cached.start) else None
            decision = self._evaluate(reading, record, now, ttl or 1, previous)
        pending = (reading in (Failure.CLEANUP, Failure.ORPHANED_REFRESH)
                   or (orphan_recovery and cached is None
                       and record.security_failure is Failure.ORPHANED_REFRESH))
        return replace(record, pending=pending, cached=cached, failed_at=None), decision, now

    def _finish(
        self, files: LockedFiles, record: Record, decision: Decision, now: Stamp,
        warning_context: bool = False, stop_turn: str | None = None, *, publish: bool = False,
        denial_response: CheckpointResponse = CheckpointResponse.LOCAL_CHECK,
    ) -> Outcome:
        advisory = None
        security = record.security_failure
        if decision.failure in SECURITY_FAILURES:
            security = security or decision.failure
        if decision.allows_operation and denial_response is CheckpointResponse.MANUAL_RECOVERY:
            security = None
        if security and not decision.failure:
            decision = replace(decision, failure=security)
        failure = decision.failure
        if decision.stop_requested and (security or failure):
            failure = record.failure or failure
        warmed = decision.state in (State.WARNING, State.CHECKPOINT)
        warned = record.warned if warmed else False
        checkpointed = record.checkpointed if warmed else False
        turns = record.stop_turns if decision.stop_requested else ()
        if warmed and warning_context and not warned:
            advisory = Advisory.WARNING
            warned = True
        grant = record.override
        if (decision.state is not State.SUSPENDED or record.pending or not grant or not grant.expires(now)
                or security or decision.failure
                or decision.observation not in (Observation.FRESH, Observation.RESET_DETECTED)
                or denial_response is CheckpointResponse.MANUAL_RECOVERY):
            grant = None
        if decision.stop_requested and not grant and stop_turn is not None:
            updated = record.with_stop(stop_turn)
            if updated != record.stop_turns:
                advisory = Advisory.STOP
                turns = updated

        checkpoint = record.checkpoint
        if decision.checkpoint and (decision.state is State.SUSPENDED or not checkpointed):
            assert record.cached is not None
            snapshot = record.cached.snapshot
            windows = tuple(item for item in snapshot.windows if item.window in decision.triggering_windows)
            response = denial_response
            if advisory is Advisory.WARNING:
                response = CheckpointResponse.WARNING_CONTEXT
            elif advisory is Advisory.STOP:
                response = CheckpointResponse.STOP_CONTEXT
            elif decision.allows_operation and denial_response in (
                CheckpointResponse.PROMPT_DENIAL, CheckpointResponse.TOOL_DENIAL, CheckpointResponse.STOP_SUPPRESSION,
            ):
                response = CheckpointResponse.ALLOW
            checkpoint = Checkpoint(
                now.wall, decision.state, decision.observation, windows, not snapshot.ordinary_usage_allowed,
                snapshot.sampled_at, __version__, response,
            )
            checkpointed = warmed
        update = replace(
            record, state=decision.state, warned=warned, checkpointed=checkpointed,
            stop_turns=turns, checkpoint=checkpoint, override=grant, failure=failure, security_failure=security,
            failed_at=record.failed_at if decision.observation is Observation.GRACE else None,
        )
        if publish or update != record:
            self._publish(files, update)
        else:
            files.verify_state()
        final = self.clock()
        valid = (self._grace_active(update, final, self._admission(files)[1])
                 if decision.observation is Observation.GRACE else self._fresh_ttl(update.cached, final) is not None)
        if (decision.allows_operation or grant) and not valid:
            return self._finish(
                files, replace(update, cached=None, failed_at=None), Decision(State.SUSPENDED if grant else State.HELD,
                                                              Observation.STALE, failure=Failure.STALE), now,
                stop_turn=stop_turn, publish=True, denial_response=denial_response,
            )
        return Outcome(decision, advisory, bool(grant and grant.expires(final)))

    def recover(self, model: str | None = None, *, reconcile: Callable[[], bool] | None = None) -> Outcome:
        """Explicit operator action. A reconciler must independently confirm no reader survived."""
        try:
            requested = self.clock()
            # A monitor can own the state lock throughout its bounded reader RPC.
            with locked(self.directory, max(self.lock_timeout, OPERATOR_READER_TIMEOUT + 1)) as files:
                record = self._current(files)
                if record.pending:
                    try:
                        reconciled = reconcile is not None and reconcile() is True
                    except Exception:
                        reconciled = False
                    if not reconciled:
                        return _denied(Failure.ORPHANED_REFRESH, record.state)
                    record = replace(record, state=record.state if record.state in _LATCHED else State.HELD,
                                     failed_at=None)
                now = self.clock()
                if not now.follows(requested):
                    return Outcome(self._evaluate(Failure.INVALID, record, now, 1))
                ttl = self._fresh_ttl(record.cached, now)
                if not record.pending and record.state not in _LATCHED and ttl is not None and not record.failed_at:
                    return self._finish(files, record, self._evaluate(record.cached.snapshot, record, now, ttl),
                                        now, denial_response=CheckpointResponse.MANUAL_RECOVERY)
                record, decision, now = self._refresh(files, record, now, requested.wall)
                return self._finish(
                    files, record, decision, now, publish=True, denial_response=CheckpointResponse.MANUAL_RECOVERY,
                )
        except BusyStore:
            return _denied(Failure.STORE_BUSY)
        except (UnsafeStore, OSError, ValueError, RecursionError):
            return _denied(Failure.UNSAFE_STATE)
