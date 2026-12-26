"""Platform-independent tests of the source-only release builder."""
import hashlib
import io
from pathlib import Path
import subprocess
import tempfile
import unittest
import zipfile

from tools.build_release import digest, guard_bytes, package, source_bytes, tracked, zip_bytes


class ReleasePackagingTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.git("init", "-q")
        self.git("config", "user.name", "Synthetic")
        self.git("config", "user.email", "test@example.invalid")
        self.git("config", "core.autocrlf", "false")
        self.write("codex_quota_guard/__init__.py", '__version__ = "1.2.3"\n')
        self.write("experiments/phase5/fixture.py", "# synthetic\n")
        self.write("install-shadow.sh", "#!/bin/bash\n")
        self.git("add", ".")
        self.git("commit", "-qm", "Synthetic source")
        self.revision = self.git("rev-parse", "HEAD").strip()

    def git(self, *args):
        return subprocess.check_output(["git", "-C", str(self.root), *args], text=True, timeout=30)

    def write(self, name, text):
        path = self.root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8", newline="\n")

    def test_source_is_immutable_and_deterministic(self):
        first = source_bytes(self.revision, self.root)
        self.write("codex_quota_guard/__init__.py", "# changed worktree\n")
        self.write("private.txt", "# never packaged\n")
        self.assertEqual(source_bytes(self.revision, self.root), first)
        with zipfile.ZipFile(io.BytesIO(first)) as archive:
            self.assertEqual(sorted(archive.namelist()), [
                "codex_quota_guard/__init__.py", "experiments/phase5/fixture.py", "install-shadow.sh"
            ])
            self.assertEqual(archive.getinfo("install-shadow.sh").create_system, 3)
        with self.assertRaises(ValueError):
            tracked("HEAD", ["codex_quota_guard"], self.root)

    def test_guard_excludes_non_runtime_files(self):
        source = source_bytes(self.revision, self.root)
        with zipfile.ZipFile(io.BytesIO(guard_bytes(source))) as archive:
            self.assertEqual(archive.namelist(), ["__main__.py", "codex_quota_guard/__init__.py"])
        self.assertEqual(zip_bytes({"b": b"b", "a": b"a"}), zip_bytes({"a": b"a", "b": b"b"}))

    def test_package_pins_and_reproducibility(self):
        source = source_bytes(self.revision, self.root)
        for name in ("README.md", "LICENSE", "docs/OPERATIONS.md", "SECURITY.md", "THREAT_MODEL.md"):
            self.write(name, "Synthetic fixture\n")
        installer = (
            f"revision={self.revision}\nsource_pin={digest(source)}\nbundle={digest(guard_bytes(source))}\n"
        )
        self.write("install.sh", installer)
        self.git("add", ".")
        self.git("commit", "-qm", "Synthetic release")
        a, b = self.root / "a", self.root / "b"
        package(a, self.root)
        # Emulate Git for Windows: its archive may convert committed LF to CRLF.
        self.git("config", "core.autocrlf", "true")
        self.git("config", "core.eol", "crlf")
        self.assertEqual(source_bytes(self.revision, self.root), source)
        package(b, self.root)
        name = "cqg-1.2.3-linux-x86_64.zip"
        self.assertEqual((a / name).read_bytes(), (b / name).read_bytes())
        self.assertEqual((a / "SHA256SUMS").read_text().split()[0],
                         hashlib.sha256((a / name).read_bytes()).hexdigest())
        with zipfile.ZipFile(a / name) as archive:
            self.assertEqual(archive.read("source.zip"), source)
        self.git("config", "core.autocrlf", "false")
        self.git("config", "core.eol", "lf")
        self.write("install.sh", installer.replace(digest(source), "0" * 64))
        self.git("add", "install.sh")
        self.git("commit", "-qm", "Invalid synthetic pin")
        with self.assertRaises(ValueError):
            package(self.root / "bad", self.root)
