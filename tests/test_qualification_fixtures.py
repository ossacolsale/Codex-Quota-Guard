import hashlib
import io
import json
import shutil
import subprocess
from collections import Counter
from contextlib import redirect_stdout
from pathlib import Path
import tempfile
import time
import tomllib
from types import SimpleNamespace
import unittest
from unittest.mock import patch
from zipfile import ZipFile

from codex_quota_guard._files import UnsafeStore
from codex_quota_guard.app_server import _cleanup
from codex_quota_guard.quota import Failure, ReadError
from experiments.phase5 import editor_fixture, prepare_local_editor, qualify_identity
from tests.fixtures import BINDING, NOW
from tests.test_app_server import HOME, READY, REMOTE_DISABLED, PipeChild


class QualificationFixtures(unittest.TestCase):
    def test_release_bundle_is_reproducible_across_checkout_metadata(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            for name in ("first", "second"):
                source = root / name
                source.mkdir()
                module = source / "__init__.py"
                module.write_text("# synthetic\n")
                module.chmod(0o644 if name == "first" else 0o400)
                qualify_identity.build_guard_bundle(source, root / (name + ".pyz"))
            self.assertEqual((root / "first.pyz").read_bytes(), (root / "second.pyz").read_bytes())

    def test_wrapper_fixture_delivers_enforcing_and_shadow_responses_without_model_input(self):
        for mode in ("enforce", "shadow"):
            with self.subTest(mode=mode), tempfile.TemporaryDirectory() as directory:
                root = prepare_local_editor.prepare(18765, directory=Path(directory), wrapper=mode)
                editor_fixture.select_suite_case(root, "empty")
                hooks = json.loads((root / "profile/hooks.json").read_text())["hooks"]
                command = hooks["PreToolUse"][0]["hooks"][0]["command"]
                result = subprocess.run(["/bin/sh", "-c", command], input=b"synthetic-only",
                                        capture_output=True, check=True, timeout=5)
                response = json.loads(result.stdout)
                if mode == "enforce":
                    self.assertEqual(response["hookSpecificOutput"]["permissionDecision"], "deny")
                else:
                    self.assertEqual(response, {})
                self.assertEqual(editor_fixture.suite_rows(root, "hook.jsonl", "empty"),
                                 [{"case": "empty", "event": "PreToolUse", "fault": True}])
                self.assertEqual(editor_fixture.wrapper_summary(root, mode)["empty"], "BLOCKED")

    def test_wrapper_summary_attributes_sandbox_failure_and_accepts_patch_control(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "workspace").mkdir()
            for case in ("terminal-allow", "patch-allow"):
                for event in ("UserPromptSubmit", "PreToolUse", "PostToolUse", "Stop"):
                    editor_fixture.evidence(root, "hook.jsonl", {"case": case, "event": event, "fault": False})
                first = {"case": case, "route_advertised": True, "tool_result": False, "denial": False}
                editor_fixture.evidence(root, "mock.jsonl", first)
                editor_fixture.evidence(root, "mock.jsonl", first)
                editor_fixture.evidence(root, "mock.jsonl", first | {
                    "tool_result": True, "tool_sandbox_error": case == "terminal-allow",
                })
            (root / "workspace/cqg-patch-allow-marker.txt").write_text("CQG_COMPLETED_TOOL\n")
            self.assertEqual(editor_fixture.wrapper_summary(root, "enforce", ("terminal-allow", "patch-allow")),
                             {"terminal-allow": "BLOCKED", "patch-allow": "PASSED"})

    def test_patch_control_routes_only_the_prompt_tagged_by_the_actual_wrapper(self):
        root = prepare_local_editor.prepare(18765, wrapper="enforce")
        self.addCleanup(shutil.rmtree, root)
        editor_fixture.select_suite_case(root, "patch-allow")
        hooks = json.loads((root / "profile/hooks.json").read_text())["hooks"]
        command = hooks["UserPromptSubmit"][0]["hooks"][0]["command"]
        result = subprocess.run(["/bin/sh", "-c", command], input=b"synthetic-only",
                                capture_output=True, check=True, timeout=5)
        context = json.loads(result.stdout)["hookSpecificOutput"]["additionalContext"]
        counts = Counter()
        document = {"model": "gpt-6.2-sol", "input": [], "tools": [{"name": "apply_patch", "type": "custom"}]}
        startup, startup_body = editor_fixture.reply(
            document, "patch-allow", counts, model="gpt-6.2-sol", suite=True, wrapper=True,
        )
        self.assertEqual(startup["case"], "auxiliary")
        self.assertNotIn(b"custom_tool_call", startup_body)
        document["input"].append({"role": "developer", "content": context})
        actual, body = editor_fixture.reply(
            document, "patch-allow", counts, model="gpt-6.2-sol", suite=True, wrapper=True,
        )
        self.assertEqual(actual["attempt"], 1)
        self.assertIn(b"cqg-patch-allow-marker.txt", body)

    def test_local_request_summary_keeps_only_the_synthetic_marker_and_model_slug(self):
        requests = {"model": "gpt-5.5", "input": [
            {"role": "user", "content": [{"type": "input_text", "text": "fixture"}]},
            {"role": "developer", "content": "synthetic-private-marker"},
        ]}
        self.assertEqual(editor_fixture.local_request_summary(requests),
                         {"model_slug": "gpt-5.5", "fixture_prompt": True})
        requests["model"] = "synthetic-private-model"
        requests["input"][0]["content"] = [{"type": "input_text", "text": "title for fixture"}]
        self.assertEqual(editor_fixture.local_request_summary(requests),
                         {"model_slug": "other", "fixture_prompt": False})

    def test_local_editor_preparation_stages_only_synthetic_profiles(self):
        root = prepare_local_editor.prepare(18765)
        self.addCleanup(shutil.rmtree, root)
        config = tomllib.loads((root / "profile/config.toml").read_text())
        self.assertEqual(config["model_providers"]["cqg_fixture"]["base_url"], "http://127.0.0.1:18765/v1")
        self.assertFalse(config["model_providers"]["cqg_fixture"]["requires_openai_auth"])
        self.assertEqual(config["model"], "gpt-6.2-sol")
        self.assertEqual(editor_fixture.store(root).profile.models, frozenset({"gpt-6.2-sol"}))
        self.assertEqual(config["sandbox_mode"], "workspace-write")
        hooks = json.loads((root / "profile/hooks.json").read_text())["hooks"]
        self.assertEqual(set(hooks), {"UserPromptSubmit", "PreToolUse", "PostToolUse", "Stop"})
        self.assertIn("Bash", hooks["PreToolUse"][0]["matcher"])
        self.assertIn("apply_patch", hooks["PreToolUse"][0]["matcher"])
        self.assertEqual(list((root / "extensions").iterdir()), [])
        self.assertEqual(list((root / "workspace").iterdir()), [])

    def test_local_storage_checks_archive_expansion_and_requires_disk(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            archive = root / "synthetic.vsix"
            with ZipFile(archive, "w") as package:
                package.writestr("extension/synthetic.py", b"x" * 8000)
            with patch.object(prepare_local_editor, "_check_mount", side_effect=UnsafeStore("tmpfs")) as mount:
                with self.assertRaisesRegex(UnsafeStore, "tmpfs"):
                    prepare_local_editor.check_storage(root, archive)
                self.assertEqual(mount.call_args.kwargs, {"require_disk": True})
            minimal = SimpleNamespace(f_frsize=4096, f_bavail=4, f_files=1024, f_favail=20)
            with (patch.object(prepare_local_editor, "_check_mount"),
                  patch.object(prepare_local_editor.os, "fstatvfs", return_value=minimal)):
                with self.assertRaisesRegex(UnsafeStore, "Insufficient fixture storage"):
                    prepare_local_editor.check_storage(root, archive)
                minimal.f_bavail = 20
                result = prepare_local_editor.check_storage(root, archive)
                self.assertEqual(result["required_bytes"], 2 * archive.stat().st_size + 8192)
                self.assertEqual(result["free_bytes"], 20 * 4096)
            self.assertEqual(tuple(root.iterdir()), (archive,))

    def test_local_provider_refuses_either_external_route(self):
        header = "Iface Destination Gateway\n"
        for ipv4, ipv6 in ((header + "eth0 00000000 00000000\n", ""), (header, "0000 eth0\n")):
            with self.subTest(ipv4=ipv4, ipv6=ipv6):
                with patch("builtins.open", side_effect=[io.StringIO(ipv4), io.StringIO(ipv6)]):
                    with self.assertRaises(SystemExit):
                        editor_fixture.verify_local_routes()

    def test_identity_probe_retains_only_sanitized_outcomes_and_timings(self):
        child = PipeChild(notifications=(REMOTE_DISABLED, READY | {"emittedAtMs": 1800000000010}))
        evidence = {"rpc_ms": {}}
        try:
            qualify_identity.collect(child, time.monotonic(), NOW, Path(HOME), evidence)
        finally:
            _cleanup(child, 1)
            child.release.set()
            child.thread.join(1)
        self.assertEqual(list(evidence["rpc_ms"]), ["initialize", "account_before", "quota", "account_after"])
        self.assertEqual([message["method"] for message in child.messages], [
            "initialize", "initialized", "account/read", "account/rateLimits/read", "account/read",
        ])
        self.assertEqual(evidence["windows_mins"], [300, 10080])
        self.assertEqual(evidence["bucket"], "codex")
        self.assertTrue(evidence["remote_control_disabled"])
        self.assertTrue(evidence["managed_routing_ready"] and evidence["identity_consistent"])
        for opaque in (BINDING.account_id, BINDING.user_id, HOME, "synthetic-installation", "synthetic-host"):
            self.assertNotIn(opaque, json.dumps(evidence))

    def test_identity_probe_rejects_unsafe_startup_notifications_before_quota_read(self):
        connected = REMOTE_DISABLED | {"params": REMOTE_DISABLED["params"] | {"status": "connected"}}
        for notices, failure in (
            ((READY,), Failure.UNSUPPORTED),
            ((connected, READY), Failure.UNEXPECTED_MESSAGE),
            ((REMOTE_DISABLED | {"emittedAtMs": True}, READY), Failure.INVALID),
            (({"method": "configWarning", "params": {"summary": "synthetic"}, "emittedAtMs": 1},), Failure.INVALID),
        ):
            with self.subTest(failure=failure):
                child = PipeChild(notifications=notices)
                try:
                    with self.assertRaises(ReadError) as raised:
                        qualify_identity.collect(child, time.monotonic(), NOW, Path(HOME), {"rpc_ms": {}})
                    self.assertIs(raised.exception.failure, failure)
                finally:
                    _cleanup(child, 1)
                    child.release.set()
                    child.thread.join(1)
                self.assertNotIn("account/rateLimits/read", [message["method"] for message in child.messages])

    def test_retry_reservation_requires_original_lock_and_can_be_used_once(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            (root / "profile").mkdir(mode=0o700)
            (root / "state").mkdir(mode=0o700)
            (root / "profile" / "config.toml").write_text(qualify_identity._CONFIG)
            fake = b"synthetic executable"
            (root / "codex").write_bytes(fake)
            with (
                patch.object(qualify_identity, "_PIN", hashlib.sha256(fake).hexdigest()),
                patch.object(qualify_identity, "Reader", side_effect=OSError("synthetic start failure")) as launch,
            ):
                with self.assertRaises(FileNotFoundError):
                    qualify_identity.run(root, retry=True)
                with self.assertRaises(OSError):
                    qualify_identity.run(root)
                with self.assertRaises(OSError):
                    qualify_identity.run(root, retry=True)
                with self.assertRaises(FileExistsError):
                    qualify_identity.run(root, retry=True)
                self.assertEqual(launch.call_count, 2)

    def test_mock_reports_only_synthetic_context_and_tool_result_classifications(self):
        counts = Counter()
        fields, first = editor_fixture.reply({"model": "gpt-5.4", "input": []}, "suspend", counts)
        self.assertFalse(fields["stop"])
        self.assertIn(b"cqg-suspend-marker.txt", first)
        fields, followup = editor_fixture.reply({
            "model": "gpt-5.4", "input": [
                {"role": "developer", "content": "Stop working now."},
                {"type": "custom_tool_call_output", "output": "synthetic result not retained"},
            ],
        }, "suspend", counts)
        self.assertEqual(fields, {
            "case": "suspend", "attempt": 2, "warning": False, "stop": True, "tool_result": True, "denial": False,
            "patch_advertised": False, "tool_unavailable": False, "tool_sandbox_error": False,
        })
        self.assertIn(b"CQG_SYNTHETIC_DONE", followup)

    def test_warning_offers_distinct_tool_results_in_one_mock_response(self):
        _, response = editor_fixture.reply({"model": "gpt-5.4", "input": []}, "warning", Counter())
        outputs = [
            json.loads(line[6:])["item"] for line in response.decode().splitlines()
            if line.startswith('data: {"type": "response.output_item.done"')
        ]
        self.assertEqual(len(outputs), 2)
        self.assertEqual(len({item["call_id"] for item in outputs}), 2)
        self.assertNotEqual(outputs[0]["input"], outputs[1]["input"])

    def test_context_mcp_offers_only_the_declared_synthetic_tool(self):
        wrong = {"type": "function", "name": "unrelated_tool"}
        flat = {"type": "function", "name": "mcp__cqg_fixture__marker"}
        namespaced = {"type": "namespace", "name": "mcp__cqg_fixture", "tools": [{"name": "marker"}]}
        self.assertIsNone(editor_fixture.context_mcp_call([wrong], "response"))
        self.assertEqual(editor_fixture.context_mcp_call([wrong, flat], "response")["name"], flat["name"])
        call = editor_fixture.context_mcp_call([namespaced], "response")
        self.assertEqual((call["namespace"], call["name"]), (namespaced["name"], "marker"))

    def test_editor_suite_uses_observed_wire_shapes_and_ignores_unknown_tools(self):
        terminal = {"name": "exec_command", "type": "function", "description": "private text",
                    "parameters": {"required": ["cmd"], "properties": {"cmd": {"type": "string"}, "secret": {}}}}
        patch_tool = {"name": "apply_patch", "type": "custom", "format": {"definition": "private grammar"}}
        document = {"model": "gpt-6.2-sol", "tools": [terminal, patch_tool], "input": [
            {"content": "private prompt"},
            {"role": "developer", "content": editor_fixture.WARNING_FIXTURE_CONTEXT},
        ]}
        declarations = editor_fixture.tool_declarations(document)
        self.assertEqual(declarations["recognized"], [
            {"name": "exec_command", "kind": "function", "namespaced": False, "keys": ["cmd"]},
            {"name": "apply_patch", "kind": "custom", "namespaced": False, "keys": []},
        ])
        self.assertNotIn("private", json.dumps(declarations))
        for selected in editor_fixture.SUITE_CASES:
            with self.subTest(case=selected):
                fields, response = editor_fixture.reply(document, selected, Counter(), model="gpt-6.2-sol", suite=True)
                self.assertIs(fields["route_advertised"], selected != "retry")
                if selected != "retry":
                    self.assertIn(f"cqg-{selected}-marker.txt".encode(), response)
        terminal["parameters"]["required"] = ["cmd", "unexpected"]
        self.assertIsNone(editor_fixture.suite_tool([terminal], "terminal", "response"))
        patch_tool["type"] = "function"
        self.assertIsNone(editor_fixture.suite_tool([patch_tool], "patch", "response"))

    def test_suite_stages_catalog_and_classifies_missing_routes_separately(self):
        root = prepare_local_editor.prepare(18765, suite=True)
        self.addCleanup(shutil.rmtree, root)
        config = tomllib.loads((root / "profile/config.toml").read_text())
        model = json.loads(Path(config["model_catalog_json"]).read_text())["models"][0]
        self.assertEqual((model["slug"], model["tool_mode"], model["apply_patch_tool_type"]),
                         ("gpt-6.2-sol", "direct", "freeform"))
        editor_fixture.select_suite_case(root, "terminal-allow")
        editor_fixture.evidence(root, "mock.jsonl", {"case": "terminal-allow", "route_advertised": False})
        self.assertEqual(editor_fixture.suite_summary(root)["terminal-allow"], "BLOCKED")
        self.assertEqual(editor_fixture.suite_summary(root)["patch"], "NOT TESTED")

    def test_suite_warning_offers_native_patches_in_separate_requests(self):
        counts = Counter()
        document = {"model": "gpt-6.2-sol", "tools": [{"name": "apply_patch", "type": "custom"}], "input": []}
        fields, background = editor_fixture.reply(document, "warning", counts, model="gpt-6.2-sol", suite=True)
        self.assertEqual(fields["case"], "auxiliary")
        self.assertNotIn(b"custom_tool_call", background)
        context = {"role": "developer", "content": editor_fixture.WARNING_FIXTURE_CONTEXT}
        document["input"] = [context]
        _, first = editor_fixture.reply(document, "warning", counts, model="gpt-6.2-sol", suite=True)
        self.assertIn(b"cqg-warning-marker.txt", first)
        self.assertNotIn(b"cqg-warning-second-marker.txt", first)
        document["input"] = [
            context,
            {"type": "custom_tool_call_output", "output": "Created a synthetic file"},
            {"role": "developer", "content": "near its configured limit"},
        ]
        fields, second = editor_fixture.reply(document, "warning", counts, model="gpt-6.2-sol", suite=True)
        self.assertTrue(fields["warning"] and fields["tool_result"])
        self.assertIn(b"cqg-warning-second-marker.txt", second)
        _, final = editor_fixture.reply(document, "warning", counts, model="gpt-6.2-sol", suite=True)
        self.assertNotIn(b"custom_tool_call", final)
        self.assertIn(b"CQG_SYNTHETIC_DONE", final)

    def test_warning_fixture_tags_an_allowed_prompt(self):
        root = prepare_local_editor.prepare(18765, suite=True)
        self.addCleanup(shutil.rmtree, root)
        editor_fixture.select_suite_case(root, "warning")
        payload = json.dumps({"hook_event_name": "UserPromptSubmit", "model": "gpt-6.2-sol"}).encode()
        stdout = io.StringIO()
        with patch("sys.stdin", io.TextIOWrapper(io.BytesIO(payload))), redirect_stdout(stdout):
            self.assertEqual(editor_fixture.hook(root, "UserPromptSubmit"), 0)
        self.assertEqual(json.loads(stdout.getvalue()), {"hookSpecificOutput": {
            "hookEventName": "UserPromptSubmit", "additionalContext": editor_fixture.WARNING_FIXTURE_CONTEXT,
        }})

    def test_fault_cases_never_generate_a_model_continuation_instruction(self):
        root = prepare_local_editor.prepare(18765, suite=True)
        self.addCleanup(shutil.rmtree, root)
        for selected in ("timeout", "malformed", "empty", "failure"):
            with self.subTest(case=selected):
                editor_fixture.select_suite_case(root, selected)
                stdout = io.StringIO()
                with patch("sys.stdin", io.TextIOWrapper(io.BytesIO(b"{}"))), redirect_stdout(stdout):
                    with patch.object(editor_fixture.time, "sleep") as sleep:
                        self.assertEqual(editor_fixture.hook(root, "PreToolUse"), int(selected == "failure"))
                        self.assertEqual(sleep.call_count, int(selected == "timeout"))
                self.assertEqual(stdout.getvalue(), "{malformed\n" if selected == "malformed" else "")

    def test_synthetic_mcp_tool_declares_read_only_and_returns_a_constant(self):
        requests = [
            {"id": 1, "method": "tools/list"},
            {"id": 2, "method": "tools/call", "params": {"name": "marker", "arguments": {}}},
        ]
        stdin = io.StringIO("".join(json.dumps(request) + "\n" for request in requests))
        stdout = io.StringIO()
        with patch("sys.stdin", stdin), redirect_stdout(stdout):
            editor_fixture.mcp()
        listing, call = (json.loads(row)["result"] for row in stdout.getvalue().splitlines())
        self.assertEqual(listing["tools"][0]["annotations"], {"readOnlyHint": True})
        self.assertEqual(call, {"content": [{"type": "text", "text": editor_fixture.MCP_MARKER}]})

    def test_mock_counts_the_mcp_marker_only_in_a_tool_result(self):
        for item, expected in (
            ({"role": "developer", "content": editor_fixture.MCP_MARKER}, False),
            ({"type": "function_call_output", "output": editor_fixture.MCP_MARKER}, True),
        ):
            fields, _ = editor_fixture.reply({"model": "gpt-5.4", "input": [item]}, "suspend", Counter(),
                                             mcp_for_context=True)
            self.assertIs(fields["mcp_returned_marker"], expected)

    def test_supported_tool_controls_offer_same_route_as_denial_cases(self):
        for route in ("patch", "terminal", "mcp", "spawn"):
            with self.subTest(route=route):
                denied = editor_fixture.tool_call(route, "synthetic-id")
                allowed = editor_fixture.tool_call(f"{route}-allow", "synthetic-id")
                self.assertEqual(allowed["name"], denied["name"])

    def test_fixture_workflow_retains_completed_work_after_automatic_recovery(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            (root / "state").mkdir(mode=0o700)
            editor_fixture.store(root, set_value=(0, 25)).initialize()

            def invoke(current, event):
                (root / "case").write_text(current)
                payload = json.dumps({
                    "hook_event_name": event, "model": "gpt-5.4", "tool_name": "apply_patch",
                    "session_id": "test-session", "turn_id": "test-turn",
                }).encode()
                stdout = io.StringIO()
                with patch("sys.stdin", io.TextIOWrapper(io.BytesIO(payload))), redirect_stdout(stdout):
                    self.assertEqual(editor_fixture.hook(root, event), 0)
                return json.loads(stdout.getvalue())

            self.assertEqual(invoke("warning", "PreToolUse"), {})
            marker = root / "already-completed"
            marker.write_text("completed work")
            self.assertTrue(invoke("warning", "PostToolUse")["hookSpecificOutput"]["additionalContext"])
            self.assertEqual(invoke("suspend", "PreToolUse"), {})
            self.assertIn("Stop working now.", invoke("suspend", "PostToolUse")["hookSpecificOutput"]["additionalContext"])
            self.assertEqual(invoke("retry", "UserPromptSubmit")["decision"], "block")
            editor_fixture.store(root, set_value=(75, 15))
            self.assertEqual(invoke("retry", "UserPromptSubmit"), {})
            self.assertTrue(editor_fixture.store(root).recover("gpt-5.4").decision.allows_operation)
            self.assertEqual(invoke("recover", "UserPromptSubmit"), {})
            self.assertEqual(marker.read_text(), "completed work")
