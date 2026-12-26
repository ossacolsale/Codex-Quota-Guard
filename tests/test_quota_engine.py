import unittest

from codex_quota_guard.decision import Observation, State, Thresholds, WindowThresholds, evaluate, resume
from codex_quota_guard.quota import Binding, Failure, ReadError, Snapshot, Window, normalize_quota, validate_user
from tests.fixtures import BINDING, NOW, account_result, quota_result


class SchemaTests(unittest.TestCase):
    def assert_failure(self, failure, result):
        with self.assertRaises(ReadError) as error:
            normalize_quota(result, BINDING, NOW)
        self.assertIs(error.exception.failure, failure)

    def test_windows_are_identified_by_duration_even_with_slots_swapped(self):
        result = quota_result()
        bucket = result["rateLimitsByLimitId"]["codex"]
        bucket["primary"], bucket["secondary"] = bucket["secondary"], bucket["primary"]
        reading = normalize_quota(result, BINDING, NOW)
        self.assertEqual((reading.five_hour.used_percent, reading.weekly.used_percent), (25, 40))

    def test_compatibility_view_only_when_map_is_absent(self):
        result = quota_result()
        result["rateLimits"] = result.pop("rateLimitsByLimitId")["codex"]
        self.assertIsInstance(normalize_quota(result, BINDING, NOW), Snapshot)
        result["rateLimitsByLimitId"] = {}
        self.assert_failure(Failure.MISSING, result)
        result["rateLimitsByLimitId"] = None
        self.assert_failure(Failure.INVALID, result)

    def test_malformed_missing_and_unsupported_window_fields(self):
        cases = (
            ("usedPercent", True, Failure.INVALID),
            ("usedPercent", 42.0, Failure.INVALID),
            ("usedPercent", -1, Failure.INVALID),
            ("usedPercent", 101, Failure.INVALID),
            ("usedPercent", "42", Failure.INVALID),
            ("windowDurationMins", None, Failure.MISSING),
            ("windowDurationMins", True, Failure.INVALID),
            ("windowDurationMins", 0, Failure.INVALID),
            ("windowDurationMins", 60, Failure.UNSUPPORTED),
            ("windowDurationMins", 10_080, Failure.INVALID),
            ("resetsAt", None, Failure.MISSING),
            ("resetsAt", True, Failure.INVALID),
            ("resetsAt", NOW + 301 * 60 + 1, Failure.INVALID),
        )
        for field, value, failure in cases:
            with self.subTest(field=field, value=value):
                result = quota_result()
                result["rateLimitsByLimitId"]["codex"]["primary"][field] = value
                self.assert_failure(failure, result)

    def test_requires_both_windows(self):
        result = quota_result()
        result["rateLimitsByLimitId"]["codex"].pop("primary")
        self.assert_failure(Failure.MISSING, result)

    def test_wrong_account_and_conflicting_meter(self):
        result = quota_result()
        result["accountId"] = "other-synthetic-account"
        self.assert_failure(Failure.BINDING_MISMATCH, result)
        result = quota_result()
        result["ordinaryUsageAllowed"] = None
        self.assert_failure(Failure.BINDING_MISMATCH, result)
        result = quota_result()
        result["rateLimitsByLimitId"]["codex"]["limitId"] = "synthetic-other-meter"
        self.assert_failure(Failure.BINDING_MISMATCH, result)
        result["rateLimitsByLimitId"] = {"other": result["rateLimitsByLimitId"]["codex"]}
        self.assert_failure(Failure.UNSUPPORTED, result)

    def test_managed_default_provider_identity_contract(self):
        validate_user(account_result(), BINDING)
        for changes, failure in (
            ({"userId": "other-synthetic-user"}, Failure.BINDING_MISMATCH),
            ({"account": None}, Failure.AUTH_UNAVAILABLE),
            ({"account": "chatgpt"}, Failure.INVALID),
            ({"account": {"type": "apiKey"}}, Failure.UNSUPPORTED),
            ({"requiresOpenaiAuth": False}, Failure.UNSUPPORTED),
        ):
            with self.subTest(changes=changes):
                with self.assertRaises(ReadError) as error:
                    validate_user(account_result() | changes, BINDING)
                self.assertIs(error.exception.failure, failure)


class DecisionTests(unittest.TestCase):
    def decide(self, reading, *, now=NOW, state=State.READY, previous=None, thresholds=Thresholds(),
               security_hold=False):
        return evaluate(
            reading, thresholds, binding_id=BINDING.local_id, now=now, max_age=20,
            state=state, previous=previous, security_hold=security_hold,
        )

    def reading(self, five_hour, weekly, *, sampled_at=NOW):
        return normalize_quota(quota_result(five_hour, weekly, sampled_at=sampled_at), BINDING, sampled_at)

    def test_exact_boundaries_on_each_window(self):
        for window in Window:
            for percent, state in (
                (0, State.READY), (79, State.READY), (80, State.WARNING), (84, State.WARNING),
                (85, State.CHECKPOINT), (89, State.CHECKPOINT), (90, State.SUSPENDED),
                (100, State.SUSPENDED),
            ):
                with self.subTest(window=window, percent=percent):
                    values = (percent, 0) if window is Window.FIVE_HOUR else (0, percent)
                    decision = self.decide(self.reading(*values))
                    self.assertIs(decision.state, state)
                    self.assertEqual(decision.allows_operation, state is not State.SUSPENDED)
                    self.assertEqual(decision.triggering_windows, () if percent < 80 else (window,))

    def test_configurable_thresholds_must_be_ordered_in_bounds(self):
        self.assertIs(self.decide(self.reading(30, 0), thresholds=Thresholds(10, 20, 30)).state, State.SUSPENDED)
        for values in ((True, 85, 90), (-1, 50, 80), (80, 80, 90), (80, 90, 101), (80, 90, 85)):
            with self.subTest(values=values), self.assertRaises(ValueError):
                Thresholds(*values)

    def test_independent_thresholds_on_every_boundary(self):
        bounds = WindowThresholds(Thresholds(20, 40, 60), Thresholds(30, 50, 70))
        for window in Window:
            thresholds = bounds.for_window(window)
            for boundary, below, reached in (
                (thresholds.warning, State.READY, State.WARNING),
                (thresholds.checkpoint, State.WARNING, State.CHECKPOINT),
                (thresholds.suspension, State.CHECKPOINT, State.SUSPENDED),
            ):
                for percent, expected in ((boundary - 1, below), (boundary, reached)):
                    with self.subTest(window=window, percent=percent):
                        values = (percent, 0) if window is Window.FIVE_HOUR else (0, percent)
                        self.assertIs(self.decide(self.reading(*values), thresholds=bounds).state, expected)

    def test_ordinary_usage_refusal_suspends_even_at_low_percent(self):
        result = quota_result()
        result["ordinaryUsageAllowed"] = False
        decision = self.decide(normalize_quota(result, BINDING, NOW))
        self.assertIs(decision.state, State.SUSPENDED)
        self.assertTrue(decision.stop_requested)
        self.assertTrue(decision.checkpoint)

    def test_any_failure_or_incorrect_binding_denies(self):
        for failure in Failure:
            with self.subTest(failure=failure):
                decision = self.decide(failure)
                self.assertIs(decision.state, State.HELD)
                self.assertIs(decision.failure, failure)
        other = Binding("other-profile", BINDING.user_id, BINDING.account_id, BINDING.models)
        decision = self.decide(normalize_quota(quota_result(), other, NOW))
        self.assertIs(decision.observation, Observation.BINDING_MISMATCH)
        self.assertFalse(decision.allows_operation)

    def test_stale_clock_reversal_and_expired_window_deny(self):
        reading = self.reading(1, 1)
        for moment in (NOW - 1, NOW + 20):
            with self.subTest(moment=moment):
                decision = self.decide(reading, now=moment)
                self.assertIs(decision.observation, Observation.STALE)
                self.assertFalse(decision.allows_operation)
        reading = normalize_quota(quota_result(sampled_at=NOW - 100), BINDING, NOW)
        self.assertIs(self.decide(reading).observation, Observation.STALE)

    def test_checkpoint_and_suspension_entry_are_idempotent(self):
        for level, percent in ((State.CHECKPOINT, 85), (State.SUSPENDED, 90)):
            reading = self.reading(percent, 0)
            first = self.decide(reading)
            self.assertTrue(first.checkpoint)
            again = self.decide(reading, state=first.state)
            self.assertIs(again.state, level)
            self.assertFalse(again.checkpoint)

    def test_suspension_survives_unknown_and_clears_on_fresh_quota(self):
        before = self.reading(98, 50, sampled_at=NOW - 100)
        fresh = self.reading(2, 55)
        self.assertIs(self.decide(fresh, previous=before).observation, Observation.RESET_DETECTED)
        decision = self.decide(fresh, state=State.SUSPENDED, previous=before)
        self.assertIs(decision.state, State.READY)
        self.assertIs(self.decide(Failure.TIMEOUT, state=State.SUSPENDED).state, State.SUSPENDED)
        self.assertIs(self.decide(fresh, state=State.HELD).state, State.READY)
        self.assertIs(self.decide(fresh, state=State.HELD, security_hold=True).state, State.HELD)
        self.assertIs(self.decide(fresh, state=State.MAINTENANCE).state, State.MAINTENANCE)

    def test_lower_usage_before_old_boundary_does_not_confirm_reset(self):
        before = self.reading(98, 50, sampled_at=NOW - 10)
        self.assertIs(self.decide(self.reading(2, 50), previous=before).observation, Observation.FRESH)

    def test_only_explicit_resume_with_a_new_safe_read_can_clear_latch(self):
        def request(reading):
            return resume(
                State.SUSPENDED, reading, Thresholds(), binding_id=BINDING.local_id,
                requested_at=NOW, now=NOW, max_age=20,
            )
        self.assertIs(request(self.reading(1, 2, sampled_at=NOW - 1)).state, State.SUSPENDED)
        self.assertIs(request(self.reading(1, 90)).state, State.SUSPENDED)
        self.assertIs(request(Failure.INVALID).state, State.SUSPENDED)
        self.assertIs(request(self.reading(1, 2)).state, State.READY)
