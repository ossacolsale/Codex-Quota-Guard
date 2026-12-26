from concurrent.futures import ThreadPoolExecutor
import io
import json
from pathlib import Path
import tempfile
import unittest

from codex_quota_guard import __version__
from codex_quota_guard.hooks import HookEvent, hook_response, run_hook
from codex_quota_guard.quota import normalize_quota
from codex_quota_guard.state_store import StateStore
from tests.fixtures import BINDING, quota_result
from tests.test_state_store import Clock, MODEL, PROFILE


_FIXTURES = Path(__file__).resolve().parents[1] / "experiments" / "phase1" / "fixtures"


class HookTests(unittest.TestCase):
    def setUp(self):
        sandbox = tempfile.TemporaryDirectory()
        self.addCleanup(sandbox.cleanup)
        self.directory = Path(sandbox.name)
        self.clock = Clock()
        values = json.loads((_FIXTURES / "quota.json").read_text())
        self.percent = (values["five_hour"], values["weekly"])
        self.calls = 0
        self.store = self.new_store()
        self.store.initialize()

    def new_store(self):
        return StateStore(self.directory, PROFILE, self.reader, clock=self.clock)

    def reader(self, _):
        self.calls += 1
        now = self.clock().wall
        return normalize_quota(quota_result(*self.percent, sampled_at=now), BINDING, now)

    @staticmethod
    def payload(event, **changes):
        return json.dumps({
            "hook_event_name": event.value, "model": MODEL, "tool_name": "apply_patch",
            "session_id": "synthetic-session", "turn_id": "synthetic-turn",
            "prompt": "CQGDENYPROMPT", "transcript_path": "/synthetic/path-that-must-not-be-read",
            "tool_input": {"command": "cqg-block-marker.txt"},
        } | changes).encode()

    def respond(self, event, *, store=None, **changes):
        return hook_response(event, self.payload(event, **changes), store or self.store)

    def test_recovered_quota_drives_covered_gate_responses_and_active_advisory(self):
        baseline = json.loads((_FIXTURES / "observed.json").read_text())
        self.assertTrue(baseline["blocked_prompt_hook_ran"] and baseline["tool_denial_feedback_observed"])
        self.assertEqual(self.respond(HookEvent.USER_PROMPT_SUBMIT)["decision"], "block")
        pre = self.respond(HookEvent.PRE_TOOL_USE)["hookSpecificOutput"]
        self.assertEqual((pre["hookEventName"], pre["permissionDecision"]), ("PreToolUse", "deny"))
        post = self.respond(HookEvent.POST_TOOL_USE)
        self.assertEqual(set(post), {"hookSpecificOutput"})
        self.assertEqual(post["hookSpecificOutput"]["hookEventName"], "PostToolUse")
        self.assertIn("Stop working now.", post["hookSpecificOutput"]["additionalContext"])
        self.assertEqual(self.respond(HookEvent.POST_TOOL_USE, store=self.new_store()), {})
        self.assertEqual(self.respond(HookEvent.STOP)["continue"], False)
        self.assertEqual(self.calls, 1)

    def test_post_tool_can_detect_crossing_while_work_is_active(self):
        self.percent = (25, 25)
        self.assertEqual(self.respond(HookEvent.PRE_TOOL_USE), {})
        self.clock.advance(30)
        self.percent = (25, 90)
        response = self.respond(HookEvent.POST_TOOL_USE)
        self.assertIn("additionalContext", response["hookSpecificOutput"])
        self.assertEqual(set(response["hookSpecificOutput"]), {"hookEventName", "additionalContext"})
        self.assertEqual(self.calls, 2)

    def test_distinct_turns_receive_one_notice_each_and_raw_ids_are_not_saved(self):
        for turn in ("fixture-turn-one", "fixture-turn-two"):
            self.assertIn("hookSpecificOutput", self.respond(HookEvent.POST_TOOL_USE, turn_id=turn))
            self.assertEqual(self.respond(HookEvent.POST_TOOL_USE, store=self.new_store(), turn_id=turn), {})
        saved = (self.directory / "state.json").read_text()
        for raw in ("fixture-turn-one", "fixture-turn-two", "synthetic-session", "transcript_path", "CQGDENYPROMPT"):
            self.assertNotIn(raw, saved)

    def test_concurrent_post_tool_claims_emit_one_context_for_the_turn(self):
        def claim(_):
            return self.respond(HookEvent.POST_TOOL_USE, store=self.new_store())

        with ThreadPoolExecutor(max_workers=4) as threads:
            results = list(threads.map(claim, range(4)))
        self.assertEqual(sum("hookSpecificOutput" in reply for reply in results), 1)
        self.assertEqual(results.count({}), 3)
        self.assertEqual(self.calls, 1)

    def test_missing_turn_uses_one_fallback_without_suppressing_known_turns(self):
        self.assertIn("hookSpecificOutput", self.respond(HookEvent.POST_TOOL_USE, turn_id=None))
        self.assertEqual(self.respond(HookEvent.POST_TOOL_USE, store=self.new_store(), turn_id=None), {})
        self.assertIn("hookSpecificOutput", self.respond(HookEvent.POST_TOOL_USE, turn_id="another-turn"))
        self.assertEqual(self.respond(HookEvent.POST_TOOL_USE, turn_id="another-turn"), {})

    def test_marker_saturation_uses_one_fallback_without_evicting_any_turn(self):
        for index in range(64):
            self.assertIn("hookSpecificOutput", self.respond(HookEvent.POST_TOOL_USE, turn_id=f"turn-{index}"))
        self.assertIn("hookSpecificOutput", self.respond(HookEvent.POST_TOOL_USE, turn_id="first-overflow"))
        for turn_id in ("turn-0", "turn-63", "first-overflow", "second-overflow", None):
            self.assertEqual(self.respond(HookEvent.POST_TOOL_USE, store=self.new_store(), turn_id=turn_id), {})
        self.assertEqual(self.respond(HookEvent.PRE_TOOL_USE)["hookSpecificOutput"]["permissionDecision"], "deny")
        state = json.loads((self.directory / "state.json").read_text())
        self.assertEqual(len(state["stop_turns"]), 65)
        self.assertEqual(state["stop_turns"].count("unknown"), 1)
        self.percent = (10, 10)
        self.assertTrue(self.new_store().recover(MODEL).decision.allows_operation)
        self.clock.advance(30)
        self.percent = (90, 10)
        self.assertIn("hookSpecificOutput", self.respond(HookEvent.POST_TOOL_USE, turn_id="turn-0"))

    def test_active_warning_after_cached_admission_is_shared_with_prompt_and_rearmed_below_warning(self):
        self.percent = (25, 29)
        self.assertEqual(self.respond(HookEvent.PRE_TOOL_USE), {})
        self.clock.advance(30)
        self.percent = (25, 80)
        first = self.respond(HookEvent.POST_TOOL_USE)["hookSpecificOutput"]
        self.assertEqual(set(first), {"hookEventName", "additionalContext"})
        self.assertEqual(first["hookEventName"], "PostToolUse")
        self.assertIn("near its configured limit", first["additionalContext"])
        self.assertEqual(self.respond(HookEvent.POST_TOOL_USE, store=self.new_store()), {})
        self.assertEqual(self.respond(HookEvent.USER_PROMPT_SUBMIT, store=self.new_store()), {})
        self.clock.advance(15)
        self.percent = (25, 25)
        self.assertEqual(self.respond(HookEvent.POST_TOOL_USE), {})
        self.clock.advance(30)
        self.percent = (80, 25)
        self.assertIn("hookSpecificOutput", self.respond(HookEvent.POST_TOOL_USE))
        self.assertEqual(self.calls, 4)

    def test_stop_overrides_prior_warning_and_checkpoint_records_local_response(self):
        self.percent = (85, 25)
        self.respond(HookEvent.USER_PROMPT_SUBMIT)
        checkpoint = json.loads((self.directory / "state.json").read_text())["checkpoint"]
        self.assertEqual(checkpoint["response"], "warning_context")
        self.assertEqual(checkpoint["sampled_at"], self.clock().wall)
        self.clock.advance(8)
        self.percent = (25, 90)
        self.assertIn("Stop working now.", self.respond(HookEvent.POST_TOOL_USE)["hookSpecificOutput"]["additionalContext"])
        checkpoint = json.loads((self.directory / "state.json").read_text())["checkpoint"]
        self.assertEqual(checkpoint, {
            "at": self.clock().wall, "sampled_at": self.clock().wall, "guard_version": __version__,
            "state": "suspended", "observation": "fresh", "reason": "threshold", "response": "stop_context",
            "ordinary_usage_blocked": False, "windows": [[10080, 90, self.clock().wall + 1000]],
        })
        self.assertEqual(self.respond(HookEvent.POST_TOOL_USE), {})

    def test_warning_and_checkpoint_claims_are_deduplicated(self):
        self.percent = (20, 85)
        self.assertIn("additionalContext", self.respond(HookEvent.USER_PROMPT_SUBMIT)["hookSpecificOutput"])
        self.assertEqual(self.respond(HookEvent.USER_PROMPT_SUBMIT, store=self.new_store()), {})
        state = json.loads((self.directory / "state.json").read_text())
        self.assertTrue(state["warned"] and state["checkpointed"])
        self.assertEqual(self.calls, 1)

    def test_invalid_hook_input_and_unqualified_tool_block_without_reading(self):
        for payload in (
            b"{bad", b'{"hook_event_name":"UserPromptSubmit","model":"synthetic-model","model":"other"}',
            b" " * (256 * 1024 + 1), self.payload(HookEvent.STOP),
        ):
            with self.subTest(payload=payload[:50]):
                self.assertEqual(hook_response(HookEvent.USER_PROMPT_SUBMIT, payload, self.store)["decision"], "block")
        self.assertEqual(self.respond(HookEvent.PRE_TOOL_USE, tool_name="unknown-tool")["hookSpecificOutput"]["permissionDecision"], "deny")
        self.assertEqual(self.calls, 0)

    def test_stop_with_unknown_cache_uses_no_reader_and_stdout_is_one_json_document(self):
        stdout = io.BytesIO()
        run_hook(HookEvent.STOP, io.BytesIO(self.payload(HookEvent.STOP)), stdout, self.store)
        self.assertEqual(len(stdout.getvalue().splitlines()), 1)
        self.assertIs(json.loads(stdout.getvalue())["continue"], False)
        self.assertEqual(self.calls, 0)
