"""Host-pin selection tests without accessing any production deployment."""
from pathlib import Path
import unittest
from unittest.mock import patch, MagicMock

from codex_quota_guard._files import UnsafeStore
from experiments.phase5.host_release import approved_pin


class HostPinTests(unittest.TestCase):
    def test_fresh_install_requires_reviewed_pin(self):
        with patch.object(Path, "exists", return_value=False), patch.object(Path, "is_symlink", return_value=False):
            self.assertEqual(approved_pin(Path("/synthetic"), "a" * 64), "a" * 64)
            for value in ("", "A" * 64, "invalid"):
                with self.assertRaises(UnsafeStore):
                    approved_pin(Path("/synthetic"), value)

    def test_existing_install_reuses_approval_and_refuses_a_replacement(self):
        pin, guard = "a" * 64, "b" * 64
        with (patch.object(Path, "exists", return_value=True),
              patch("experiments.phase5.host_release.ManagedDeployment") as managed,
              patch("experiments.phase5.host_release.locked"),
              patch("experiments.phase5.host_release._directory"),
              patch("experiments.phase5.host_release.read_private", return_value=MagicMock(content=b"{}")),
              patch("experiments.phase5.host_release.Release") as release):
            release.decode.return_value.files = (("python3", pin), ("guard.pyz", guard))
            managed.return_value._load.return_value = {"bootstrap": [pin, guard]}
            self.assertEqual(approved_pin(Path("/synthetic"), ""), pin)
            self.assertEqual(approved_pin(Path("/synthetic"), pin), pin)
            with self.assertRaises(UnsafeStore):
                approved_pin(Path("/synthetic"), "c" * 64)
            managed.return_value._load.return_value = {"bootstrap": [pin, "c" * 64]}
            with self.assertRaises(UnsafeStore):
                approved_pin(Path("/synthetic"), "")
