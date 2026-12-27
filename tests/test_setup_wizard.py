"""Offline regression tests of guided installation; no real package managers or login."""

from contextlib import contextmanager, redirect_stdout
import hashlib
import io
import os
import tempfile
from pathlib import Path
import tarfile
import unittest
from unittest.mock import MagicMock, patch

from codex_quota_guard._files import UnsafeStore
from experiments.phase5 import host_provenance as hp, setup_wizard as wizard


class PackageEvidenceTests(unittest.TestCase):
    def test_exact_package_version_architecture_and_strong_pin(self):
        pin = "a" * 64
        stanza = f"Package: python3.14\nVersion: 1:3.14.4-1\nArchitecture: amd64\nSHA256: {pin}\n"
        self.assertEqual(hp.deb_digest(stanza, "python3.14", "1:3.14.4-1", "amd64"), pin)
        for data, ver, arch in (
            (stanza, "3.14.4-1", "amd64"),
            (stanza, "1:3.14.4-1", "arm64"),
            (stanza.replace("SHA256", "MD5sum"), "1:3.14.4-1", "amd64"),
            (stanza + "\n" + stanza.replace(pin, "b" * 64), "1:3.14.4-1", "amd64"),
        ):
            with self.assertRaises(hp.EvidenceUnavailable):
                hp.deb_digest(data, "python3.14", ver, arch)

    def test_tar_extracts_digest_only_rejects_link_and_duplicate(self):
        target = Path("/usr/bin/python3.14")
        def payload(kind=None, duplicate=False):
            out = io.BytesIO()
            with tarfile.open(fileobj=out, mode="w") as archive:
                for _ in range(2 if duplicate else 1):
                    member = tarfile.TarInfo("./usr/bin/python3.14")
                    if kind:
                        member.type = kind
                        member.linkname = "/outside"
                        archive.addfile(member)
                    else:
                        member.size = 3
                        archive.addfile(member, io.BytesIO(b"abc"))
            return out.getvalue()
        self.assertEqual(hp.tar_digest(payload(), target), hashlib.sha256(b"abc").hexdigest())
        for data in (payload(tarfile.SYMTYPE), payload(tarfile.LNKTYPE), payload(duplicate=True)):
            with self.assertRaises(hp.EvidenceUnavailable):
                hp.tar_digest(data, target)

    def test_pacman_manifest_strong_digest_only(self):
        target = Path("/usr/bin/python3.14")
        line = "./usr/bin/python3.14 type=file sha256digest=" + "a" * 64
        self.assertEqual(hp.mtree_digest(line, target), "a" * 64)
        for data in (line.replace("sha256digest", "md5digest"), line.replace("type=file", "type=link"),
                     line + "\n" + line, line.replace("python3.14", "python3.13")):
            with self.assertRaises(hp.EvidenceUnavailable):
                hp.mtree_digest(data, target)

    def test_apt_refuses_untrusted_indexes(self):
        with patch.object(hp, "root_path"), patch.object(hp, "text", side_effect=[
            "python3.14-minimal:amd64: /usr/bin/python3.14\n",
            "python3.14-minimal\t3.14.4-1\tamd64\tinstall ok installed",
            "Identifier: Packages\nTrusted: no\nFilename: /var/lib/apt/lists/synthetic\n",
        ]) as query:
            with self.assertRaisesRegex(hp.EvidenceUnavailable, "trusted"):
                hp.apt_pin(Path("/usr/bin/python3.14"), Path("/synthetic"))
            self.assertEqual(query.call_count, 3)

    def test_system_pin_uses_package_evidence_and_checks_actual_executable(self):
        with (patch.object(hp, "root_path"), patch.object(Path, "is_file", return_value=True),
              patch.object(hp, "pacman_pin", return_value="a" * 64),
              patch.object(hp, "pinned_file") as verify):
            interpreter = Path("/usr/bin/python3.14")
            self.assertEqual(hp.system_pin(interpreter, Path("/synthetic")), "a" * 64)
            verify.assert_called_once_with(interpreter, "a" * 64, elf=True)
            verify.side_effect = UnsafeStore("changed")
            with self.assertRaises(UnsafeStore):
                hp.system_pin(interpreter, Path("/synthetic"))


class GuidedSetupTests(unittest.TestCase):
    def test_default_profile_is_private_and_never_rewritten(self):
        with tempfile.TemporaryDirectory() as work:
            home = Path(work)

            @contextmanager
            def directory(path, **kwargs):
                fd = os.open(path, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
                try:
                    yield fd
                finally:
                    os.close(fd)

            with patch.object(wizard, "_directory", side_effect=directory), patch.object(wizard.ReaderProfile, "inspect"):
                reader = wizard.ensure_default_reader(home)
                config = reader / "config.toml"
                self.assertEqual(config.read_bytes(), wizard._QUALIFICATION_READER_CONFIG)
                self.assertEqual(reader.stat().st_mode & 0o777, 0o700)
                self.assertEqual(config.stat().st_mode & 0o777, 0o600)
                config.write_text("changed")
                self.assertEqual(wizard.ensure_default_reader(home), reader)
                self.assertEqual(config.read_text(), "changed")

    def test_confirmed_install_delegates_to_existing_staging_and_activation(self):
        home, source, release = map(Path, ("/synthetic/home", "/synthetic/source", "/synthetic/release"))
        reader = home / ".local/state/cqg-reader"
        vsix = release / "codex.vsix"
        with (patch.object(wizard, "system_pin", return_value="a" * 64),
              patch.object(wizard, "verified_vsix", return_value=vsix),
              patch.object(wizard, "_directory"), patch.object(wizard, "Service"),
              patch.object(wizard, "_require_idle"), patch.object(Path, "exists", return_value=False),
              patch.object(Path, "is_symlink", return_value=False),
              patch.object(wizard, "ensure_default_reader", return_value=reader) as prepare,
              patch.object(wizard.subprocess, "run") as run, patch.object(wizard.sys.stdin, "isatty", return_value=True),
              patch("builtins.input", return_value="y"), redirect_stdout(io.StringIO())):
            wizard.first_install(home, source, release, "a" * 40, "b" * 64, "install", "", "", "")
            prepare.assert_called_once_with(home)
            self.assertEqual(run.call_count, 2)
            self.assertIn("--guided-login", run.call_args_list[0].args[0])
            self.assertIn(str(reader), run.call_args_list[0].args[0])
            self.assertIn(str(vsix), run.call_args_list[0].args[0])
            self.assertIn("experiments.phase5.install_linux", run.call_args_list[1].args[0][5])

    def test_vsix_only_accepts_pinned_archive(self):
        home, release, root = map(Path, ("/synthetic/home", "/synthetic/release", "/synthetic/root"))
        correct = release / "codex.vsix"

        @contextmanager
        def verify(path, pin):
            self.assertEqual(pin, wizard._QUALIFICATION_VSIX)
            if path != correct:
                raise UnsafeStore("wrong")
            yield 1

        with patch.object(wizard, "pinned_file", side_effect=verify):
            self.assertEqual(wizard.verified_vsix(home, release, root), correct)
            with self.assertRaises(UnsafeStore):
                wizard.verified_vsix(home, release, root, "/synthetic/other.vsix")

    def test_plan_never_prepares_profile_or_launches_any_installation(self):
        with (patch.object(wizard, "system_pin", side_effect=UnsafeStore("no evidence")),
              patch.object(wizard, "verified_vsix", side_effect=UnsafeStore("no archive")),
              patch.object(wizard, "_directory"), patch.object(wizard, "Service"),
              patch.object(wizard, "_require_idle"), patch.object(Path, "exists", return_value=False),
              patch.object(Path, "is_symlink", return_value=False),
              patch.object(wizard, "ensure_default_reader") as prepare,
              patch.object(wizard.subprocess, "run") as run, patch("builtins.input") as ask,
              redirect_stdout(io.StringIO()) as output):
            wizard.first_install(Path("/synthetic/home"), Path("/synthetic/source"), Path("/synthetic/release"),
                                 "a" * 40, "b" * 64, "--plan", "", "", "")
            prepare.assert_not_called()
            run.assert_not_called()
            ask.assert_not_called()
            self.assertIn("Preview only", output.getvalue())

    def test_unavailable_evidence_fails_before_any_profile_or_prompt(self):
        with (patch.object(wizard, "system_pin", side_effect=UnsafeStore("no evidence")),
              patch.object(wizard, "verified_vsix", side_effect=UnsafeStore("no archive")),
              patch.object(wizard, "_directory"), patch.object(wizard, "Service"),
              patch.object(wizard, "_require_idle"), patch.object(Path, "exists", return_value=False),
              patch.object(Path, "is_symlink", return_value=False),
              patch.object(wizard, "ensure_default_reader") as prepare,
              patch.object(wizard.subprocess, "run") as run, patch("builtins.input") as ask,
              redirect_stdout(io.StringIO())):
            with self.assertRaises(UnsafeStore):
                wizard.first_install(Path("/synthetic/home"), Path("/synthetic/source"), Path("/synthetic/release"),
                                     "a" * 40, "b" * 64, "install", "", "", "")
            prepare.assert_not_called()
            run.assert_not_called()
            ask.assert_not_called()

    def test_login_runs_only_verified_native_with_empty_credential_environment(self):
        release = MagicMock(runtime=wizard._QUALIFICATION_PAIR[2])
        release.files = [("native/codex", "a" * 64)]
        with (patch.object(wizard, "_directory"), patch.object(wizard, "read_private"),
              patch.object(wizard, "strict_loads"), patch.object(wizard.Release, "decode", return_value=release),
              patch.object(wizard.ReaderProfile, "inspect"), patch.object(wizard, "_reader_lease"),
              patch.object(wizard, "pinned_file") as verify,
              patch.object(wizard.subprocess, "run", side_effect=[
                  MagicMock(returncode=1), MagicMock(returncode=0), MagicMock(returncode=0)
              ]) as run, redirect_stdout(io.StringIO())):
            verify.return_value.__enter__.return_value = 19
            wizard.login(Path("/synthetic/root"), Path("/synthetic/reader"), ask=lambda _: "d")
            self.assertEqual(run.call_args_list[1].args[0][-2:], ["login", "--device-auth"])
            for call in run.call_args_list:
                self.assertEqual(call.kwargs["executable"], "/proc/self/fd/19")
                self.assertEqual(call.kwargs["env"]["CODEX_HOME"], "/synthetic/reader")
                self.assertNotIn("OPENAI_API_KEY", call.kwargs["env"])
                self.assertEqual(call.kwargs["pass_fds"], (19,))
            release.verify.assert_called_once()


if __name__ == "__main__":
    unittest.main()
