import json
from pathlib import Path
import os
import subprocess
import sys
import tempfile
import time
import unittest
from concurrent.futures import ThreadPoolExecutor, TimeoutError as FutureTimeoutError
from dataclasses import replace
from threading import Event
from unittest.mock import patch

from codex_quota_guard._files import UnsafeStore, locked
from codex_quota_guard._record import Stamp, local_clock
from codex_quota_guard.decision import Observation, State
from codex_quota_guard.quota import Failure, normalize_quota
from codex_quota_guard.operator_status import format_status
from codex_quota_guard.state_store import Profile, StateStore
from tests.fixtures import BINDING, NOW, quota_result


PROFILE = Profile(BINDING.local_id, "binding-1", "runtime-1", BINDING.models)
MODEL = "synthetic-model"


class Clock:
    def __init__(self):
        self.stamp = Stamp("initial-boot", NOW, 50)

    def __call__(self):
        return self.stamp

    def advance(self, seconds):
        self.stamp = replace(self.stamp, wall=self.stamp.wall + seconds, elapsed=self.stamp.elapsed + seconds)


def worker(directory, mode):
    def provider(_):
        with (directory / "reads").open("a") as count:
            count.write("read\n")
        if mode == "crash":
            os._exit(91)
        time.sleep(0.10)
        return normalize_quota(quota_result(), BINDING, NOW)

    store = StateStore(directory, PROFILE, provider, clock=Clock())
    print(store.check("gpt-6.3-astra" if mode == "astra" else MODEL).decision.state.value)


class StoreTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.directory = Path(directory.name)
        self.clock = Clock()
        self.percent = (25, 40)
        self.read_count = 0

        def provider(_):
            self.read_count += 1
            sampled_at = self.clock().wall
            return normalize_quota(quota_result(*self.percent, sampled_at=sampled_at), BINDING, sampled_at)

        self.provider = provider
        self.store = self.new_store()
        self.store.initialize()

    def new_store(self, profile=PROFILE, provider=None, **options):
        return StateStore(self.directory, profile, provider or self.provider, clock=self.clock, **options)

    def disk(self):
        return json.loads((self.directory / "state.json").read_bytes())

    def test_operator_status_labels_stale_windows_and_historical_shadow_decision(self):
        self.percent = (85, 40)
        self.store.observe_shadow(MODEL, refresh=True)
        def display():
            return format_status({"installed": True, "shadow": True, "quota": self.store.status(shadow=True)})
        self.assertIn("85% utilizzato", display())
        self.assertIn("Ultima decisione simulata  checkpoint", display())
        self.assertIn("aggiornato", display())
        self.clock.advance(8)
        report = display()
        self.assertIn("85% utilizzato", report)
        self.assertIn("scaduto", report)
        self.assertIn("checkpoint (storica)", report)
        self.assertEqual(self.read_count, 1)

    def test_desktop_notices_are_deduplicated_in_shadow_and_rearm_on_a_higher_level(self):
        self.percent = (80, 40)
        self.store.observe_shadow(MODEL, refresh=True)
        self.assertIn("attenzione", self.store.claim_desktop_notice(MODEL))
        self.assertIsNone(self.new_store().claim_desktop_notice(MODEL))
        with patch.object(self.store, "reader", return_value=normalize_quota(
                quota_result(85, 40, sampled_at=NOW), BINDING, NOW)):
            self.store.observe_shadow(MODEL, refresh=True, force=True)
        self.assertIsNone(self.store.claim_desktop_notice("unknown-model"))
        self.assertIn("checkpoint", self.store.claim_desktop_notice(MODEL))
        self.assertIsNone(self.store.claim_desktop_notice(MODEL))
        self.assertEqual(self.store.status()["state"], "ready")

    def test_multiple_processes_share_one_refresh(self):
        children = [
            subprocess.Popen(
                [sys.executable, "-m", "tests.test_state_store", str(self.directory), mode],
                stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
            ) for mode in ("normal", "astra", "normal", "astra")
        ]
        try:
            for child in children:
                output, error = child.communicate(timeout=10)
                self.assertEqual((child.returncode, output.strip()), (0, "ready"), error)
        finally:
            for child in children:
                if child.poll() is None:
                    child.kill()
                child.communicate()
        self.assertEqual((self.directory / "reads").read_text().splitlines(), ["read"])

    def test_crashed_process_leaves_marker_and_needs_manual_reconciliation(self):
        child = subprocess.run(
            [sys.executable, "-m", "tests.test_state_store", str(self.directory), "crash"], timeout=10,
        )
        self.assertEqual(child.returncode, 91)
        self.assertTrue(self.disk()["pending"])
        self.assertIs(self.store.check(MODEL).decision.failure, Failure.ORPHANED_REFRESH)
        self.assertIs(self.store.recover(MODEL).decision.failure, Failure.ORPHANED_REFRESH)
        self.assertEqual(self.read_count, 0)
        self.assertTrue(self.store.recover(MODEL, reconcile=lambda: child.returncode == 91).decision.allows_operation)
        self.assertFalse(self.disk()["pending"])
        self.assertEqual(self.read_count, 1)

    def test_monitor_recovers_durable_marker_after_process_death(self):
        child = subprocess.run([sys.executable, "-m", "tests.test_state_store", str(self.directory), "crash"],
                               timeout=10)
        self.assertEqual(child.returncode, 91)
        self.assertTrue(self.disk()["pending"])
        self.assertIsNone(self.disk()["security_failure"])
        self.assertFalse(self.store.refresh(reconcile_orphan=lambda: False).decision.allows_operation)
        self.assertTrue(self.store.refresh(reconcile_orphan=lambda: child.returncode == 91).decision.allows_operation)
        self.assertEqual(self.read_count, 1)
        self.assertFalse(self.disk()["pending"])

    def _orphan(self):
        def interrupted(_):
            raise RuntimeError("synthetic interrupted reader")
        self.assertIs(self.new_store(provider=interrupted).refresh().decision.failure, Failure.ORPHANED_REFRESH)
        self.assertTrue(self.disk()["pending"])

    def test_monitor_recovers_only_after_verified_lease_and_fresh_sample(self):
        self.store.refresh()
        self._orphan()
        self.clock.advance(110)
        self.assertIs(self.store.refresh().decision.failure, Failure.ORPHANED_REFRESH)
        for probe in (lambda: False, lambda: 1):
            self.assertIs(self.store.refresh(reconcile_orphan=probe).decision.failure, Failure.ORPHANED_REFRESH)
        def unavailable():
            raise OSError("synthetic lease error")
        self.assertIs(self.store.refresh(reconcile_orphan=unavailable).decision.failure, Failure.ORPHANED_REFRESH)
        self.assertEqual(self.read_count, 1)
        self.assertFalse(self.store.check(MODEL).decision.allows_operation)
        self.percent = (0, 15)
        result = self.store.refresh(reconcile_orphan=lambda: True)
        self.assertTrue(result.decision.allows_operation)
        self.assertEqual(self.read_count, 2)
        status = self.store.status()
        self.assertEqual((status["state"], status["freshness"], status["security_failure"]), ("ready", "fresh", None))
        self.assertFalse(self.disk()["pending"])

    def test_monitor_retries_orphan_without_grace_and_preserves_quota_denial(self):
        self.store.refresh()
        self.store.configure_admission(grace_seconds=120)
        self._orphan()
        failure = self.new_store(provider=lambda _: Failure.TIMEOUT).refresh(reconcile_orphan=lambda: True)
        self.assertIs(failure.decision.failure, Failure.TIMEOUT)
        self.assertFalse(failure.decision.allows_operation)
        self.assertTrue(self.disk()["pending"])
        self.assertIsNone(self.disk()["cached"])
        self.assertEqual(self.disk()["security_failure"], "orphaned_refresh")
        self.percent = (95, 10)
        result = self.store.refresh(reconcile_orphan=lambda: True)
        self.assertIs(result.decision.state, State.SUSPENDED)
        self.assertFalse(result.decision.allows_operation)
        self.assertFalse(self.disk()["pending"])
        self.assertIsNone(self.disk()["security_failure"])
        self.assertIsNone(self.disk()["override"])
        self.percent = (0, 15)
        self.assertTrue(self.store.refresh().decision.allows_operation)

    def test_orphan_recovery_never_clears_another_security_failure(self):
        self._orphan()
        result = self.new_store(provider=lambda _: Failure.BINDING_MISMATCH).refresh(reconcile_orphan=lambda: True)
        self.assertFalse(result.decision.allows_operation)
        self.assertEqual(self.disk()["security_failure"], "binding_mismatch")
        self.assertFalse(self.store.refresh(reconcile_orphan=lambda: True).decision.allows_operation)
        # A further interruption cannot convert the earlier account security
        # hold into an automatically recoverable orphan.
        self._orphan()
        probes = []
        self.assertFalse(self.store.refresh(reconcile_orphan=lambda: probes.append(True) or True).decision.allows_operation)
        self.assertEqual(probes, [])
        self.assertEqual(self.disk()["security_failure"], "binding_mismatch")

    def test_orphan_recovery_never_reconciles_an_unverified_cleanup(self):
        self._orphan()
        result = self.new_store(provider=lambda _: Failure.CLEANUP).refresh(reconcile_orphan=lambda: True)
        self.assertFalse(result.decision.allows_operation)
        self.assertTrue(self.disk()["pending"])
        self.assertEqual(self.disk()["security_failure"], "cleanup_error")
        probes = []
        self.assertFalse(self.store.refresh(reconcile_orphan=lambda: probes.append(True) or True).decision.allows_operation)
        self.assertEqual(probes, [])

    def test_orphan_recovery_rejects_stale_sample_and_maintenance(self):
        self._orphan()
        self.clock.advance(110)
        stale = normalize_quota(quota_result(sampled_at=NOW), BINDING, NOW)
        result = self.new_store(provider=lambda _: stale).refresh(reconcile_orphan=lambda: True)
        self.assertFalse(result.decision.allows_operation)
        self.assertTrue(self.disk()["pending"])
        self.assertIsNone(self.disk()["cached"])
        record = self.disk()
        record["state"] = "maintenance"
        (self.directory / "state.json").write_text(json.dumps(record))
        probes = []
        self.assertFalse(self.store.refresh(reconcile_orphan=lambda: probes.append(True) or True).decision.allows_operation)
        self.assertEqual(probes, [])

    def test_cache_hit_skips_reader_and_publication_then_refreshes_at_deadline(self):
        self.assertTrue(self.store.check(MODEL).decision.allows_operation)
        inode = (self.directory / "state.json").stat().st_ino
        self.clock.advance(29)
        self.assertTrue(self.new_store().check(MODEL).decision.allows_operation)
        self.assertEqual((self.directory / "state.json").stat().st_ino, inode)
        self.assertEqual(self.read_count, 1)
        self.clock.advance(1)
        self.assertTrue(self.store.check(MODEL).decision.allows_operation)
        self.assertEqual(self.read_count, 2)

    def test_threshold_proximity_shortens_ttl(self):
        self.percent = (25, 76)
        self.assertTrue(self.store.check(MODEL).decision.allows_operation)
        self.assertEqual(self.disk()["cached"]["ttl"], 15)
        self.clock.advance(15)
        self.percent = (25, 86)
        self.assertIs(self.store.check(MODEL).decision.state, State.CHECKPOINT)
        self.assertEqual(self.disk()["cached"]["ttl"], 8)

    def test_longer_managed_read_budget_preserves_cache_age_limit(self):
        delay = 6

        def delayed(model):
            self.clock.advance(2)
            sample = self.provider(model)
            self.clock.advance(delay - 2)
            return sample

        self.percent = (85, 40)
        self.assertIs(self.new_store(provider=delayed, read_timeout=5).refresh(MODEL).decision.failure, Failure.TIMEOUT)
        managed = self.new_store(provider=delayed, read_timeout=9)
        self.assertIs(managed.refresh(MODEL).decision.observation, Observation.FRESH)
        self.clock.advance(2)
        self.assertEqual(managed.status()["freshness"], "stale")
        delay = 10
        self.assertIs(managed.refresh(MODEL).decision.failure, Failure.TIMEOUT)

    def test_earliest_known_reset_clips_ttl(self):
        def provider(_):
            self.read_count += 1
            now = self.clock().wall
            payload = quota_result(sampled_at=now)
            payload["rateLimitsByLimitId"]["codex"]["primary"]["resetsAt"] = now + 2
            return normalize_quota(payload, BINDING, now)
        store = self.new_store(provider=provider)
        self.assertTrue(store.check(MODEL).decision.allows_operation)
        self.clock.advance(2)
        self.assertTrue(store.check(MODEL).decision.allows_operation)
        self.assertEqual(self.read_count, 2)

    def test_reboot_and_clock_jump_each_invalidate_cache(self):
        self.store.check(MODEL)
        self.clock.stamp = Stamp("new-boot", NOW + 1, 1)
        self.assertTrue(self.store.check(MODEL).decision.allows_operation)
        self.clock.stamp = Stamp("new-boot", NOW + 500, 2)
        self.assertTrue(self.store.check(MODEL).decision.allows_operation)
        self.assertEqual(self.read_count, 3)

    def test_lock_timeout_fails_closed_without_a_reader(self):
        peer = self.new_store(lock_timeout=0.03)
        with locked(self.directory, 1):
            start = time.monotonic()
            outcome = peer.check(MODEL)
            self.assertLess(time.monotonic() - start, 1)
            self.assertIs(outcome.decision.failure, Failure.STORE_BUSY)
        self.assertEqual(self.read_count, 0)

    def test_missing_corrupted_or_mismatched_state_is_not_reinitialized(self):
        state = self.directory / "state.json"
        state.write_bytes(b'{"version":1,"version":1}')
        self.assertIs(self.store.check(MODEL).decision.failure, Failure.UNSAFE_STATE)
        self.assertEqual(state.read_bytes(), b'{"version":1,"version":1}')
        state.unlink()
        self.assertIs(self.store.check(MODEL).decision.failure, Failure.UNSAFE_STATE)
        self.assertEqual(self.read_count, 0)

    def test_binding_and_provenance_generation_change_denies_existing_cache(self):
        self.store.check(MODEL)
        for profile in (replace(PROFILE, binding_generation="binding-2"), replace(PROFILE, provenance_generation="runtime-2")):
            with self.subTest(profile=profile):
                self.assertIs(self.new_store(profile).check(MODEL).decision.failure, Failure.UNSAFE_STATE)
        self.assertEqual(self.read_count, 1)

    def test_state_directory_and_file_permissions_are_enforced(self):
        self.directory.chmod(0o755)
        self.assertIs(self.store.check(MODEL).decision.failure, Failure.UNSAFE_STATE)
        self.directory.chmod(0o700)
        (self.directory / "state.json").chmod(0o644)
        self.assertIs(self.store.check(MODEL).decision.failure, Failure.UNSAFE_STATE)
        self.assertEqual(self.read_count, 0)

    def test_symlinks_hardlinks_and_replaced_lock_fail_closed(self):
        state = self.directory / "state.json"
        target = self.directory / "saved-state"
        state.rename(target)
        state.symlink_to(target)
        self.assertIs(self.store.check(MODEL).decision.failure, Failure.UNSAFE_STATE)
        state.unlink()
        os.link(target, state)
        self.assertIs(self.store.check(MODEL).decision.failure, Failure.UNSAFE_STATE)
        target.unlink()
        lock = self.directory / "profile.lock"
        lock.rename(self.directory / "old-lock")
        lock.touch(mode=0o600)
        self.assertIs(self.store.check(MODEL).decision.failure, Failure.UNSAFE_STATE)

    def test_publish_failure_leaves_the_previous_pending_record_complete(self):
        native_replace = os.replace

        def fail_final(source, destination, **kwargs):
            if self.read_count:
                raise OSError("synthetic publication error")
            return native_replace(source, destination, **kwargs)

        with patch("codex_quota_guard._files.os.replace", side_effect=fail_final):
            self.assertIs(self.store.check(MODEL).decision.failure, Failure.UNSAFE_STATE)
        self.assertTrue(self.disk()["pending"])
        self.assertFalse(list(self.directory.glob(".state-*.tmp")))
        self.assertIs(self.store.check(MODEL).decision.failure, Failure.ORPHANED_REFRESH)

    def test_stranded_staging_slot_cannot_authorize_or_accumulate(self):
        staged = self.directory / ".state-0123456789abcdef01234567.tmp"
        staged.touch(mode=0o600)
        staged.write_text("partial state")
        self.assertTrue(self.store.check(MODEL).decision.allows_operation)
        self.assertFalse(staged.exists())
        self.assertEqual(self.read_count, 1)

    def test_staging_slot_symlink_is_rejected_without_touching_target(self):
        target = self.directory / "fixture-target"
        target.write_text("untouched")
        (self.directory / ".state-0123456789abcdef01234567.tmp").symlink_to(target)
        self.assertIs(self.store.check(MODEL).decision.failure, Failure.UNSAFE_STATE)
        self.assertEqual(self.read_count, 0)
        self.assertEqual(target.read_text(), "untouched")

    def test_wall_jump_during_refresh_never_authorizes(self):
        def jump(model):
            reading = self.provider(model)
            self.clock.stamp = replace(self.clock.stamp, wall=NOW + 20)
            return reading
        decision = self.new_store(provider=jump).check(MODEL).decision
        self.assertIs(decision.state, State.HELD)
        self.assertIs(decision.failure, Failure.INVALID)

    def test_local_linux_clock_stamps_are_ordered(self):
        start = local_clock()
        self.assertTrue(local_clock().follows(start))

    def test_cleanup_error_requires_reconciliation_even_with_a_reader_result(self):
        store = self.new_store(provider=lambda _: Failure.CLEANUP)
        self.assertIs(store.check(MODEL).decision.failure, Failure.CLEANUP)
        self.assertTrue(self.disk()["pending"])
        self.assertIs(self.store.check(MODEL).decision.failure, Failure.ORPHANED_REFRESH)

    def test_suspension_survives_reboot_until_fresh_available_quota(self):
        self.percent = (15, 95)
        self.assertIs(self.store.check(MODEL).decision.state, State.SUSPENDED)
        checkpoint = self.disk()["checkpoint"]
        self.assertEqual(checkpoint["windows"][0][:2], [10080, 95])
        child = subprocess.run(
            [sys.executable, "-m", "tests.test_state_store", str(self.directory), "normal"],
            timeout=10, capture_output=True, text=True, check=True,
        )
        self.assertEqual(child.stdout.strip(), "suspended")
        self.assertFalse((self.directory / "reads").exists())
        self.clock.stamp = Stamp("new-boot", NOW + 5000, 5)
        self.percent = (7, 5)
        peer = self.new_store()
        self.assertFalse(peer.check(MODEL, refresh=False).decision.allows_operation)
        self.assertEqual(self.disk()["checkpoint"], checkpoint)
        self.assertEqual(self.read_count, 1)
        expired = normalize_quota(quota_result(), BINDING, NOW)
        decision = self.new_store(provider=lambda _: expired).recover(MODEL).decision
        self.assertIs(decision.state, State.SUSPENDED)
        self.assertIs(decision.observation, Observation.INVALID)
        self.assertTrue(peer.check(MODEL).decision.allows_operation)
        self.assertEqual(self.disk()["checkpoint"], checkpoint)
        self.assertTrue(peer.recover(MODEL).decision.allows_operation)
        self.assertTrue(self.new_store().check(MODEL).decision.allows_operation)

    def test_transient_failures_preserve_origin_then_recover_automatically(self):
        self.assertIs(self.new_store(provider=lambda _: Failure.TIMEOUT).check(MODEL).decision.state, State.HELD)
        self.assertIs(self.new_store(provider=lambda _: Failure.IO).refresh(MODEL).decision.state, State.HELD)
        self.assertEqual(self.store.status()["failure"], "timeout")
        self.assertIsNone(self.store.status()["security_failure"])
        self.percent = (0, 35)
        self.assertTrue(self.store.refresh(MODEL).decision.allows_operation)
        self.assertTrue(self.store.check(MODEL).decision.allows_operation)
        self.assertTrue(self.store.recover(MODEL).decision.allows_operation)
        self.assertTrue(self.new_store().recover(MODEL).decision.allows_operation)
        self.assertEqual(self.read_count, 1)
        self.assertIsNone(self.store.status()["failure"])

    def test_model_switches_and_qualification_share_the_account_cache(self):
        astra, future = "gpt-6.3-astra", "gpt-future-synthetic"
        self.assertTrue(self.store.check(MODEL).decision.allows_operation)
        self.assertTrue(self.new_store().check(astra).decision.allows_operation)
        self.assertIs(self.store.check(future).decision.failure, Failure.MODEL_INCOMPATIBLE)
        self.store.configure_admission(confirm_model=future)
        self.assertTrue(self.new_store().check(future).decision.allows_operation)
        self.assertTrue(self.store.check(MODEL).decision.allows_operation)
        self.assertEqual(self.read_count, 1)

        # A new separate model quota invalidates only the affected model
        # admission. The account monitor and existing shared model still work.
        def separate(_):
            now = self.clock().wall
            payload = quota_result(sampled_at=now)
            payload["rateLimitsByLimitId"]["separate"] = {
                "limitId": "separate", "limitName": astra, "normalModelSlug": astra,
            }
            return normalize_quota(payload, BINDING, now)
        peer = self.new_store(provider=separate)
        self.assertTrue(peer.refresh(astra).decision.allows_operation)
        self.assertIs(peer.check(astra).decision.failure, Failure.MODEL_INCOMPATIBLE)
        self.assertIs(peer.check(future).decision.failure, Failure.MODEL_INCOMPATIBLE)
        self.assertTrue(peer.check(MODEL).decision.allows_operation)
        with self.assertRaises(UnsafeStore):
            peer.configure_admission(confirm_model="another-future")
        self.assertEqual(peer.status()["state"], "ready")
        peer.configure_admission(revoke_model=future)
        self.store.refresh()
        self.assertIs(self.store.check(future).decision.failure, Failure.MODEL_INCOMPATIBLE)

    def test_astra_with_identified_unrelated_meter_but_not_ambiguous_meter(self):
        astra = "gpt-6.3-astra"
        for metadata, allowed in (({"limitName": "reserve", "normalModelSlug": "gpt-luna"}, True),
                                  ({}, False)):
            with self.subTest(metadata=metadata):
                now = self.clock().wall
                quota = quota_result(sampled_at=now)
                quota["rateLimitsByLimitId"]["reserve"] = {"limitId": "reserve"} | metadata
                peer = self.new_store(provider=lambda _: normalize_quota(quota, BINDING, now))
                self.assertTrue(peer.refresh().decision.allows_operation)
                self.assertEqual(peer.check(astra).decision.allows_operation, allowed)

    def test_grace_is_opt_in_bounded_and_retries_without_reading_every_hook(self):
        self.store.refresh()
        self.store.configure_admission(grace_seconds=60)
        self.clock.advance(30)
        failed_reads = []

        def timeout(model):
            self.assertIsNone(model)
            failed_reads.append(1)
            return Failure.TIMEOUT

        peer = self.new_store(provider=timeout)
        outcome = peer.check("gpt-6.3-astra")
        self.assertTrue(outcome.decision.allows_operation)
        self.assertIs(outcome.decision.observation, Observation.GRACE)
        self.assertIs(outcome.decision.failure, Failure.TIMEOUT)
        self.assertEqual(peer.status()["freshness"], "grace")
        self.assertIsNone(peer.status()["block_reason"])
        self.assertIn("tolleranza temporanea", format_status({"quota": peer.status()}))
        self.assertTrue(peer.check(MODEL, refresh=False).decision.allows_operation)
        self.assertTrue(peer.check(MODEL).decision.allows_operation)
        self.assertEqual(len(failed_reads), 1)
        self.clock.advance(5)
        self.assertTrue(peer.check(MODEL).decision.allows_operation)
        self.assertEqual(len(failed_reads), 2)
        self.clock.advance(55)
        self.assertEqual(peer.status()["state"], "held")
        self.assertFalse(peer.check(MODEL).decision.allows_operation)
        self.assertTrue(self.store.check(MODEL).decision.allows_operation)
        self.assertIsNone(self.store.status()["failure"])

    def test_grace_never_allows_unsafe_or_exhausted_observations(self):
        self.store.configure_admission(grace_seconds=60)
        for failure in (Failure.BINDING_MISMATCH, Failure.CLEANUP, Failure.INVALID,
                        Failure.AUTH_UNAVAILABLE, Failure.SUPERSEDED, Failure.TIMEOUT_WITH_QUOTA,
                        Failure.IO_WITH_QUOTA, Failure.RPC_ERROR):
            with self.subTest(failure=failure):
                self.assertTrue(self.store.recover(MODEL, reconcile=lambda: True).decision.allows_operation)
                self.store.refresh()
                peer = self.new_store(provider=lambda _: failure)
                self.assertFalse(peer.refresh().decision.allows_operation)
                self.assertNotEqual(peer.status()["freshness"], "grace")
        self.assertTrue(self.store.recover(MODEL, reconcile=lambda: True).decision.allows_operation)
        self.percent = (71, 40)
        self.store.refresh()
        peer = self.new_store(provider=lambda _: Failure.TIMEOUT)
        self.assertFalse(peer.refresh().decision.allows_operation)
        self.percent = (25, 40)
        self.store.refresh()
        self.clock.advance(30)
        self.assertTrue(peer.check(MODEL).decision.allows_operation)
        self.percent = (95, 40)
        self.clock.advance(5)
        self.assertIs(self.store.check(MODEL).decision.state, State.SUSPENDED)
        self.assertFalse(peer.refresh().decision.allows_operation)
        self.assertEqual(peer.status()["block_reason"], "threshold")

    def test_grace_ends_at_reset_or_clock_change_and_default_is_closed(self):
        self.store.refresh()
        timeout = self.new_store(provider=lambda _: Failure.TIMEOUT)
        self.assertTrue(timeout.refresh().decision.allows_operation)
        self.clock.advance(30)
        self.assertFalse(timeout.refresh().decision.allows_operation)
        self.store.refresh()
        self.store.configure_admission(grace_seconds=120)
        self.clock.advance(100)
        self.assertFalse(timeout.refresh().decision.allows_operation)
        self.store.refresh()
        self.clock.stamp = Stamp("reboot", self.clock().wall + 1, 1)
        self.assertFalse(timeout.refresh().decision.allows_operation)
        with self.assertRaises(ValueError):
            self.store.configure_admission(grace_seconds=121)
        self.assertEqual(self.store.status()["grace_seconds"], 120)

    def test_corrupt_admission_file_and_symlink_fail_closed(self):
        self.store.refresh()
        self.store.configure_admission(grace_seconds=60)
        policy = self.directory / "admission.json"
        policy.write_text('{"grace_seconds":60}')
        self.assertIs(self.store.check(MODEL).decision.failure, Failure.UNSAFE_STATE)
        policy.unlink()
        policy.symlink_to(self.directory / "state.json")
        self.assertIs(self.store.check(MODEL).decision.failure, Failure.UNSAFE_STATE)

    def test_concurrent_monitor_timeout_and_model_switch_use_the_same_grace_sample(self):
        self.store.refresh()
        self.store.configure_admission(grace_seconds=60)
        self.clock.advance(30)
        entered, release = Event(), Event()
        reads = []

        def delayed_timeout(_):
            reads.append(1)
            entered.set()
            if not release.wait(5):
                raise RuntimeError("Test reader was not released")
            return Failure.TIMEOUT

        with ThreadPoolExecutor(max_workers=2) as pool:
            monitor = pool.submit(self.new_store(provider=delayed_timeout).refresh)
            try:
                self.assertTrue(entered.wait(2))
                hook = pool.submit(self.new_store(provider=delayed_timeout).check, "gpt-6.3-astra")
                with self.assertRaises(FutureTimeoutError):
                    hook.result(timeout=0.05)
            finally:
                release.set()
            self.assertIs(monitor.result(timeout=5).decision.observation, Observation.GRACE)
            self.assertIs(hook.result(timeout=5).decision.observation, Observation.GRACE)
        self.assertEqual(reads, [1])
        self.clock.advance(5)
        self.assertIs(self.store.check(MODEL).decision.observation, Observation.FRESH)

    def test_security_hold_survives_successful_background_read_and_other_failures(self):
        self.new_store(provider=lambda _: Failure.TIMEOUT).refresh(MODEL)
        self.new_store(provider=lambda _: Failure.BINDING_MISMATCH).refresh(MODEL)
        self.new_store(provider=lambda _: Failure.IO).refresh(MODEL)
        self.percent = (0, 35)
        self.assertFalse(self.store.refresh(MODEL).decision.allows_operation)
        self.assertFalse(self.store.check(MODEL).decision.allows_operation)
        status = self.store.status()
        self.assertEqual((status["state"], status["freshness"], status["failure"], status["security_failure"]),
                         ("held", "fresh", "timeout", "binding_mismatch"))
        self.assertFalse(self.new_store(provider=lambda _: Failure.TIMEOUT).recover(MODEL).decision.allows_operation)
        self.assertTrue(self.store.recover(MODEL).decision.allows_operation)
        self.assertIsNone(self.store.status()["security_failure"])

    def test_legacy_held_with_fresh_low_sample_and_lost_failure_recovers(self):
        self.percent = (0, 35)
        self.store.refresh(MODEL)
        data = self.disk()
        data.update(version=3, state="held", failure=None)
        del data["security_failure"]
        del data["failed_at"]
        for field in ("single_meter", "separate_ids", "identified_meters"):
            del data["cached"][field]
        (self.directory / "state.json").write_text(json.dumps(data))
        self.assertTrue(self.store.check(MODEL).decision.allows_operation)
        self.assertTrue(self.store.recover(MODEL).decision.allows_operation)
        self.assertEqual(self.read_count, 1)

    def test_monitor_hook_and_resume_contention_preserves_single_valid_read(self):
        self.new_store(provider=lambda _: Failure.TIMEOUT).refresh(MODEL)
        entered, release = Event(), Event()
        self.percent = (0, 35)

        def delayed(model):
            entered.set()
            if not release.wait(5):
                raise RuntimeError("Test reader was not released")
            return self.provider(model)

        with ThreadPoolExecutor(max_workers=3) as pool:
            monitor = pool.submit(self.new_store(provider=delayed).refresh, MODEL)
            try:
                self.assertTrue(entered.wait(2))
                hook = self.new_store(lock_timeout=0.01).check(MODEL)
                self.assertIs(hook.decision.failure, Failure.STORE_BUSY)
                recovery = pool.submit(self.new_store(lock_timeout=0.01).recover, MODEL)
                with self.assertRaises(FutureTimeoutError):
                    recovery.result(timeout=0.08)
            finally:
                release.set()
            self.assertTrue(monitor.result(timeout=5).decision.allows_operation)
            self.assertTrue(recovery.result(timeout=5).decision.allows_operation)
        self.assertTrue(self.store.check(MODEL).decision.allows_operation)
        self.assertEqual(self.read_count, 1)
        self.assertIsNone(self.store.status()["failure"])

    def test_ordinary_usage_denial_preserves_reason_without_a_threshold_crossing(self):
        def provider(_):
            result = quota_result()
            result["ordinaryUsageAllowed"] = False
            return normalize_quota(result, BINDING, NOW)

        self.assertIs(self.new_store(provider=provider).check(MODEL).decision.state, State.SUSPENDED)
        checkpoint = self.disk()["checkpoint"]
        self.assertEqual(checkpoint["windows"], [])
        self.assertTrue(checkpoint["ordinary_usage_blocked"])
        self.assertEqual(checkpoint["reason"], "ordinary_usage")

    def test_legacy_record_preserves_latch_claims_and_unknown_checkpoint_metadata(self):
        self.percent = (91, 40)
        self.assertIs(self.store.check(MODEL, stop_turn="unknown").decision.state, State.SUSPENDED)
        state = self.disk()
        state["version"] = 1
        state.pop("override")
        state.pop("failure")
        state.pop("security_failure")
        state.pop("failed_at")
        for field in ("single_meter", "separate_ids", "identified_meters"):
            del state["cached"][field]
        for field in ("guard_version", "sampled_at", "response", "reason"):
            del state["checkpoint"][field]
        (self.directory / "state.json").write_text(json.dumps(state))
        self.assertIs(self.new_store().check(MODEL, stop_turn="unknown").decision.state, State.SUSPENDED)
        self.assertEqual(self.disk()["version"], 1)
        self.assertIs(self.new_store().check(MODEL, stop_turn="1" * 64).decision.state, State.SUSPENDED)
        self.assertEqual(self.disk()["version"], 5)
        self.assertEqual(self.disk()["stop_turns"], ["unknown", "1" * 64])
        self.assertIsNone(self.disk()["checkpoint"]["guard_version"])
        self.assertIsNone(self.disk()["checkpoint"]["sampled_at"])
        self.assertIsNone(self.disk()["checkpoint"]["response"])
        self.assertEqual(self.read_count, 1)

    def test_incomplete_or_conflicting_checkpoint_metadata_fails_closed(self):
        self.percent = (85, 20)
        self.assertTrue(self.store.check(MODEL).decision.allows_operation)
        original = self.disk()
        path = self.directory / "state.json"
        for changes in ({"sampled_at": None}, {"sampled_at": NOW + 1}, {"reason": "ordinary_usage"},
                        {"response": "interrupted"}):
            with self.subTest(changes=changes):
                path.write_text(json.dumps(original | {"checkpoint": original["checkpoint"] | changes}))
                self.assertIs(self.new_store().check(MODEL).decision.failure, Failure.UNSAFE_STATE)
        self.assertEqual(self.read_count, 1)


if __name__ == "__main__":
    worker(Path(sys.argv[1]), sys.argv[2])
