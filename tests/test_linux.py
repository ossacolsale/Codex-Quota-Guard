"""Offline Linux lifecycle, native responses and operator approvals."""

from dataclasses import replace
import io
import json
import os
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import Mock, patch

from codex_quota_guard._files import UnsafeStore
from codex_quota_guard.desktop import confirm_override
from codex_quota_guard.hooks import HookEvent, hook_entry, hook_response
from codex_quota_guard.operator_status import format_status
from codex_quota_guard.quota import Failure, normalize_quota
from codex_quota_guard.service import NAME, UNIT, Service, _run, notify_hook_review, poll
from codex_quota_guard.state_store import StateStore
from tests.fixtures import BINDING, NOW, quota_result
from tests.test_state_store import Clock, MODEL, PROFILE


class LinuxTests(unittest.TestCase):
    def setUp(self):
        self.home = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.clock = Clock()
        self.usage = 25
        self.ordinary = True
        self.store = StateStore(self.home, PROFILE, self.sample, clock=self.clock)
        self.store.initialize()

    def sample(self, model):
        now = self.clock().wall
        result = quota_result(self.usage, 10, sampled_at=now)
        result["ordinaryUsageAllowed"] = self.ordinary
        return normalize_quota(result, BINDING, now)

    @staticmethod
    def native_payload(event, **fields):
        # Schema fields from Codex rust-v0.176.0-alpha.10 and rust-v0.172.0.
        data = {"session_id": "fixture-session", "transcript_path": None, "cwd": "/synthetic",
                "hook_event_name": event.value, "model": MODEL}
        if event is not HookEvent.SESSION_START:
            data["turn_id"] = "fixture-turn"
        if event in (HookEvent.PRE_COMPACT, HookEvent.POST_COMPACT):
            data["trigger"] = "auto"
        else:
            data["permission_mode"] = "default"
        if event in (HookEvent.PRE_TOOL_USE, HookEvent.POST_TOOL_USE, HookEvent.PERMISSION):
            data.update(tool_name="mcp__fixture__test", tool_input={"query": "synthetic"})
        if event in (HookEvent.PRE_TOOL_USE, HookEvent.POST_TOOL_USE):
            data["tool_use_id"] = "fixture-tool"
        if event is HookEvent.POST_TOOL_USE:
            data["tool_response"] = {"result": "synthetic"}
        if event is HookEvent.USER_PROMPT_SUBMIT:
            data["prompt"] = "synthetic"
        if event is HookEvent.SESSION_START:
            data["source"] = "startup"
        if event in (HookEvent.SUBAGENT_START, HookEvent.SUBAGENT_STOP):
            data.update(agent_id="fixture-agent", agent_type="worker")
        if event in (HookEvent.STOP, HookEvent.SUBAGENT_STOP):
            data.update(stop_hook_active=False, last_assistant_message=None)
        if event is HookEvent.SUBAGENT_STOP:
            data["agent_transcript_path"] = None
        return json.dumps(data | fields).encode()

    def invoke(self, event, **fields):
        return hook_response(event, self.native_payload(event, **fields), self.store, qualified_tools=None)

    def test_native_payloads_at_low_usage_and_invalid_event_is_local(self):
        self.store.refresh(MODEL)
        for event in HookEvent:
            with self.subTest(event=event.value):
                self.assertEqual(self.invoke(event), {})
        original = (self.home / "state.json").read_bytes()
        for fields, reason in (({"model": "unqualified"}, "model_incompatible"), ({"model": None}, "invalid"),
                               ({"tool_name": None}, "invalid"), ({"hook_event_name": "Stop"}, "invalid")):
            with self.subTest(fields=fields):
                read_fd, write_fd = os.pipe()
                with os.fdopen(write_fd, "wb") as stream:
                    stream.write(self.native_payload(HookEvent.PRE_TOOL_USE, **fields))
                stdout = io.BytesIO()
                with os.fdopen(read_fd, "rb") as stream:
                    hook_entry(HookEvent.PRE_TOOL_USE, stream, stdout, lambda: self.store)
                output = json.loads(stdout.getvalue())["hookSpecificOutput"]
                self.assertEqual(output["permissionDecision"], "deny")
                self.assertIn(reason, output["permissionDecisionReason"])
                self.assertEqual(self.store.status()["responses"]["PreToolUse"]["failure"], reason)
                self.assertEqual((self.home / "state.json").read_bytes(), original)
        self.assertEqual(self.invoke(HookEvent.USER_PROMPT_SUBMIT), {})

    def test_all_ten_responses_and_override_never_grants_native_permission(self):
        self.usage = 91
        self.store.refresh(MODEL)
        self.assertEqual(self.invoke(HookEvent.USER_PROMPT_SUBMIT)["decision"], "block")
        self.assertEqual(self.invoke(HookEvent.PRE_TOOL_USE)["hookSpecificOutput"]["permissionDecision"], "deny")
        self.assertEqual(self.invoke(HookEvent.PERMISSION)["hookSpecificOutput"]["decision"]["behavior"], "deny")
        for event in (HookEvent.SESSION_START, HookEvent.PRE_COMPACT, HookEvent.POST_COMPACT,
                      HookEvent.STOP, HookEvent.SUBAGENT_STOP):
            self.assertFalse(self.invoke(event)["continue"])
        for event in (HookEvent.POST_TOOL_USE, HookEvent.SUBAGENT_START):
            self.assertIn("Stop working", self.invoke(event)["hookSpecificOutput"]["additionalContext"])
        self.assertEqual(self.store.set_override(1), NOW + 60)
        for event in HookEvent:
            self.assertEqual(self.invoke(event), {})
        self.clock.advance(59)
        self.assertEqual(self.invoke(HookEvent.USER_PROMPT_SUBMIT), {})
        self.clock.advance(1)
        self.assertEqual(self.invoke(HookEvent.USER_PROMPT_SUBMIT)["decision"], "block")
        self.assertEqual(self.store.status()["state"], "suspended")
        self.assertIsNone(self.store.status()["override_until"])

    def test_override_revocation_and_denial_on_unverified_input(self):
        with self.assertRaises(UnsafeStore):
            self.store.set_override(1)
        self.ordinary = False
        self.store.refresh(MODEL)
        for invalid in (False, -1, 0, 61, 2.5):
            with self.assertRaises(ValueError):
                self.store.set_override(invalid)
        self.store.set_override(5)
        self.assertEqual(self.invoke(HookEvent.USER_PROMPT_SUBMIT), {})
        self.store.set_override(None)
        self.assertFalse(self.invoke(HookEvent.STOP)["continue"])
        self.store.set_override(5)
        self.assertEqual(self.invoke(HookEvent.USER_PROMPT_SUBMIT, model="other")["decision"], "block")
        self.assertIsNone(self.store.status()["override_until"])
        self.store.refresh(MODEL)
        self.store.set_override(5)
        self.clock.stamp = replace(self.clock.stamp, boot="reboot")
        self.assertFalse(self.invoke(HookEvent.STOP)["continue"])
        self.assertIsNone(self.store.status()["override_until"])
        self.store.refresh(MODEL)
        self.store.set_override(5)
        self.store.reader = lambda _: Failure.BINDING_MISMATCH
        self.clock.advance(30)
        self.assertEqual(self.invoke(HookEvent.USER_PROMPT_SUBMIT)["decision"], "block")
        self.assertIsNone(self.store.status()["override_until"])

    def test_desktop_requires_explicit_action(self):
        with (patch("codex_quota_guard.desktop._desktop", return_value=("/usr/bin/notify-send", {})),
              patch("codex_quota_guard.desktop.subprocess.run") as run):
            run.return_value.returncode = 0
            for reply in (b"", b"cancel", b"yes", b"accept\ncancel"):
                run.return_value.stdout = reply
                self.assertFalse(confirm_override(5))
            run.return_value.stdout = b"accept\n"
            self.assertTrue(confirm_override(5))
            self.assertIn("crediti extra", run.call_args.args[0][-1])
            run.side_effect = subprocess.TimeoutExpired("synthetic", 1)
            self.assertFalse(confirm_override(5))

    def test_monitor_transitions_and_explicit_recovery(self):
        managed = Mock()
        managed.live_store.return_value = self.store
        with patch("codex_quota_guard.service.desktop_sender") as channel:
            self.assertEqual(poll(managed), 101)  # idle interval clipped at the five-hour reset
            self.store.record_response("UserPromptSubmit", "neutral")
            for percent, delay in ((25, 22), (80, 9), (85, 4), (90, 60), (90, 60)):
                self.usage = percent
                self.assertEqual(poll(managed), delay)
            self.assertEqual(channel.return_value.call_count, 3)
            self.clock.advance(110)
            self.assertIsNone(self.store.claim_desktop_notice(MODEL))
            self.usage = 10
            poll(managed)
            self.assertIn("ripristinata", channel.return_value.call_args.args[0])
            self.assertEqual(self.store.status()["state"], "ready")
            self.assertTrue(self.store.recover(MODEL).decision.allows_operation)
            self.store.reader = lambda _: Failure.TIMEOUT
            self.clock.advance(30)
            self.assertEqual(poll(managed), 15)
            self.assertEqual(self.store.status()["failure"], "timeout")
            self.assertFalse(self.invoke(HookEvent.STOP)["continue"])

    def test_monitor_reconciles_orphan_after_reader_lease_is_free(self):
        managed = Mock()
        managed.live_store.return_value = self.store
        def interrupted(_):
            raise RuntimeError("synthetic interruption")
        self.store.reader = interrupted
        self.assertIs(self.store.refresh().decision.failure, Failure.ORPHANED_REFRESH)
        reader = Mock(side_effect=self.sample)
        self.store.reader = reader
        reader.lease_is_free.return_value = False
        with patch("codex_quota_guard.service.desktop_sender"):
            self.assertIsNone(poll(managed))
            reader.assert_not_called()
            self.assertTrue(self.store.status()["refresh_in_progress"])
            reader.lease_is_free.return_value = True
            self.assertEqual(poll(managed), 101)
            reader.assert_called_once_with(None)
            self.assertEqual(self.store.status()["state"], "ready")
            self.assertIsNone(self.store.status()["security_failure"])

    def test_hook_review_notice_retries_and_deduplicates(self):
        managed = Mock()
        managed.native_hook_status.return_value = {"native_trust": "pending", "native_trust_pending": ["Stop"]}
        with patch("codex_quota_guard.service.desktop_sender") as channel:
            channel.return_value.side_effect = subprocess.TimeoutExpired("notify-send", 1)
            self.assertIsNone(notify_hook_review(managed, None))
            channel.return_value.side_effect = None
            previous = notify_hook_review(managed, None)
            self.assertIn("1 hook da approvare", channel.return_value.call_args.args[0])
            self.assertTrue(channel.return_value.call_args.kwargs["critical"])
            self.assertEqual(notify_hook_review(managed, previous), previous)
            self.assertEqual(channel.return_value.call_count, 2)
            managed.native_hook_status.return_value = {"native_trust": "recorded"}
            self.assertIsNone(notify_hook_review(managed, previous))
            managed.native_hook_status.return_value = {"native_trust": "disabled", "native_trust_disabled": ["Stop"]}
            self.assertIsNotNone(notify_hook_review(managed, None))
            self.assertIn("1 disabilitati", channel.return_value.call_args.args[0])
            managed.live_store.assert_not_called()
        report = format_status({"events": ["Stop"], "native_trust": "pending", "native_trust_pending": ["Stop"]})
        self.assertIn("Protezione incompleta", report)
        self.assertIn("Da approvare  Stop", report)

    def test_hook_review_schedule_independent_of_quota_backoff(self):
        managed = Mock()
        for delay, expected in ((120, [0]), (None, [0, 15, 45])):
            now = 0
            reviewed, polled = [], []
            stopping = Mock()
            stopping.is_set.side_effect = lambda: now >= 65

            def wait(seconds):
                nonlocal now
                self.assertGreater(seconds, 0)
                now += min(seconds, 65 - now)

            stopping.wait.side_effect = wait

            def review(_, previous):
                reviewed.append(now)
                return previous

            def refresh(_):
                polled.append(now)
                return delay

            with (patch("codex_quota_guard.service.Event", return_value=stopping),
                  patch("codex_quota_guard.service.signal.signal"),
                  patch("codex_quota_guard.service.time.monotonic", side_effect=lambda: now),
                  patch("codex_quota_guard.service.notify_hook_review", side_effect=review),
                  patch("codex_quota_guard.service.poll", side_effect=refresh)):
                _run(managed)
            self.assertEqual(reviewed, [0, 30, 60])
            self.assertEqual(polled, expected)

    def test_security_hold_cannot_be_overridden_even_after_fresh_high_sample(self):
        self.usage = 95
        self.store.refresh(MODEL)
        self.store.set_override(5)
        self.store.reader = lambda _: Failure.BINDING_MISMATCH
        self.store.refresh(MODEL)
        self.store.reader = self.sample
        self.assertFalse(self.store.refresh(MODEL).decision.allows_operation)
        with self.assertRaises(UnsafeStore):
            self.store.set_override(5)
        self.assertFalse(self.store.recover(MODEL).decision.allows_operation)
        self.assertEqual(self.store.status()["security_failure"], "binding_mismatch")
        self.usage = 0
        self.assertFalse(self.store.refresh(MODEL).decision.allows_operation)
        self.assertTrue(self.store.recover(MODEL).decision.allows_operation)
        self.assertEqual(self.store.status()["checkpoint"]["reason"], "threshold")

    def test_service_ownership_enable_replay_and_removal(self):
        self.enterContext(patch("codex_quota_guard.service._home", return_value=self.home))
        service = Service(self.home / ".local/state/cqg-shadow")
        active = False

        def systemctl(action, *args, **kwargs):
            nonlocal active
            if action == "show":
                path = service.unit if service.unit.exists() else ""
                return (f"FragmentPath={path}\nDropInPaths=\nLoadState={'loaded' if path else 'not-found'}\n"
                        f"ActiveState={'active' if active else 'inactive'}\n")
            if action in ("stop", "start"):
                active = action == "start"

        self.enterContext(patch("codex_quota_guard.service._systemctl", side_effect=systemctl))
        service.enable()
        service.enable()
        self.assertEqual(service.status(), {"state": "active", "enabled": True})
        service.pause()
        self.assertEqual(service.status(), {"state": "inactive", "enabled": True})
        service.enable()
        self.assertEqual(service.unit.read_bytes(), UNIT)
        self.assertTrue((service.wants / NAME).is_symlink())
        service.unit.write_bytes(b"foreign")
        with self.assertRaises(UnsafeStore):
            service.remove()
        self.assertTrue(active)
        service.unit.write_bytes(UNIT)
        service.remove()
        self.assertFalse(active)
        self.assertFalse((service.wants / NAME).is_symlink())
        service.unit.symlink_to(self.home / "state.json")
        with self.assertRaises(OSError):
            service.enable()
        self.assertTrue(service.unit.is_symlink())

    def test_status_distinguishes_response_from_enforcement(self):
        self.usage = 95
        self.store.refresh(MODEL)
        self.store.record_response("UserPromptSubmit", "deny")
        self.store.set_override(5)
        report = format_status({"quota": self.store.status(), "installed": True, "configuration": "matching",
                                "events": ["UserPromptSubmit", "Stop"], "service": {"state": "active", "enabled": True}})
        for expected in ("active", "95%", "blocco richiesto", "Non osservati  Stop", "crediti extra", "non confermata",
                         "Ultima sospensione", "95% utilizzato al blocco"):
            self.assertIn(expected, report)
