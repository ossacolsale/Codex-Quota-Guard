from contextlib import redirect_stderr, redirect_stdout
import hashlib
import io
import json
import os
from pathlib import Path
import shutil
import stat
import subprocess
import sys
import tempfile
import time
import unittest
from unittest.mock import patch
from zipfile import ZipFile

from codex_quota_guard.__main__ import main
from codex_quota_guard._deployment_files import _publish_new
from codex_quota_guard._files import BusyStore, LockedFiles, UnsafeStore, locked
from codex_quota_guard.app_server import RuntimeVersion, _cleanup
from codex_quota_guard.deployment import Deployment, production_store
from codex_quota_guard.hooks import HookEvent, HooksDisabled, hook_entry
from codex_quota_guard.launcher import (
    ReaderProfile, Release, _QUALIFICATION_NATIVE, _QUALIFICATION_PREFIX, _QUALIFICATION_READER_CONFIG,
    _QUALIFICATION_VSIX, _READER_CONFIG, _spawn_reader, signed_vsix_inventory,
)
from codex_quota_guard.management import (
    ManagedDeployment, Rehearsal, _HOOK_FILE, _digest, _hook_entries, _json_bytes, _managed_entries,
    _native_hook_identity, preview_deployment,
)
from codex_quota_guard.quota import Failure, PairedBinding, Snapshot, Window, WindowReading
from experiments.phase5 import qualify_identity
from experiments.phase5.install_linux import install as install_linux
from experiments.phase5.install_plan import existing_installation
from experiments.phase5.install_terminal import update as update_terminal
from experiments.phase5.upgrade_shadow import OLD_CONFIG, PENDING, Target, launcher_bytes, upgrade
from tests.fixtures import BINDING, account_result, quota_result
from tests.test_app_server import PipeChild, READY, REMOTE_DISABLED


def private(path, data):
    path.write_bytes(data)
    path.chmod(0o600)


def native_document(path, data):
    private(path, json.dumps(data).encode())


class ManagementTests(unittest.TestCase):
    def setUp(self):
        self.rehearsal = Rehearsal.create()
        self.addCleanup(shutil.rmtree, self.rehearsal.path)
        self.hooks = self.rehearsal.editor / "hooks.json"

    def install(self):
        preview = self.rehearsal.setup()
        self.assertFalse(self.hooks.exists())
        return self.rehearsal.setup(preview["approval"])

    def test_native_hashes_match_pinned_hooks_list(self):
        # Captured via hooks/list in an isolated unauthenticated 0.176.0-alpha.10 profile.
        expected = {
            "PreToolUse": "b624948213939772d0a99561c7b910fc65651ac8ac241de80692b13854878e50",
            "PermissionRequest": "ba474a3b67849dc0ff0be350f933521b67eb90bc598cc569f2dd1652b092fcd9",
            "PostToolUse": "3601b4f439fc8a82271aa8d2a434ab3f99964cfc21bcbe5dc478403af1f3964b",
            "PreCompact": "fe374f16bc6bb459e63769c463594d3321ff557c0a8c8d37347d0ad194a04f46",
            "PostCompact": "86d21a548940c3ab07cc8093d6f2a6a45f10c8166ab29f4b528eb375bd0ce7c0",
            "SessionStart": "c2f6c37478e12cd99aa31da4185d5fe8d088bc5ddb35483a877f91cd90108420",
            "UserPromptSubmit": "dcd92ebd744faf1b329e6d553ba51c17770999dedac3590ff1c672943b620043",
            "SubagentStart": "24f7863dc5e8fdb64bfd6547e3bf0648200beca569f05b105efc701c3cc48388",
            "SubagentStop": "c19cbc831b406520348f1183d642bcb7df6657d351c6c200c8a1c7be36c660b2",
            "Stop": "ac30b9863ed05a96163b6581a0a52bab0a0815c30e7c719f36fd23727fb20fc2",
        }
        groups = _hook_entries("/usr/bin/true", extended=True, timeout=20)
        self.assertEqual({event: _native_hook_identity(event, group)[1] for event, group in groups.items()},
                         {event: "sha256:" + digest for event, digest in expected.items()})

    def test_preview_install_disable_and_uninstall_preserve_unrelated_files(self):
        original = {"hooks": {"Stop": [{"hooks": [{"type": "command", "command": "/synthetic/unrelated"}]}]}}
        native_document(self.hooks, original)
        unrelated = self.rehearsal.editor / "config.toml"
        private(unrelated, b"[hooks.state]\nunknown = true\n")
        with self.assertRaises(UnsafeStore):
            self.rehearsal.setup()
        private(unrelated, b'approval_policy = "never"\n')
        native_trust = self.rehearsal.editor / "other-user-data"
        private(native_trust, b"preserve")
        preview = self.rehearsal.setup()
        self.assertFalse(preview["armed"])
        self.assertEqual(preview["native_trust"], "untouched")
        self.assertEqual(json.loads(self.hooks.read_bytes()), original)
        self.assertTrue(self.rehearsal.setup(preview["approval"])["installed"])
        self.assertTrue(self.rehearsal.status()["installed"])
        self.assertEqual(stat.S_IMODE(self.hooks.stat().st_mode), 0o600)
        installed = json.loads(self.hooks.read_bytes())
        self.assertEqual(installed["hooks"]["Stop"][0], original["hooks"]["Stop"][0])
        self.assertEqual(len(preview["declarations"]), 4)
        self.assertFalse(self.rehearsal.disable()["installed"])
        self.assertEqual(json.loads(self.hooks.read_bytes()), original)
        self.assertEqual(native_trust.read_bytes(), b"preserve")
        self.assertEqual(unrelated.read_bytes(), b'approval_policy = "never"\n')
        self.assertTrue(self.rehearsal.disable(uninstall=True)["uninstalled"])
        self.assertEqual(json.loads(self.hooks.read_bytes()), original)
        self.assertFalse((self.rehearsal.path / _HOOK_FILE).exists())
        self.assertFalse((self.rehearsal.quota / "state.json").exists())
        self.assertEqual(self.rehearsal.status()["deployment"], "uninstalled")

    def test_approval_is_invalidated_by_each_preview_input(self):
        preview = self.rehearsal.setup()
        native_document(self.hooks, {"hooks": {}})
        with self.assertRaisesRegex(UnsafeStore, "Preview changed"):
            self.rehearsal.setup(preview["approval"])
        preview = self.rehearsal.setup()
        private(self.rehearsal.editor / "config.toml", b"[analytics]\nenabled = false\n")
        with self.assertRaisesRegex(UnsafeStore, "Preview changed"):
            self.rehearsal.setup(preview["approval"])

    def test_removal_preserves_other_events_and_refuses_reindex(self):
        self.install()
        document = json.loads(self.hooks.read_bytes())
        other = {"hooks": [{"type": "command", "command": "/synthetic/unrelated"}]}
        document["hooks"]["Stop"].append(other)
        native_document(self.hooks, document)
        before = self.hooks.read_bytes()
        with self.assertRaisesRegex(UnsafeStore, "reindex"):
            self.rehearsal.disable()
        self.assertEqual(self.hooks.read_bytes(), before)
        document["hooks"]["Stop"].pop()
        document["hooks"]["SessionStart"] = [other]
        native_document(self.hooks, document)
        self.rehearsal.disable()
        self.assertEqual(json.loads(self.hooks.read_bytes()), {"hooks": {"SessionStart": [other]}})

    def test_failed_publication_restores_old_configuration_and_can_be_retried(self):
        original = b'{"hooks":{}}\n'
        private(self.hooks, original)
        preview = self.rehearsal.setup()
        from codex_quota_guard.management import write_private

        def fail_after_publish(fd, name, prior, data, verify):
            write_private(fd, name, prior, data, verify)
            if name == "hooks.json" and data != original:
                raise OSError("synthetic post-publication error")

        with patch("codex_quota_guard.management.write_private", side_effect=fail_after_publish):
            with self.assertRaises(OSError):
                self.rehearsal.setup(preview["approval"])
        self.assertEqual(self.hooks.read_bytes(), original)
        self.assertTrue(self.rehearsal.setup(self.rehearsal.setup()["approval"])["installed"])

    def test_conflict_after_receipt_does_not_restore_over_new_content(self):
        from codex_quota_guard.management import write_private

        preview = self.rehearsal.setup()
        new_content = b'{"hooks":{"PreCompact":[]}}\n'

        def interleave(fd, name, prior, data, verify):
            if name == "hooks.json":
                private(self.hooks, new_content)
            write_private(fd, name, prior, data, verify)

        with patch("codex_quota_guard.management.write_private", side_effect=interleave):
            with self.assertRaises(UnsafeStore):
                self.rehearsal.setup(preview["approval"])
        self.assertEqual(self.hooks.read_bytes(), new_content)
        self.assertEqual(self.rehearsal.status()["configuration"], "changed_or_pending")
        with self.assertRaises(UnsafeStore):
            self.rehearsal.disable()
        self.assertEqual(self.hooks.read_bytes(), new_content)

    def test_intervening_create_at_publication_is_preserved(self):
        approval = self.rehearsal.setup()["approval"]
        concurrent = b'{"hooks":{"PreCompact":[]}}\n'

        def intervene(directory, staged, target):
            if target == "hooks.json":
                private(self.hooks, concurrent)
            _publish_new(directory, staged, target)

        with patch("codex_quota_guard._deployment_files._publish_new", side_effect=intervene):
            with self.assertRaises(FileExistsError):
                self.rehearsal.setup(approval)
        self.assertEqual(self.hooks.read_bytes(), concurrent)
        self.assertEqual(self.rehearsal.status()["configuration"], "changed_or_pending")

    def test_interrupted_removal_can_finalize_from_receipt(self):
        self.install()
        from codex_quota_guard.management import write_private

        def fail_after_remove(fd, name, prior, data, verify):
            write_private(fd, name, prior, data, verify)
            if name == "hooks.json" and data is None:
                raise OSError("synthetic post-unlink failure")

        with patch("codex_quota_guard.management.write_private", side_effect=fail_after_remove):
            with self.assertRaises(OSError):
                self.rehearsal.disable()
        self.assertFalse(self.hooks.exists())
        self.assertFalse(Rehearsal(self.rehearsal.path).disable()["installed"])
        self.assertNotIn("configuration", self.rehearsal.status())

    def test_no_writes_through_symlink_or_replaced_editor_directory(self):
        target = self.rehearsal.path / "protected"
        private(target, b"keep")
        self.hooks.symlink_to(target)
        with self.assertRaises(OSError):
            self.rehearsal.setup()
        self.assertEqual(target.read_bytes(), b"keep")
        self.rehearsal.editor.rename(self.rehearsal.path / "previous-editor")
        self.rehearsal.editor.mkdir(mode=0o700)
        with self.assertRaisesRegex(UnsafeStore, "replaced directory"):
            self.rehearsal.setup()

    def test_duplicate_keys_and_invalid_native_group_shape_rejected(self):
        for raw in (b'{"hooks":{},"hooks":{}}', b'{"hooks":{"Stop":[false]}}'):
            with self.subTest(raw=raw):
                private(self.hooks, raw)
                with self.assertRaises((ValueError, UnsafeStore)):
                    self.rehearsal.setup()

    def test_threshold_change_and_explicit_recovery_preserve_latch(self):
        self.rehearsal.operate("thresholds", window="weekly", values=(55, 60, 65))
        result = self.rehearsal.operate("refresh", sample=(5, 65))
        self.assertFalse(result["synthetic_allows_operation"])
        self.assertEqual(result["state"], "suspended")
        self.assertEqual(self.rehearsal.status()["quota"]["windows"]["weekly"]["used_percent"], 65)
        self.rehearsal.operate("thresholds", window="five_hour", values=(70, 75, 80))
        changed = Rehearsal(self.rehearsal.path).status()
        self.assertEqual(changed["quota"]["state"], "suspended")
        self.assertIsNone(changed["quota"]["windows"])
        self.assertTrue(self.rehearsal.operate("refresh", sample=(4, 5))["synthetic_allows_operation"])
        self.assertTrue(self.rehearsal.operate("resume", sample=(4, 5))["synthetic_allows_operation"])
        self.assertFalse(self.rehearsal.status()["armed"])
        self.assertNotIn(b"cqg-synthetic-account", (self.rehearsal.control / "state.json").read_bytes())

    def test_interrupted_threshold_journal_replays_without_clearing_latch(self):
        self.rehearsal.operate("refresh", sample=(95, 10))
        publish = LockedFiles.publish

        def fail_after_migration(files, data):
            if files.path == self.rehearsal.control and data.get("next_thresholds") is None:
                raise OSError("synthetic registry write failure")
            publish(files, data)

        with patch.object(LockedFiles, "publish", fail_after_migration):
            with self.assertRaises(OSError):
                self.rehearsal.operate("thresholds", window="five_hour", values=(60, 65, 70))
        reopened = Rehearsal(self.rehearsal.path)
        self.assertTrue(reopened.status()["threshold_update_pending"])
        self.assertTrue(reopened.operate("refresh", sample=(1, 2))["synthetic_allows_operation"])
        self.assertEqual(reopened.status()["thresholds"]["five_hour"]["suspension"], 70)
        self.assertTrue(reopened.operate("resume", sample=(1, 2))["synthetic_allows_operation"])

    def test_staged_hook_is_unarmed_and_update_invalidates_approval(self):
        self.install()
        artifact = self.rehearsal.path / _HOOK_FILE
        output = subprocess.run(
            [sys.executable, "-I", "-S", str(artifact), "PreToolUse"],
            input=b"{}", capture_output=True, timeout=3, check=True,
        )
        self.assertEqual(json.loads(output.stdout)["hookSpecificOutput"]["permissionDecision"], "deny")
        private(artifact, b"updated fixture")
        self.assertEqual(self.rehearsal.status()["deployment"], "reapproval_required")
        with self.assertRaises(UnsafeStore):
            self.rehearsal.operate("refresh", sample=(1, 2))
        with self.assertRaisesRegex(UnsafeStore, "Staged hook changed"):
            self.rehearsal.disable(uninstall=True)
        self.assertFalse(self.hooks.exists())
        self.assertEqual(artifact.read_bytes(), b"updated fixture")

    def test_cli_uses_only_disposable_directory_for_apply_and_management(self):
        output = io.StringIO()
        with redirect_stdout(output):
            self.assertEqual(main(["setup"]), 0)
        self.assertEqual(json.loads(output.getvalue())["production_installation"], "blocked")
        output = io.StringIO()
        with redirect_stdout(output):
            self.assertEqual(main(["--directory", str(self.rehearsal.path), "setup"]), 0)
        preview = json.loads(output.getvalue())
        output = io.StringIO()
        with redirect_stdout(output):
            self.assertEqual(main(["--directory", str(self.rehearsal.path), "setup", "--approve", preview["approval"]]), 0)
        self.assertTrue(json.loads(output.getvalue())["installed"])
        with redirect_stderr(io.StringIO()):
            self.assertEqual(main(["--directory", str(self.rehearsal.editor), "disable"]), 1)


class LauncherTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.reader = self.root / "reader"
        self.editor = self.root / "editor"
        self.home = self.root / "home"
        for directory in (self.reader, self.editor, self.home):
            directory.mkdir(mode=0o700)
        private(self.reader / "config.toml", _READER_CONFIG)
        self.packages = self.root / "packages"
        self.packages.mkdir(mode=0o700)
        native = self.packages / "native"
        native.mkdir(mode=0o700)
        # Platform-supplied ELF control for descriptor exec. Never launch Codex in these tests.
        shutil.copyfile(Path(sys.executable).resolve(), self.packages / "python3")
        shutil.copyfile("/usr/bin/true", native / "codex")
        for executable in (self.packages / "python3", native / "codex"):
            executable.chmod(0o700)
        for name in ("guard.pyz", "extension.vsix", "native-package.tar.gz", "native/README"):
            private(self.packages / name, b"synthetic " + name.encode())
        self.files = {
            file.relative_to(self.packages).as_posix(): hashlib.sha256(file.read_bytes()).hexdigest()
            for file in self.packages.rglob("*") if file.is_file()
        }
        self.review = {"editor": "1.148.0", "extension": "26.1201.41126",
                       "runtime": RuntimeVersion.ALPHA_17.value, "files": self.files}
        self.release = Release.decode(self.review)

    def test_profile_reuse_and_artifact_verification_are_read_only(self):
        approval = self.root / "cqg-approval.json"
        native_document(approval, self.review)
        self.assertFalse((self.editor / "hooks.json").exists())
        report = preview_deployment(self.editor, self.reader, self.root)
        self.assertTrue(report["profile_reused"] and report["artifacts_match_review"])
        self.assertFalse(report["armed"])
        self.assertEqual(report["production_installation"], "blocked")
        self.assertFalse((self.editor / "hooks.json").exists())
        self.assertEqual(list(self.reader.iterdir()), [self.reader / "config.toml"])
        self.assertEqual(report["release_generation"], self.release.generation)

    def test_release_revision_and_all_package_inputs_invalidate_pins(self):
        with self.assertRaises(ValueError):
            Release.decode(self.review | {"runtime": "0.174.0-alpha.18"})
        private(self.packages / "native/extra", b"unreviewed")
        with self.assertRaises(UnsafeStore):
            self.release.verify(self.packages)
        (self.packages / "native/extra").unlink()
        private(self.packages / "extension.vsix", b"upgrade")
        with self.assertRaisesRegex(UnsafeStore, "digest"):
            self.release.verify(self.packages)

    def test_package_links_and_profile_aliases_fail_preflight(self):
        resource = self.packages / "native/README"
        resource.unlink()
        resource.symlink_to(self.packages / "extension.vsix")
        with self.assertRaises(UnsafeStore):
            self.release.verify(self.packages)
        with self.assertRaises(UnsafeStore):
            ReaderProfile.inspect(self.editor, self.editor)
        profile = ReaderProfile.inspect(self.reader, self.editor)
        self.reader.rename(self.root / "previous")
        self.reader.mkdir(mode=0o700)
        private(self.reader / "config.toml", _READER_CONFIG)
        with self.assertRaisesRegex(UnsafeStore, "replaced"):
            profile.verify()

    def test_reader_exec_uses_verified_descriptor_and_sanitized_environment(self):
        from codex_quota_guard.launcher import _ReaderChild

        profile = ReaderProfile.inspect(self.reader, self.editor)
        native = self.packages / "native/codex"

        def switch_entry(*args, **kwargs):
            native.rename(native.with_suffix(".approved"))
            shutil.copyfile("/usr/bin/false", native)
            native.chmod(0o700)
            self.assertNotIn("HTTPS_PROXY", kwargs["env"])
            self.assertNotIn("OPENAI_API_KEY", kwargs["env"])
            self.assertEqual(kwargs["env"]["CODEX_HOME"], str(self.reader))
            self.assertTrue(kwargs["start_new_session"])
            self.assertEqual(Path(kwargs["cwd"]).resolve(), self.home)
            return _ReaderChild(*args, **kwargs)

        with (
            patch("codex_quota_guard.launcher._ReaderChild", side_effect=switch_entry),
            patch.dict(os.environ, {"HTTPS_PROXY": "synthetic", "OPENAI_API_KEY": "synthetic"}),
        ):
            child = _spawn_reader(self.release, self.packages, profile, self.home)
        self.assertEqual(_cleanup(child, 1), 0)
        with self.assertRaises(UnsafeStore):
            _spawn_reader(self.release, self.packages, profile, self.home)

    def test_profile_lock_remains_held_by_the_child(self):
        from codex_quota_guard.launcher import _ReaderChild

        profile = ReaderProfile.inspect(self.reader, self.editor)

        def child_with_lease(*args, **kwargs):
            return _ReaderChild(
                [sys.executable, "-I", "-S", "-c", "import sys; sys.stdin.read()"],
                pass_fds=kwargs["pass_fds"], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL, start_new_session=True,
            )

        with patch("codex_quota_guard.launcher._ReaderChild", side_effect=child_with_lease):
            first = _spawn_reader(self.release, self.packages, profile, self.home)
            try:
                # First factory already returned and released its parent descriptor.
                with self.assertRaises(BusyStore):
                    _spawn_reader(self.release, self.packages, profile, self.home)
            finally:
                self.assertEqual(_cleanup(first, 1), 0)
            self.assertEqual(_cleanup(_spawn_reader(self.release, self.packages, profile, self.home), 1), 0)

    def test_bootstrap_refuses_config_swapped_before_exec(self):
        from codex_quota_guard.launcher import _ReaderChild

        profile = ReaderProfile.inspect(self.reader, self.editor)
        def swap(*args, **kwargs):
            private(self.reader / "config.toml", b"[analytics]\nenabled = true\n")
            return _ReaderChild(*args, **kwargs)

        with patch("codex_quota_guard.launcher._ReaderChild", side_effect=swap):
            child = _spawn_reader(self.release, self.packages, profile, self.home)
        self.assertNotEqual(_cleanup(child, 1), 0)

    def test_unapproved_reader_layers_reject_preflight(self):
        (self.reader / "hooks.json").symlink_to(self.editor / "unrelated")
        with self.assertRaisesRegex(UnsafeStore, "unapproved profile layer"):
            ReaderProfile.inspect(self.reader, self.editor)

    def test_candidate_disables_plugins_and_rejects_plugin_layers(self):
        self.use_candidate()
        settings = ReaderProfile.inspect(self.reader, self.editor, runtime=self.release.runtime)
        config = self.reader / "config.toml"
        private(config, _QUALIFICATION_READER_CONFIG.replace(b"plugins = false\n", b"plugins = true\n"))
        with self.assertRaisesRegex(UnsafeStore, "configuration requires review"):
            settings.verify()
        private(config, _QUALIFICATION_READER_CONFIG)
        plugins = self.reader / "plugins"
        (plugins / "cache").mkdir(parents=True)
        (plugins / ".remote-plugin-install-staging").mkdir()
        with self.assertRaisesRegex(UnsafeStore, "unapproved profile layer: plugins"):
            settings.verify()
        shutil.rmtree(plugins)
        plugins.symlink_to(self.editor / "missing")
        with self.assertRaisesRegex(UnsafeStore, "unapproved profile layer: plugins"):
            settings.verify()

    def test_reader_preparation_timeout_never_spawns(self):
        profile = ReaderProfile.inspect(self.reader, self.editor)
        with (
            patch("codex_quota_guard.launcher.time") as clock,
            patch("codex_quota_guard.launcher._ReaderChild") as child,
        ):
            clock.monotonic.side_effect = [0, 4]
            with self.assertRaises(TimeoutError):
                _spawn_reader(self.release, self.packages, profile, self.home)
        child.assert_not_called()

    def test_terminal_preparation_budget_does_not_change_the_hook_budget(self):
        self.use_candidate()
        deployment, _ = self.prepared_deployment(initialize=False)
        managed = ManagedDeployment(deployment.directory)
        preview = managed.setup(shadow=True)
        managed.setup(preview["approval"], shadow=True)
        with (
            patch("codex_quota_guard.deployment.time") as clock,
            patch.object(Release, "verify_payload") as verify,
        ):
            clock.monotonic.return_value = 100
            self.assertTrue(managed.status()["observer_ready"])
            self.assertEqual(verify.call_args.kwargs["deadline"], 112)
            store = production_store(deployment.directory, deployment.approval, shadow=True)
            self.assertEqual(verify.call_args.kwargs["deadline"], 103)
            self.assertEqual(store.reader.preparation_timeout, 3)
            self.assertEqual(store.read_timeout, 9)

    def test_installer_classifies_owned_hooks_and_release_changes(self):
        self.use_candidate()
        deployment, _ = self.prepared_deployment(initialize=False)
        managed = ManagedDeployment(deployment.directory)
        preview = managed.setup(shadow=True)
        managed.setup(preview["approval"], shadow=True)
        launcher = self.root / "cqg"
        report = existing_installation(managed.path, launcher)
        self.assertEqual(report["action"], "restore_launcher")
        self.assertEqual(set(report["hooks"]), set(preview["declarations"]))
        private(launcher, b"synthetic launcher")
        self.assertEqual(existing_installation(managed.path, launcher)["action"], "keep")
        self.assertEqual(existing_installation(managed.path, launcher, source_digest="0" * 64)["action"],
                         "review_upgrade")
        private(self.editor / "hooks.json", b"{}")
        with self.assertRaisesRegex(UnsafeStore, "verifica manuale"):
            existing_installation(managed.path, launcher)

    def test_installer_replays_approved_bundle_migration_and_preserves_owned_state(self):
        self.use_candidate()
        deployment, _ = self.prepared_deployment(initialize=False)
        root = deployment.directory
        managed = ManagedDeployment(root)
        unrelated = {"hooks": [{"type": "command", "command": "/synthetic/unrelated"}]}
        native_document(self.editor / "hooks.json", {"hooks": {"Stop": [unrelated]}})
        editor_config = self.editor / "config.toml"
        private(editor_config, b'[hooks.state."/synthetic/hooks.json:stop:0:0"]\ntrusted_hash = "sha256:' +
                b"0" * 64 + b'"\n')
        preview = managed.setup(shadow=True)
        managed.setup(preview["approval"], shadow=True)
        with locked(root / "shadow", 0) as quota:
            quota.publish(quota.read() | {"warned": True, "stop_turns": ["unknown"]})

        old_pins = [self.files["python3"], self.files["guard.pyz"]]
        launcher = self.root / "cqg"
        private(launcher, launcher_bytes(root, old_pins))
        launcher.chmod(0o700)
        (root / "packages/guard.pyz").chmod(0o400)
        private(self.reader / "config.toml", OLD_CONFIG)
        plugins = self.reader / "plugins"
        plugins.mkdir()
        private(plugins / "fixture", b"preserved")
        payload = b"reviewed replacement"
        pins = [old_pins[0], hashlib.sha256(payload).hexdigest()]
        arguments = (root, launcher, self.editor, self.reader, payload, pins, "a" * 40)
        original_publish = Target.publish

        def interrupt(target, before, after):
            if target.name == "guard.pyz":
                raise OSError("synthetic interruption")
            return original_publish(target, before, after)

        with patch("experiments.phase5.upgrade_shadow._require_idle"):
            self.assertIsNone(upgrade(*arguments, lambda _: False))
            self.assertTrue(plugins.is_dir())
            self.assertFalse((root / PENDING).exists())
            with patch.object(Target, "publish", interrupt):
                with self.assertRaisesRegex(OSError, "synthetic interruption"):
                    upgrade(*arguments, lambda _: True)
            self.assertTrue((root / PENDING).is_dir())
            backup = upgrade(*arguments, lambda _: self.fail("An approved migration must resume"))

        self.assertEqual((backup / "plugins/fixture").read_bytes(), b"preserved")
        self.assertEqual((backup / "reader_config").read_bytes(), OLD_CONFIG)
        self.assertEqual(launcher.read_bytes(), launcher_bytes(root, pins))
        self.assertEqual(json.loads((self.editor / "hooks.json").read_bytes())["hooks"]["Stop"][0], unrelated)
        self.assertEqual(editor_config.read_bytes().count(b"trusted_hash"), 1)
        new = Deployment.load(root)
        self.assertEqual(new.reader.binding, deployment.reader.binding)
        self.assertEqual(new.profile.thresholds, deployment.profile.thresholds)
        with locked(root / "shadow", 0) as quota:
            data = quota.read()
            self.assertTrue(data["warned"])
            self.assertEqual(data["stop_turns"], ["unknown"])
        self.assertTrue(managed.status()["installed"])
        self.assertEqual(existing_installation(root, launcher, pins)["action"], "keep")

    def test_enforcement_upgrade_replays_and_keeps_real_state_separate(self):
        self.use_candidate()
        deployment, model = self.prepared_deployment(initialize=False)
        root = deployment.directory
        managed = ManagedDeployment(root)
        native_document(self.editor / "hooks.json", {"hooks": {"Stop": [{"hooks": []}]}})
        managed.setup(managed.setup(shadow=True)["approval"], shadow=True)
        old_hooks = (self.editor / "hooks.json").read_bytes()
        old_state = (root / "shadow/state.json").read_bytes()
        pins = [self.files["python3"], self.files["guard.pyz"]]
        launcher = self.root / "cqg"
        private(launcher, launcher_bytes(root, pins))
        launcher.chmod(0o700)
        (root / "packages/guard.pyz").chmod(0o400)
        payload = b"reviewed live bundle"
        pins[1] = hashlib.sha256(payload).hexdigest()
        arguments = (root, launcher, self.editor, self.reader, payload, pins, "a" * 40)
        publish = Target.publish

        def interrupt(target, before, after):
            if target.name == "hooks.json":
                raise OSError("synthetic power loss")
            publish(target, before, after)

        with patch("experiments.phase5.upgrade_shadow._require_idle"):
            self.assertIsNone(upgrade(*arguments, lambda _: False, enforce=True))
            self.assertFalse((root / "state").exists())
            with patch.object(Target, "publish", interrupt), self.assertRaises(OSError):
                upgrade(*arguments, lambda _: True, enforce=True)
            backup = upgrade(*arguments, lambda _: self.fail("Approval repeated"), enforce=True)
        self.assertEqual((backup / "hooks").read_bytes(), old_hooks)
        self.assertEqual((root / "shadow/state.json").read_bytes(), old_state)
        new = Deployment.load(root)
        self.assertEqual(new.reader.binding, deployment.reader.binding)
        self.assertEqual(new.profile.thresholds, deployment.profile.thresholds)
        self.assertEqual(set(managed.status()["events"]), {event.value for event in HookEvent})
        report = managed.native_hook_status()
        self.assertEqual(report["native_trust"], "pending")
        self.assertEqual(set(report["native_trust_pending"]), {event.value for event in HookEvent})
        hooks_file = self.editor / "hooks.json"
        config_file = self.editor / "config.toml"
        # Reconstruct the 0.6.2 receipt and its exact 20-second declarations
        # before exercising the existing live-installation migration.
        with locked(managed.control, 1) as files:
            record = files.read()
            self.assertEqual(record.pop("hook_timeout"), 30)
            document = json.loads(hooks_file.read_bytes())
            for event, group in managed._entries(record).items():
                position = record["receipt"]["positions"][event]
                document["hooks"][event][position] = group
            old_live_hooks = _json_bytes(document)
            private(hooks_file, old_live_hooks)
            record["receipt"]["after"] = _digest(old_live_hooks)
            files.publish(record)
        groups = json.loads(hooks_file.read_bytes())["hooks"]
        receipts = {}
        for event, entries in groups.items():
            position = len(entries) - 1
            label, digest = _native_hook_identity(event, entries[position])
            receipts[event] = f'[hooks.state."{hooks_file}:{label}:{position}:0"]\ntrusted_hash = "{digest}"\n'
        correct = "".join(receipts.values()).encode()
        private(config_file, correct)
        self.assertEqual(managed.status()["native_trust"], "recorded")
        self.assertEqual(config_file.read_bytes(), correct)
        wrong = receipts.copy()
        wrong["Stop"] = wrong["Stop"].replace("trusted_hash = ", "enabled = false\ntrusted_hash = ")
        wrong["PreToolUse"] = wrong["PreToolUse"].split("trusted_hash")[0] + 'trusted_hash = "sha256:' + "0" * 64 + '"\n'
        private(config_file, "".join(wrong.values()).encode())
        report = managed.status()
        self.assertEqual(report["native_trust_pending"], ["PreToolUse"])
        self.assertEqual(report["native_trust_disabled"], ["Stop"])
        private(config_file, b"[hooks.state]\ninvalid = true\n")
        self.assertEqual(managed.native_hook_status()["native_trust"], "unverified")
        private(config_file, correct)
        store = production_store(root, new.approval)
        self.assertEqual(store.status()["freshness"], "missing")
        now = time.time()
        sample = Snapshot(store.profile.binding_id, now, True, WindowReading(Window.FIVE_HOUR, 95, int(now) + 600),
                          WindowReading(Window.WEEKLY, 20, int(now) + 600))

        def read(*_):
            from dataclasses import replace
            return replace(sample, sampled_at=time.time())

        with patch("codex_quota_guard.launcher.BoundReader.__call__", read):
            store.refresh(model)
            with self.assertRaisesRegex(UnsafeStore, "Conferma"):
                managed.override(5, lambda _: False)
            self.assertFalse(store.check(model).overridden)
            self.assertGreater(managed.override(5, lambda _: True), time.time())
            self.assertTrue(store.check(model).overridden)
            managed.override(None, lambda _: self.fail("Revocation needs no approval"))
            self.assertFalse(store.check(model).overridden)

        # A live update preserves the checkpoint and pairing, withholds cached
        # authorization, and can replay a failed publication of the new bundle.
        with locked(root / "state", 1) as files:
            old_live_state = files.read()
            old_live_state["version"] = 4
            del old_live_state["failed_at"]
            for field in ("single_meter", "separate_ids", "identified_meters"):
                del old_live_state["cached"][field]
            old_live_state["checkpoint"]["guard_version"] = "0.6.2"
            files.publish(old_live_state)
        original_checkpoint = store.status()["checkpoint"]
        second_bundle = b"reviewed live correction"
        second_pins = [pins[0], hashlib.sha256(second_bundle).hexdigest()]
        arguments = (root, launcher, self.editor, self.reader, second_bundle, second_pins, "b" * 40)
        with patch("experiments.phase5.upgrade_shadow._require_idle"):
            self.assertIsNone(upgrade(*arguments, lambda _: False, enforce=True, live=True))
            with patch.object(Target, "publish", interrupt), self.assertRaises(OSError):
                upgrade(*arguments, lambda _: True, enforce=True, live=True)
            backup = upgrade(*arguments, lambda _: self.fail("Approval repeated"), enforce=True, live=True)
        self.assertTrue((backup / "state").is_file())
        self.assertEqual((backup / "hooks").read_bytes(), old_live_hooks)
        self.assertEqual(json.loads((backup / "state").read_bytes())["version"], 4)
        new_groups = json.loads(hooks_file.read_bytes())["hooks"]
        for event, entries in new_groups.items():
            self.assertEqual(entries[-1]["hooks"][0]["timeout"], 30)
            self.assertIn("technical bootstrap error", entries[-1]["hooks"][0]["command"])
        new = Deployment.load(root)
        self.assertEqual(set(managed.native_hook_status()["native_trust_pending"]), {event.value for event in HookEvent})
        self.assertEqual(config_file.read_bytes(), correct)
        store = production_store(root, new.approval)
        self.assertEqual(store.status()["state"], "suspended")
        self.assertEqual(store.status()["checkpoint"], original_checkpoint)
        self.assertEqual(store.status()["freshness"], "missing")
        self.assertEqual(new.reader.binding, deployment.reader.binding)
        self.assertEqual((root / "shadow/state.json").read_bytes(), old_state)

        def healthy(*_):
            now = time.time()
            # The operator's reader must not hold the management lock.
            with locked(managed.control, 0):
                return Snapshot(store.profile.binding_id, now, True,
                                WindowReading(Window.FIVE_HOUR, 0, int(now) + 600),
                                WindowReading(Window.WEEKLY, 35, int(now) + 600))

        with patch("codex_quota_guard.launcher.BoundReader.__call__", healthy):
            self.assertTrue(managed.operate("resume", model=model)["allows_operation"])
            self.assertTrue(managed.operate("resume", model=model)["allows_operation"])

        managed.disable()
        self.assertEqual(json.loads((self.editor / "hooks.json").read_bytes()), {"hooks": {"Stop": [{"hooks": []}]}})
        third_bundle = b"reviewed correction after disable"
        third_pins = [pins[0], hashlib.sha256(third_bundle).hexdigest()]
        with (patch("experiments.phase5.upgrade_shadow._require_idle"),
              patch("experiments.phase5.install_linux._require_idle"),
              patch("experiments.phase5.install_linux.Service") as service,
              patch("sys.stdin.isatty", return_value=True),
              patch("builtins.input", return_value="ATTIVA"), redirect_stdout(io.StringIO())):
            install_linux(root, launcher, third_bundle, third_pins, "c" * 40, plan=True)
            self.assertEqual(launcher.read_bytes(), launcher_bytes(root, second_pins))
            service.return_value.pause.assert_not_called()
            install_linux(root, launcher, third_bundle, third_pins, "c" * 40, plan=False)
            service.return_value.pause.assert_called_once()
            service.return_value.enable.assert_called_once()
        self.assertEqual(launcher.read_bytes(), launcher_bytes(root, third_pins))
        self.assertEqual(set(managed.status()["events"]), {event.value for event in HookEvent})
        managed.disable()
        self.assertEqual(json.loads((self.editor / "hooks.json").read_bytes()), {"hooks": {"Stop": [{"hooks": []}]}})

    def test_managed_status_and_refresh_report_profile_and_store_failures(self):
        self.use_candidate()
        deployment, model = self.prepared_deployment(initialize=False)
        managed = ManagedDeployment(deployment.directory)
        preview = managed.setup(shadow=True)
        self.assertEqual({group["hooks"][0]["timeout"] for group in preview["declarations"].values()}, {15})
        managed.setup(preview["approval"], shadow=True)

        with locked(deployment.directory / "shadow", 0):
            status = managed.status()
            self.assertEqual(status["configuration"], "matching")
            self.assertEqual(status["quota_failure"], "store_busy")
        plugins = self.reader / "plugins"
        plugins.mkdir()
        self.assertEqual(managed.status()["configuration"], "unavailable_or_reapproval_required")
        with self.assertRaisesRegex(UnsafeStore, "unapproved profile layer: plugins"):
            managed.operate("refresh", model=model)
        plugins.rmdir()

        with patch("codex_quota_guard.launcher._spawn_reader", side_effect=TimeoutError):
            self.assertEqual(managed.operate("refresh", model=model),
                             {"state": "held", "observation": "unavailable", "failure": "timeout"})

        args = ["--managed", str(deployment.directory)]
        child = PipeChild(notifications=(REMOTE_DISABLED, READY), replies={
            1: {"platformOs": "linux", "platformFamily": "unix", "codexHome": str(self.reader),
                "userAgent": "synthetic-runtime"},
            3: quota_result(sampled_at=int(time.time())),
        })
        with patch("codex_quota_guard.launcher._spawn_reader", return_value=child), redirect_stdout(io.StringIO()) as output:
            self.assertEqual(main([*args, "refresh", "--model", model]), 0)
        self.assertIsNone(json.loads(output.getvalue())["failure"])
        with redirect_stdout(io.StringIO()) as output:
            self.assertEqual(main([*args, "status"]), 0)
        status = json.loads(output.getvalue())
        self.assertEqual(status["configuration"], "matching")
        self.assertEqual(status["quota"]["simulated"]["observation"], "fresh")
        self.assertEqual(set(status["quota"]["windows"]), {"five_hour", "weekly"})
        self.assertFalse(managed.disable()["installed"])

    def test_standalone_enrollment_refresh_and_status_without_editor(self):
        self.use_candidate()
        deployment, model = self.prepared_deployment(initialize=False)
        root = deployment.directory
        managed = ManagedDeployment(root)
        (root / "cqg-deployment.json").unlink()
        self.editor.rmdir()
        no_editor = ["--managed", str(root), "enroll", "--standalone", "--reader-profile", str(self.reader)]

        def signed_reader(reader, _):
            reader.binding.check_user(BINDING.user_id)
            reader.binding.check_account(BINDING.user_id, BINDING.account_id)
            now = time.time()
            return Snapshot(reader.binding.local_id, now, True, WindowReading(Window.FIVE_HOUR, 25, int(now) + 60),
                            WindowReading(Window.WEEKLY, 20, int(now) + 3600))

        with redirect_stdout(io.StringIO()) as output:
            self.assertEqual(main(no_editor), 0)
        review = json.loads(output.getvalue())["release_generation"]
        with patch("codex_quota_guard.management.BoundReader.__call__", signed_reader), redirect_stdout(io.StringIO()):
            self.assertEqual(main([*no_editor, "--confirm-pairing", "--reviewed-release", review]), 0)
            preview = managed.setup(shadow=True)
            self.assertFalse(preview["hooks"])
            self.assertTrue(managed.setup(preview["approval"], shadow=True)["observer_ready"])
            self.assertEqual(managed.operate("refresh", model=model)["observation"], "fresh")

        status = managed.status()
        self.assertTrue(status["observer_ready"])
        self.assertEqual(status["hooks"], "absent")
        self.assertEqual(set(status["quota"]["windows"]), {"five_hour", "weekly"})
        with self.assertRaises(HooksDisabled):
            production_store(root, Deployment.load(root).approval, shadow=True)
        self.assertFalse(self.editor.exists())

    def test_attach_enforcement_to_terminal_pairing_with_no_previous_hooks(self):
        self.use_candidate()
        deployment, model = self.prepared_deployment(initialize=False)
        root = deployment.directory
        config = root / "cqg-deployment.json"
        native_document(config, json.loads(config.read_bytes()) | {"editor": None, "editor_id": None})
        managed = ManagedDeployment(root)
        managed.setup(managed.setup(shadow=True)["approval"], shadow=True)
        pins = [self.files["python3"], self.files["guard.pyz"]]
        launcher = self.root / "cqg"
        private(launcher, launcher_bytes(root, pins))
        launcher.chmod(0o700)
        bundle = root / "packages/guard.pyz"
        bundle.chmod(0o400)
        with patch("experiments.phase5.upgrade_shadow._require_idle"):
            upgrade(root, launcher, self.editor, self.reader, bundle.read_bytes(), pins, "b" * 40,
                    lambda _: True, enforce=True)
        self.assertEqual(Deployment.load(root).reader.binding, deployment.reader.binding)
        self.assertEqual(len(managed.status()["events"]), 10)
        managed.disable()
        self.assertFalse((self.editor / "hooks.json").exists())
        managed.setup(managed.setup()["approval"])
        self.assertTrue(managed.status()["installed"])

    def test_terminal_upgrade_preserves_hook_bytes_and_ignores_missing_editor_for_refresh(self):
        self.use_candidate()
        deployment, model = self.prepared_deployment(initialize=False)
        root = deployment.directory
        managed = ManagedDeployment(root)
        preview = managed.setup(shadow=True)
        managed.setup(preview["approval"], shadow=True)
        hooks = (self.editor / "hooks.json").read_bytes()
        control = (root / "control/state.json").read_bytes()
        state = (root / "shadow/state.json").read_bytes()
        pins = [self.files["python3"], self.files["guard.pyz"]]
        launcher = self.root / "cqg"
        private(launcher, launcher_bytes(root, pins))
        launcher.chmod(0o700)
        private(self.reader / "config.toml", OLD_CONFIG)
        plugins = self.reader / "plugins"
        plugins.mkdir()
        payload = b"reviewed operator"
        digest = hashlib.sha256(payload).hexdigest()
        saved_editor = self.root / "offline-editor"
        self.editor.rename(saved_editor)

        args = (root, launcher, payload, pins[0], digest)
        with patch("codex_quota_guard.launcher._spawn_reader", side_effect=TimeoutError):
            self.assertEqual(update_terminal(*args, lambda repair, hooks: repair and hooks), "updated")
            self.assertEqual(update_terminal(*args, lambda *_: self.fail("Approval repeated")), "current")
            self.assertEqual((root / "control/state.json").read_bytes(), control)
            self.assertEqual((root / "shadow/state.json").read_bytes(), state)
            self.assertEqual((saved_editor / "hooks.json").read_bytes(), hooks)
            self.assertFalse(plugins.exists())
            self.assertEqual(managed.operate("refresh", model=model)["failure"], "timeout")
        status = managed.status()
        self.assertTrue(status["observer_ready"])
        self.assertEqual(status["hooks"], "unavailable")
        with self.assertRaises((UnsafeStore, FileNotFoundError)):
            production_store(root, deployment.approval, shadow=True)

    def use_candidate(self):
        # A disposable tmpfs can stand in for the durable managed root in synthetic tests.
        self.enterContext(patch("codex_quota_guard.management._check_mount"))
        archive = self.packages / "extension.vsix"
        with ZipFile(archive, "w") as package:
            for name in ("codex", "README"):
                package.write(self.packages / "native" / name, _QUALIFICATION_PREFIX + name)
        self.files["extension.vsix"] = hashlib.sha256(archive.read_bytes()).hexdigest()
        self.files.pop("native-package.tar.gz")
        self.enterContext(patch("codex_quota_guard.launcher._QUALIFICATION_VSIX", self.files["extension.vsix"]))
        self.enterContext(patch("codex_quota_guard.launcher._QUALIFICATION_NATIVE", self.files["native/codex"]))
        self.review.update(extension="26.1204.51411", runtime=RuntimeVersion.ALPHA_10.value)
        self.release = Release.decode(self.review, qualification_only=True)
        private(self.reader / "config.toml", _QUALIFICATION_READER_CONFIG)

    def prepared_deployment(self, *, initialize=True):
        directory = self.root / "deployment"
        directory.mkdir(mode=0o700)
        self.packages.rename(directory / "packages")
        self.home.rename(directory / "home")
        model = "gpt-6.2-sol" if self.release.runtime is RuntimeVersion.ALPHA_10 else next(iter(BINDING.models))
        pair = PairedBinding.pair(BINDING)
        reader = ReaderProfile.inspect(self.reader, self.editor, runtime=self.release.runtime)
        editor = self.editor.stat()
        native_document(directory / "cqg-deployment.json", {
            "version": 1, "release": self.release.generation, "local_id": pair.local_id,
            "editor": str(self.editor), "editor_id": [editor.st_dev, editor.st_ino],
            "reader": str(self.reader), "reader_id": list(reader.directory_id),
            "pairing": pair.record(), "models": [model],
            "thresholds": {name: {"warning": 80, "checkpoint": 85, "suspension": 90}
                           for name in ("five_hour", "weekly")},
        })
        native_document(directory / "cqg-approval.json", self.review)
        deployment = Deployment.load(directory)
        if initialize:
            (directory / "state").mkdir(mode=0o700)
            deployment._store(deployment.approval).initialize()
        return deployment, model

    def test_native_managed_command_falls_back_on_silence_and_bundle_substitution(self):
        directory = self.root / "stage with spaces"
        directory.mkdir()
        packages = directory / "packages"
        packages.mkdir()
        archive = packages / "guard.pyz"
        with ZipFile(archive, "w") as bundle:
            bundle.writestr("codex_quota_guard/__init__.py", "")
            bundle.writestr("codex_quota_guard/__main__.py", (
                "import json, sys\ndef main(argv):\n"
                "    payload = sys.stdin.buffer.read()\n"
                "    if payload == b'fixture': print('{}')\n"
                "    if payload == b'blank': print('  ')\n"
                "    if payload == b'block': print(json.dumps(dict(decision='block')))\n"
                "    return 0\n"
            ))
        with open("/usr/bin/python3", "rb") as interpreter:
            pins = [hashlib.file_digest(interpreter, "sha256").hexdigest(),
                    hashlib.sha256(archive.read_bytes()).hexdigest()]

        def execute(event, payload, *, shadow=False):
            group = _managed_entries(directory, "synthetic", shadow, pins)[event]
            command = group["hooks"][0]["command"]
            result = subprocess.run(["/bin/sh", "-c", command], input=payload, capture_output=True,
                                    check=True, timeout=5)
            return json.loads(result.stdout)

        self.assertEqual(execute("PreToolUse", b"fixture"), {})
        self.assertEqual(execute("PreToolUse", b"")["hookSpecificOutput"]["permissionDecision"], "deny")
        self.assertEqual(execute("UserPromptSubmit", b"")["decision"], "block")
        self.assertEqual(execute("UserPromptSubmit", b"blank")["decision"], "block")
        self.assertEqual(execute("PreToolUse", b"", shadow=True), {})
        self.assertEqual(execute("UserPromptSubmit", b"block", shadow=True), {})
        archive.write_bytes(b"changed")
        self.assertEqual(execute("PreToolUse", b"fixture")["hookSpecificOutput"]["permissionDecision"], "deny")

    def test_reviewed_enrollment_is_gated_and_persists_only_synthetic_pairing(self):
        self.use_candidate()
        directory = self.root / "managed"
        directory.mkdir(mode=0o700)
        self.packages.rename(directory / "packages")
        self.home.rename(directory / "home")
        native_document(directory / "cqg-approval.json", self.review)
        managed = ManagedDeployment(directory)
        with patch("codex_quota_guard.management._check_mount", side_effect=UnsafeStore("non-durable")) as mount:
            with self.assertRaisesRegex(UnsafeStore, "non-durable"):
                managed.enroll(self.editor, self.reader)
            self.assertTrue(mount.call_args.kwargs["require_disk"])
        preview = managed.enroll(self.editor, self.reader)
        self.assertFalse(preview["armed"])
        self.assertEqual(preview["models"], ["gpt-6.2-astra", "gpt-6.2-sol"])
        with patch("codex_quota_guard.management.BoundReader.__call__") as reader:
            with self.assertRaisesRegex(UnsafeStore, "independently reviewed release"):
                managed.enroll(self.editor, self.reader, confirm_pairing=True, reviewed_release="0" * 64)
            reader.assert_not_called()
        record = directory / "cqg-deployment.json"
        self.assertFalse(record.exists())

        def observe(reader, model):
            reader.binding.check_user(BINDING.user_id)
            reader.binding.check_account(BINDING.user_id, BINDING.account_id)
            now = time.time()
            return Snapshot(reader.binding.local_id, now, True, WindowReading(Window.FIVE_HOUR, 25, int(now) + 60),
                            WindowReading(Window.WEEKLY, 20, int(now) + 3600))

        with patch("codex_quota_guard.management.BoundReader.__call__", observe):
            self.assertTrue(managed.enroll(self.editor, self.reader, confirm_pairing=True,
                                           reviewed_release=preview["release_generation"])["enrolled"])
            deployment = Deployment.load(directory)
            deployment.reader.binding.check_account(BINDING.user_id, BINDING.account_id)
            self.assertEqual(deployment.profile.models, {"gpt-6.2-astra", "gpt-6.2-sol"})
            self.assertEqual(deployment._store(deployment.approval).profile.models, deployment.profile.models)
            setup = managed.setup(shadow=True)
            self.assertFalse((self.editor / "hooks.json").exists())
            self.assertTrue(managed.setup(setup["approval"], shadow=True)["installed"])
            self.assertEqual(managed.operate("refresh", model="gpt-6.2-astra")["failure"], None)
            with self.assertRaisesRegex(UnsafeStore, "ownership or mode changed"):
                production_store(directory, deployment.approval)
            for raw in (BINDING.user_id, BINDING.account_id):
                self.assertNotIn(raw, record.read_text())
            with self.assertRaisesRegex(UnsafeStore, "already enrolled"):
                managed.enroll(self.editor, self.reader, confirm_pairing=True)
            data = json.loads(record.read_text())
            native_document(record, data | {"models": ["unqualified"]})
            with self.assertRaisesRegex(UnsafeStore, "unsupported observation model"):
                Deployment.load(directory)

    def test_candidate_pin_is_for_qualification_only(self):
        candidate = self.review | {
            "extension": "26.1204.51411", "runtime": RuntimeVersion.ALPHA_10.value,
            "files": self.files | {"native/codex": _QUALIFICATION_NATIVE, "extension.vsix": _QUALIFICATION_VSIX},
        }
        candidate["files"].pop("native-package.tar.gz")
        with self.assertRaises(ValueError):
            Release.decode(candidate)
        self.assertIs(Release.decode(candidate, qualification_only=True).runtime, RuntimeVersion.ALPHA_10)
        with self.assertRaises(ValueError):
            Release.decode(candidate | {"files": self.files}, qualification_only=True)

    def test_candidate_preflight_verifies_complete_signed_inventory_above_32_entries(self):
        executable = (self.packages / "native/codex").read_bytes()
        archive = self.packages / "extension.vsix"
        with ZipFile(archive, "w") as package:
            package.writestr(_QUALIFICATION_PREFIX + "codex", executable)
            for index in range(43):
                group = index // 16
                package.writestr(f"{_QUALIFICATION_PREFIX}group{group}/file{index}", str(index))
        signed = hashlib.sha256(archive.read_bytes()).hexdigest()
        shutil.rmtree(self.packages / "native")
        (self.packages / "native").mkdir(mode=0o700)
        with (
            patch("codex_quota_guard.launcher._QUALIFICATION_VSIX", signed),
            patch("codex_quota_guard.launcher._QUALIFICATION_NATIVE", self.files["native/codex"]),
        ):
            inventory = signed_vsix_inventory(archive, self.packages / "native")
            self.assertEqual(len(inventory), 44)
            pins = {name: self.files[name] for name in ("python3", "guard.pyz")}
            pins |= inventory | {"extension.vsix": signed}
            record = self.review | {"extension": "26.1204.51411", "runtime": RuntimeVersion.ALPHA_10.value}
            Release.decode(record | {"files": pins}, qualification_only=True).verify(self.packages)

            name, _ = inventory.popitem()
            changed_path = self.packages / name
            changed_path.chmod(0o600)
            changed_path.write_bytes(b"substituted")
            with self.assertRaisesRegex(UnsafeStore, "digest"):
                Release.decode(record | {"files": pins}, qualification_only=True).verify(self.packages)
            changed_path.unlink()
            pins.pop(name)
            with self.assertRaisesRegex(UnsafeStore, "differs from the signed native inventory"):
                Release.decode(record | {"files": pins}, qualification_only=True).verify(self.packages)

    def test_managed_install_gate_and_independent_rollback(self):
        self.use_candidate()
        deployment, _ = self.prepared_deployment(initialize=False)
        managed = ManagedDeployment(deployment.directory)
        target = self.editor / "hooks.json"
        baseline = {"hooks": {"Stop": [{"hooks": [{"type": "command", "command": "/synthetic/unrelated"}]}]}}
        native_document(target, baseline)
        config = self.editor / "config.toml"
        trust = b'[hooks.state."/synthetic/hooks.json:stop:0:0"]\ntrusted_hash = "sha256:' + b"0" * 64 + b'"\n'
        private(config, trust)
        private(config, trust + b'\n[hooks]\nPreToolUse = []\n')
        with self.assertRaisesRegex(UnsafeStore, "inline hook configuration"):
            managed.setup()
        private(config, trust)
        preview = managed.setup()
        with patch("codex_quota_guard.deployment._PRODUCTION_QUALIFIED", False):
            with self.assertRaisesRegex(UnsafeStore, "qualification is pending"):
                managed.setup(preview["approval"])
        self.assertFalse(managed.control.exists())
        with patch("codex_quota_guard.deployment._PRODUCTION_QUALIFIED", True):
            self.assertTrue(managed.setup(preview["approval"])["installed"])
            self.assertTrue(managed.status()["installed"])
            self.assertEqual(managed.thresholds("weekly", (70, 80, 90))["thresholds"]["weekly"]["warning"], 70)
            self.assertEqual(production_store(deployment.directory, deployment.approval).profile.thresholds.weekly.warning, 70)
            private(config, trust + b"\n[features]\nhooks = false\n")
            with self.assertRaisesRegex(UnsafeStore, "disabled hooks"):
                production_store(deployment.directory, deployment.approval)
            private(config, trust)
            with self.assertRaises(UnsafeStore):
                production_store(deployment.directory, deployment.approval, shadow=True)
        # A failed release or missing reader cannot prevent independent rollback.
        (deployment.directory / "cqg-deployment.json").unlink()
        (deployment.reader.packages / "guard.pyz").unlink()
        self.reader.rename(self.root / "offline-reader")
        restored = ManagedDeployment(deployment.directory)
        self.assertFalse(restored.disable()["installed"])
        self.assertEqual(config.read_bytes(), trust)
        with patch("codex_quota_guard.deployment._PRODUCTION_QUALIFIED", True):
            with self.assertRaises(HooksDisabled):
                production_store(deployment.directory, deployment.approval)
        self.assertEqual(json.loads(target.read_text()), baseline)
        self.assertTrue(restored.disable(uninstall=True)["uninstalled"])
        self.assertEqual(json.loads(target.read_text()), baseline)

    def test_version_one_receipt_allows_only_independent_rollback(self):
        self.use_candidate()
        deployment, model = self.prepared_deployment(initialize=False)
        managed = ManagedDeployment(deployment.directory)
        legacy = _managed_entries(managed.path, deployment.approval, False)
        with (patch("codex_quota_guard.deployment._PRODUCTION_QUALIFIED", True),
              patch.object(managed, "_entries", return_value=legacy)):
            managed.setup(managed.setup()["approval"])
        with locked(managed.control, 1) as files:
            record = files.read()
            record.pop("bootstrap")
            record.pop("hook_timeout")
            files.publish(record | {"version": 1})
        with patch("codex_quota_guard.deployment._PRODUCTION_QUALIFIED", True):
            with self.assertRaises(UnsafeStore):
                managed.operate("refresh", model=model)
            with self.assertRaises(UnsafeStore):
                production_store(deployment.directory, deployment.approval)
        (deployment.directory / "cqg-deployment.json").unlink()
        self.assertFalse(managed.disable()["installed"])
        self.assertFalse((self.editor / "hooks.json").exists())

    def test_shadow_never_emits_instructions_and_does_not_latch(self):
        self.use_candidate()
        deployment, model = self.prepared_deployment(initialize=False)
        managed = ManagedDeployment(deployment.directory)
        preview = managed.setup(shadow=True)
        self.assertNotIn("onFailure", preview["declarations"]["PreToolUse"]["hooks"][0])
        store = deployment._store(deployment.approval, shadow=True)
        samples = iter((95, 10))

        def read(_):
            now = store.clock().wall
            return Snapshot(store.profile.binding_id, now, True,
                            WindowReading(Window.FIVE_HOUR, next(samples), int(now) + 600),
                            WindowReading(Window.WEEKLY, 20, int(now) + 600))

        with patch("codex_quota_guard.deployment._PRODUCTION_QUALIFIED", True):
            managed.setup(preview["approval"], shadow=True)
            store.reader = read
            for event in (HookEvent.POST_TOOL_USE, HookEvent.USER_PROMPT_SUBMIT, HookEvent.PRE_TOOL_USE, HookEvent.STOP):
                incoming, sender = os.pipe()
                with os.fdopen(sender, "wb") as stream:
                    stream.write(json.dumps({"hook_event_name": event.value, "tool_name": "Bash",
                                             "model": model, "prompt": "synthetic-private-text"}).encode())
                output = io.BytesIO()
                with os.fdopen(incoming, "rb") as stream:
                    hook_entry(event, stream, output, lambda: store, shadow=True)
                self.assertEqual(json.loads(output.getvalue()), {})
        self.assertEqual(store.status()["state"], "ready")
        last = store.directory / "last-shadow.json"
        self.assertEqual(json.loads(last.read_text())["state"], "suspended")
        self.assertEqual(set(json.loads(last.read_text())), {"state", "observation", "failure"})
        self.assertEqual(store.observe_shadow(model, refresh=True, force=True)["state"], "ready")
        self.assertFalse((deployment.directory / "state").exists())

    def test_bound_entrypoint_exercises_production_rpc_store_and_tool_gates(self):
        deployment, model = self.prepared_deployment()
        provider_calls = []
        percentages = (30, 20)
        active_user = None

        def spawn(*args, preparation_timeout):
            child = PipeChild(
                notifications=(REMOTE_DISABLED, READY),
                replies={
                    1: {"platformOs": "linux", "platformFamily": "unix", "codexHome": str(self.reader),
                        "userAgent": "synthetic-runtime"},
                    3: quota_result(*percentages, sampled_at=int(time.time())),
                    4: account_result() if active_user is None else account_result() | {"userId": active_user},
                },
            )
            provider_calls.append(child)
            return child

        def event(kind, tool=None):
            incoming, writer = os.pipe()
            payload = {"hook_event_name": kind.value, "tool_name": tool, "model": model,
                       "tool_input": {"command": "ignored-synthetic-text"}, "turn_id": "test", "session_id": "test"}
            with os.fdopen(writer, "wb") as stream:
                stream.write(json.dumps(payload).encode())
            output = io.BytesIO()
            with os.fdopen(incoming, "rb") as stream:
                hook_entry(kind, stream, output, lambda: Deployment.load(deployment.directory)._store(deployment.approval))
            return json.loads(output.getvalue())

        with patch("codex_quota_guard.launcher._spawn_reader", side_effect=spawn):
            self.assertEqual(event(HookEvent.PRE_TOOL_USE, "Bash"), {})
            self.assertEqual(event(HookEvent.PRE_TOOL_USE, "apply_patch"), {})
            self.assertEqual(len(provider_calls), 1)
            percentages = (92, 20)
            store = deployment._store(deployment.approval)
            self.assertEqual(store.refresh(model).decision.state.value, "suspended")
            self.assertIn("Stop working now.", event(HookEvent.POST_TOOL_USE, "Bash")["hookSpecificOutput"]["additionalContext"])
            self.assertEqual(event(HookEvent.POST_TOOL_USE, "Bash"), {})
            self.assertEqual(event(HookEvent.PRE_TOOL_USE, "apply_patch")["hookSpecificOutput"]["permissionDecision"], "deny")
            self.assertFalse(event(HookEvent.STOP)["continue"])
            self.assertEqual(len(provider_calls), 2)
            percentages = (20, 20)
            active_user = "unpaired-user"
            self.assertFalse(store.recover(model).decision.allows_operation)
            active_user = None
            self.assertTrue(store.recover(model).decision.allows_operation)
            self.assertEqual(event(HookEvent.PRE_TOOL_USE, "apply_patch"), {})
        self.assertTrue(all(not child.thread.is_alive() for child in provider_calls))

    def test_reapproval_after_release_change_does_not_reuse_old_state(self):
        deployment, model = self.prepared_deployment()
        home = deployment.directory
        changed = home / "packages/native/README"
        private(changed, b"synthetic reviewed upgrade")
        with self.assertRaises(UnsafeStore):
            Deployment.load(home)._store(deployment.approval)
        new_review = self.review | {"files": self.files | {
            "native/README": hashlib.sha256(changed.read_bytes()).hexdigest(),
        }}
        native_document(home / "cqg-approval.json", new_review)
        with self.assertRaises(UnsafeStore):
            Deployment.load(home)
        record = home / "cqg-deployment.json"
        native_document(record, json.loads(record.read_text()) | {"release": Release.decode(new_review).generation})
        updated = Deployment.load(home)
        with self.assertRaises(UnsafeStore):
            updated._store(deployment.approval)
        decision = updated._store(updated.approval).check(model).decision
        self.assertFalse(decision.allows_operation)
        self.assertEqual(decision.failure.value, "unsafe_state")

    def test_entry_timeout_and_live_gate_never_open_a_reader(self):
        input_fd, writer = os.pipe()
        try:
            with os.fdopen(input_fd, "rb") as stream:
                output = io.BytesIO()
                opened = lambda: self.fail("reader opened for stalled stdin")
                with patch("codex_quota_guard.hooks._HOOK_INPUT_TIMEOUT", 0.02):
                    hook_entry(HookEvent.USER_PROMPT_SUBMIT, stream, output, opened)
            self.assertEqual(json.loads(output.getvalue())["decision"], "block")
        finally:
            os.close(writer)
        bundle = self.root / "guard.pyz"
        sources = Path(__file__).resolve().parents[1] / "codex_quota_guard"
        with ZipFile(bundle, "x") as archive:
            archive.writestr("__main__.py", "from codex_quota_guard.__main__ import main\nraise SystemExit(main())\n")
            for source in sources.glob("*.py"):
                archive.write(source, "codex_quota_guard/" + source.name)
        process = subprocess.run(
            [sys.executable, "-I", "-S", str(bundle), "hook", "PreToolUse",
             "--deployment", str(self.root / "missing"), "--approval", "untrusted"],
            env=os.environ | {"CQG_ARMED": "true"}, input=b"{}", capture_output=True, timeout=2, check=True,
        )
        self.assertEqual(json.loads(process.stdout)["hookSpecificOutput"]["permissionDecision"], "deny")
        self.assertEqual(process.stderr, b"")

    def test_official_reader_diagnostic_preflight_and_one_shot_with_synthetic_peer(self):
        self.reader.rename(self.root / "profile")
        native_document(self.root / "cqg-approval.json", self.review)
        launches = []

        def fake_child(*args, preparation_timeout):
            child = PipeChild(notifications=(REMOTE_DISABLED, READY), replies={
                1: {"platformOs": "linux", "platformFamily": "unix", "codexHome": str(self.root / "profile"),
                    "userAgent": "synthetic-runtime"},
                3: quota_result(sampled_at=int(time.time())),
            })
            launches.append(child)
            return child

        with (
            patch.object(qualify_identity, "_PIN", self.files["native/codex"]),
            patch("codex_quota_guard.launcher._spawn_reader", side_effect=fake_child),
        ):
            self.assertEqual(qualify_identity.qualify_production(self.root, authorized=False)["status"], "preflight_passed")
            self.assertEqual(launches, [])
            result = qualify_identity.qualify_production(self.root, authorized=True)
            self.assertEqual(result["status"], "pass")
            self.assertEqual(result["windows_mins"], [300, 10080])
            self.assertEqual(set(result), {"status", "elapsed_ms", "bucket", "windows_mins"})
            with self.assertRaises(FileExistsError):
                qualify_identity.qualify_production(self.root, authorized=True)
            self.assertEqual(len(launches), 1)

    def test_candidate_reader_requires_bundle_disabled_and_preserves_original_attempt(self):
        profile = self.root / "profile"
        self.reader.rename(profile)
        candidate = self.review | {
            "extension": "26.1204.51411", "runtime": RuntimeVersion.ALPHA_10.value,
            "files": self.files | {"native/codex": _QUALIFICATION_NATIVE, "extension.vsix": _QUALIFICATION_VSIX},
        }
        candidate["files"].pop("native-package.tar.gz")
        native_document(self.root / "cqg-approval.json", candidate)
        original_attempt = self.root / "phase7-read.used"
        private(original_attempt, b"")
        with patch.object(Release, "verify"), patch.object(qualify_identity, "BoundReader") as reader:
            with self.assertRaisesRegex(UnsafeStore, "configuration requires review"):
                qualify_identity.qualify_production(self.root, authorized=False)
            private(profile / "config.toml", _QUALIFICATION_READER_CONFIG)
            (profile / "skills").mkdir(mode=0o700)
            with self.assertRaisesRegex(UnsafeStore, "unapproved profile layer"):
                qualify_identity.qualify_production(self.root, authorized=True)
            reader.assert_not_called()
            (profile / "skills").rmdir()
            self.assertEqual(qualify_identity.qualify_production(self.root, authorized=False)["status"], "preflight_passed")
            reader.return_value.return_value = Failure.UNSUPPORTED
            self.assertEqual(qualify_identity.qualify_production(self.root, authorized=True)["status"], "unsupported")
            with self.assertRaises(FileExistsError):
                qualify_identity.qualify_production(self.root, authorized=True)
        self.assertTrue(original_attempt.is_file())
        self.assertTrue((self.root / "phase7-read.skills-disabled.used").is_file())
