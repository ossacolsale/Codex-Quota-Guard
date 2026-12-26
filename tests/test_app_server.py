import json
import os
import subprocess
import threading
import time
import unittest
from dataclasses import replace
from unittest.mock import patch

from codex_quota_guard import __version__
from codex_quota_guard.app_server import RuntimeVersion, read_quota
from codex_quota_guard.quota import Failure, PairedBinding, Snapshot

from tests.fixtures import BINDING, NOW, account_result, quota_result


HOME = "/synthetic/dedicated"
READY = {"method": "account/updated", "params": {"authMode": "chatgpt", "reason": "workspaceRoutingReady"}}
REMOTE_DISABLED = {
    "method": "remoteControl/status/changed",
    "emittedAtMs": 1800000000000,
    "params": {"status": "disabled", "serverName": "synthetic-host",
               "installationId": "synthetic-installation", "environmentId": None},
}


def frame(value) -> bytes:
    return json.dumps(value).encode() + b"\n"


class PipeChild:
    """Mock subprocess backed by pipes and a thread (no process or network)."""

    def __init__(self, *, replies=None, notifications=None, trailing=(), stalled=False, unresponsive=False, exit_code=0):
        peer_read, stdin = os.pipe()
        stdout, peer_write = os.pipe()
        self.stdin = os.fdopen(stdin, "wb", buffering=0)
        self.stdout = os.fdopen(stdout, "rb", buffering=0)
        self.replies = replies or {}
        self.notifications = notifications if notifications is not None else (READY,)
        self.trailing = trailing
        self.stalled = stalled
        self.unresponsive = unresponsive
        self.exit_code = exit_code
        self.messages = []
        self.signals = []
        self.release = threading.Event()
        self.thread = threading.Thread(target=self._peer, args=(peer_read, peer_write), daemon=True)
        self.thread.start()

    def _peer(self, read, write):
        defaults = {
            1: {"platformOs": "linux", "platformFamily": "unix", "codexHome": HOME, "userAgent": "synthetic-runtime"},
            2: account_result(), 3: quota_result(), 4: account_result(),
        }
        try:
            with os.fdopen(read, "rb") as incoming, os.fdopen(write, "wb") as outgoing:
                for line in incoming:
                    request = json.loads(line)
                    self.messages.append(request)
                    if self.stalled:
                        self.release.wait(2)
                        return
                    if request["method"] == "initialized":
                        for notice in self.notifications:
                            outgoing.write(frame(notice))
                        outgoing.flush()
                        continue
                    request_id = request["id"]
                    answer = self.replies.get(request_id, defaults[request_id])
                    if answer is None:
                        return
                    data = answer if isinstance(answer, bytes) else frame({"id": request_id, "result": answer})
                    outgoing.write(data)
                    outgoing.flush()
                if not self.unresponsive:
                    for notice in self.trailing:
                        outgoing.write(frame(notice))
        except BrokenPipeError:
            pass

    def wait(self, timeout):
        self.thread.join(timeout)
        if self.thread.is_alive() or self.unresponsive and "kill" not in self.signals:
            raise subprocess.TimeoutExpired("synthetic", timeout)
        return self.exit_code

    def terminate(self):
        self.signals.append("terminate")
        if not self.unresponsive:
            self.release.set()

    def kill(self):
        self.signals.append("kill")
        self.release.set()


class ReaderTests(unittest.TestCase):
    def read(self, child, *, timeout=1, version=RuntimeVersion.ALPHA_4_1, binding=BINDING):
        try:
            return read_quota(
                lambda: child, binding, model="synthetic-model", reader_home=HOME, version=version,
                timeout=timeout, cleanup_timeout=0.15, wall_clock=lambda: NOW,
            )
        finally:
            child.release.set()
            child.thread.join(1)
            self.assertFalse(child.thread.is_alive())
            self.assertTrue(child.stdout.closed and child.stdin.closed)

    def test_explicit_alpha17_gate_and_exact_allowlist(self):
        notices = (REMOTE_DISABLED, READY | {"emittedAtMs": 1800000000010})
        child = PipeChild(notifications=notices)
        paired = PairedBinding.pair(BINDING)
        snapshot = self.read(child, version=RuntimeVersion.ALPHA_17, binding=paired)
        self.assertIsInstance(snapshot, Snapshot)
        self.assertEqual(snapshot.sampled_at, NOW)
        self.assertEqual([msg["method"] for msg in child.messages], [
            "initialize", "initialized", "account/read", "account/rateLimits/read", "account/read",
        ])
        self.assertEqual(self.read(PipeChild(notifications=notices)), Failure.UNEXPECTED_MESSAGE)
        self.assertEqual(
            read_quota(lambda: self.fail("spawned unknown runtime"), BINDING, model="synthetic-model",
                       reader_home=HOME, version="0.174.0-alpha.18"),
            Failure.UNSUPPORTED,
        )

    def test_alpha17_fails_before_poll_on_missing_or_malformed_status(self):
        for notices, failure in (
            ((READY,), Failure.UNSUPPORTED),
            ((REMOTE_DISABLED | {"emittedAtMs": -1},), Failure.INVALID),
            ((REMOTE_DISABLED | {"emittedAtMs": True},), Failure.INVALID),
            ((REMOTE_DISABLED | {"params": REMOTE_DISABLED["params"] | {"environmentId": "test"}},),
             Failure.UNEXPECTED_MESSAGE),
        ):
            with self.subTest(notices=notices):
                child = PipeChild(notifications=notices)
                self.assertEqual(self.read(child, version=RuntimeVersion.ALPHA_17), failure)
                self.assertNotIn("account/rateLimits/read", [msg["method"] for msg in child.messages])

    def test_alpha17_late_remote_status_and_account_pair_changes_invalidate_result(self):
        notices = (REMOTE_DISABLED, READY)
        paired = PairedBinding.pair(BINDING)
        for changes, failure in (
            ({"trailing": (REMOTE_DISABLED | {"params": REMOTE_DISABLED["params"] | {"status": "connected"}},)},
             Failure.UNEXPECTED_MESSAGE),
            ({"replies": {4: account_result() | {"userId": "other-user"}}}, Failure.BINDING_MISMATCH),
            ({"replies": {3: quota_result() | {"accountId": "other-account"}}}, Failure.BINDING_MISMATCH),
        ):
            with self.subTest(changes=changes):
                child = PipeChild(notifications=notices, **changes)
                self.assertEqual(self.read(child, version=RuntimeVersion.ALPHA_17, binding=paired), failure)

    def test_conflicting_codex_legacy_view_cannot_authorize(self):
        quota = quota_result()
        quota["rateLimits"] = quota_result(five_hour=95)["rateLimitsByLimitId"]["codex"]
        child = PipeChild(replies={3: quota})
        self.assertEqual(self.read(child), Failure.SUPERSEDED)

    def test_windowless_codex_update_cannot_authorize(self):
        change = {"method": "account/rateLimits/updated", "params": {"rateLimits": {"limitId": "codex"}}}
        self.assertEqual(self.read(PipeChild(trailing=(change,))), Failure.SUPERSEDED)

    def test_exact_allowlist_and_order(self):
        child = PipeChild()
        result = self.read(child)
        self.assertIsInstance(result, Snapshot)
        self.assertEqual(result.sampled_at, NOW)
        self.assertEqual((result.five_hour.used_percent, result.weekly.used_percent), (25, 40))
        self.assertEqual(child.messages, [
            {"id": 1, "method": "initialize", "params": {"clientInfo": {"name": "codex_quota_guard", "version": __version__}}},
            {"method": "initialized"},
            {"id": 2, "method": "account/read", "params": {"refreshToken": False}},
            {"id": 3, "method": "account/rateLimits/read", "params": {"excludeResetCreditDetails": True}},
            {"id": 4, "method": "account/read", "params": {"refreshToken": False}},
        ])
        self.assertEqual(child.signals, [])

    def test_account_read_does_not_depend_on_selected_model(self):
        requests = []
        for model in (None, "other", "gpt-6.3-astra"):
            child = PipeChild()
            reading = read_quota(lambda: child, BINDING, model=model, reader_home=HOME,
                                 wall_clock=lambda: NOW)
            self.assertIsInstance(reading, Snapshot)
            requests.append(child.messages)
        self.assertEqual(requests[0], requests[1])
        self.assertEqual(requests[0], requests[2])

    def test_astra_and_sol_observe_the_same_validated_meter_with_identical_requests(self):
        models = ("gpt-6.2-astra", "gpt-6.2-sol")
        binding = PairedBinding.pair(replace(BINDING, models=frozenset(models)))
        requests = []
        for model in models:
            with self.subTest(model=model):
                child = PipeChild(notifications=(REMOTE_DISABLED, READY))
                snapshot = read_quota(lambda: child, binding, model=model, reader_home=HOME,
                                      version=RuntimeVersion.ALPHA_10, wall_clock=lambda: NOW)
                self.assertIsInstance(snapshot, Snapshot)
                self.assertEqual((snapshot.five_hour.used_percent, snapshot.weekly.used_percent), (25, 40))
                self.assertFalse(child.thread.is_alive())
                requests.append(child.messages)
        self.assertEqual(requests[0], requests[1])

    def test_identity_change_and_late_auth_notification_discard_data(self):
        child = PipeChild(replies={4: account_result() | {"userId": "different-synthetic-user"}})
        self.assertIs(self.read(child), Failure.BINDING_MISMATCH)
        changed = {"method": "account/updated", "params": {"authMode": "chatgpt", "reason": None}}
        self.assertIs(self.read(PipeChild(trailing=(changed,))), Failure.BINDING_MISMATCH)
        self.assertIs(self.read(PipeChild(notifications=(READY, changed))), Failure.BINDING_MISMATCH)

    def test_unknown_auth_mode_and_signed_out_are_denied(self):
        for mode, failure in ((None, Failure.AUTH_UNAVAILABLE), ("chatgptAuthTokens", Failure.UNSUPPORTED)):
            event = READY | {"params": READY["params"] | {"authMode": mode}}
            with self.subTest(mode=mode):
                self.assertIs(self.read(PipeChild(notifications=(event,))), failure)
        self.assertIs(self.read(PipeChild(replies={2: {"account": None}})), Failure.AUTH_UNAVAILABLE)

    def test_unqualified_reader_home_or_meter(self):
        self.assertIs(self.read(PipeChild(replies={1: {
            "platformOs": "linux", "platformFamily": "unix", "codexHome": "/synthetic/other", "userAgent": "synthetic",
        }})), Failure.BINDING_MISMATCH)
        quota = quota_result()
        quota["rateLimitsByLimitId"]["codex"]["limitId"] = "synthetic-wrong-bucket"
        self.assertIs(self.read(PipeChild(replies={3: quota})), Failure.BINDING_MISMATCH)

    def test_invalid_framing_body_and_duplicate_fields(self):
        for raw in (
            b"not-json\n", b'{"id":2,"result":{"payload":NaN}}\n',
            b'{"id":2,"result":{"payload":1e999}}\n',
            b'{"id":2,"result":{"payload":9223372036854775808}}\n',
            b'{"id":2,"result":{},"id":2}\n',
            b'{"id":2,"result":{"userId":"synthetic-user","userId":"duplicate"}}\n',
            b'{"id":2,"result":{"bad":"\xff"}}\n',
            b'{"id":2,"result":[] }\n',
        ):
            with self.subTest(raw=raw):
                self.assertIs(self.read(PipeChild(replies={2: raw})), Failure.INVALID)
        self.assertIs(self.read(PipeChild(trailing=(dict(id=4, result={}),))), Failure.UNEXPECTED_MESSAGE)

    def test_unexpected_protocol_messages(self):
        for message in (
            {"id": 3, "result": {}},
            {"id": True, "result": {}},
            {"id": 9, "method": "account/chatgptAuthTokens/refresh", "params": {}},
            {"method": "thread/started", "params": {}},
        ):
            with self.subTest(message=message):
                self.assertIs(self.read(PipeChild(replies={2: frame(message)})), Failure.UNEXPECTED_MESSAGE)

    def test_explicit_other_bucket_or_matching_update_never_overrides_poll(self):
        for bucket, percent in (("other-meter", 95), ("codex", 25)):
            notice = self.quota_notice(bucket, percent)
            child = PipeChild(replies={3: frame(notice) + frame({"id": 3, "result": quota_result()})})
            with self.subTest(bucket=bucket):
                reading = self.read(child)
                self.assertIsInstance(reading, Snapshot)
                self.assertEqual(reading.five_hour.used_percent, 25)

    def test_contradictory_or_ambiguous_push_invalidates_poll(self):
        for notice in (self.quota_notice("codex", 95), self.quota_notice("codex", 5), self.quota_notice(None, 95)):
            with self.subTest(notice=notice):
                during = PipeChild(replies={3: frame(notice) + frame({"id": 3, "result": quota_result()})})
                self.assertIs(self.read(during), Failure.SUPERSEDED)
                self.assertIs(self.read(PipeChild(trailing=(notice,))), Failure.SUPERSEDED)

    def test_partial_window_push_cannot_hide_unknown_or_changed_values(self):
        windows = (
            {"windowDurationMins": 300},
            {"windowDurationMins": 300, "usedPercent": None},
            {"windowDurationMins": 300, "usedPercent": 25, "resetsAt": None},
            {"windowDurationMins": 300, "usedPercent": 25, "resetsAt": NOW + 1},
        )
        for window in windows:
            with self.subTest(window=window):
                notice = self.quota_notice("codex", 25)
                notice["params"]["rateLimits"]["primary"] = window
                self.assertIs(self.read(PipeChild(trailing=(notice,))), Failure.SUPERSEDED)

    @staticmethod
    def quota_notice(bucket, percent):
        return {"method": "account/rateLimits/updated", "params": {"rateLimits": {
            "limitId": bucket, "primary": {"usedPercent": percent, "windowDurationMins": 300},
        }}}

    def test_rpc_error_with_untrusted_text_and_abrupt_eof(self):
        raw = frame({"id": 3, "error": {"code": -32603, "message": "synthetic arbitrary details"}})
        self.assertIs(self.read(PipeChild(replies={3: raw})), Failure.RPC_ERROR)
        self.assertIs(self.read(PipeChild(replies={2: None})), Failure.IO)
        self.assertIs(self.read(PipeChild(exit_code=1)), Failure.IO_WITH_QUOTA)

    def test_missing_auth_readiness_cannot_authorize(self):
        self.assertIs(self.read(PipeChild(notifications=()), timeout=0.15), Failure.TIMEOUT_WITH_QUOTA)

    def test_preparation_does_not_consume_exchange_budget(self):
        child = PipeChild()
        preparation_elapsed = 0

        def spawn():
            nonlocal preparation_elapsed
            preparation_elapsed = 3
            return child

        with patch("codex_quota_guard.app_server.time") as clock:
            clock.monotonic.side_effect = lambda: time.monotonic() + preparation_elapsed
            snapshot = read_quota(spawn, BINDING, model="synthetic-model", reader_home=HOME,
                                  timeout=1, wall_clock=lambda: NOW + preparation_elapsed)
        self.assertIsInstance(snapshot, Snapshot)
        self.assertEqual(snapshot.sampled_at, NOW)
        self.assertTrue(child.stdout.closed and child.stdin.closed)

    def test_config_warning_cannot_authorize(self):
        notice = {"method": "configWarning", "params": {"summary": "synthetic"}}
        self.assertIs(self.read(PipeChild(notifications=(notice, READY))), Failure.INVALID)

    def test_good_reply_is_discarded_when_cleanup_cannot_reap(self):
        class NoReapChild(PipeChild):
            def wait(self, timeout):
                raise subprocess.TimeoutExpired("synthetic", timeout)

        child = NoReapChild()
        self.assertIs(self.read(child), Failure.CLEANUP)
        self.assertEqual(child.signals, ["terminate", "kill"])

    def test_deadline_and_cleanup_never_leave_the_mock_running(self):
        child = PipeChild(stalled=True, unresponsive=True)
        self.assertIs(self.read(child, timeout=0.05), Failure.TIMEOUT)
        self.assertEqual(child.signals, ["terminate", "kill"])

    def test_frame_total_byte_and_frame_count_caps(self):
        notice = {"method": "deprecationNotice", "params": {"summary": "synthetic"}}
        for data in (
            b"a" * (256 * 1024 + 1) + b"\n",
            frame(notice) * 40,
            frame(notice | {"params": {"summary": "x" * 230000}}) * 5,
        ):
            with self.subTest(length=len(data)):
                self.assertIs(self.read(PipeChild(replies={2: data})), Failure.OVERSIZED)
