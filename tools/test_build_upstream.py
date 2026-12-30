"""Offline packaging checks using synthetic engine payloads."""

import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from zipfile import ZipFile

import build_upstream as candidate


class UpstreamPackagingTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.site = Path(temporary.name).resolve()
        self.wheel = self.site / "engine.whl"
        with ZipFile(self.wheel, "w") as archive:
            archive.writestr("nanobot/__init__.py", b"")
            archive.writestr("nanobot/native.dll", b"reviewed")
            archive.writestr("nanobot_ai.dist-info/licenses/LICENSE", b"MIT")
            archive.extractall(self.site)

    def test_payload_rejects_replaced_native_file(self):
        candidate.check_payload(self.wheel, self.site)
        (self.site / "nanobot/native.dll").write_bytes(b"modified")
        with self.assertRaisesRegex(RuntimeError, "Changed upstream file"):
            candidate.check_payload(self.wheel, self.site)

    def test_payload_rejects_overlaid_fork(self):
        (self.site / "nanobot/legacy.py").touch()
        with self.assertRaisesRegex(RuntimeError, "Unexpected upstream file"):
            candidate.check_payload(self.wheel, self.site)

    def test_unreviewed_wheel_is_rejected(self):
        wheels = self.site / "wheels"
        wheels.mkdir()
        (wheels / "nanobot_ai-1-any.whl").write_bytes(b"changed")
        pin = self.site / "pin.txt"
        pin.write_text("nanobot-ai==1 --hash=sha256:" + "0" * 64)
        with (
            patch.dict(candidate.CONFIG["project"], dependencies=["nanobot-ai==1"]),
            patch.object(candidate, "ENV", self.site),
            patch.object(candidate, "PIN", pin),
            self.assertRaisesRegex(RuntimeError, "Unreviewed"),
        ):
            candidate.reviewed_wheel()

    def test_install_resolves_app_and_test_dependencies_without_checkout(self):
        with (
            patch.object(candidate, "reviewed_wheel", return_value=(self.wheel, "1", "digest")),
            patch.object(candidate.subprocess, "run") as run,
        ):
            candidate.install()
        download, install, check = [call.args[0] for call in run.call_args_list]
        self.assertIn("--require-hashes", download)
        self.assertIn(str(self.wheel), install)
        project = candidate.CONFIG["project"]
        self.assertTrue(set(project["dependencies"]).issubset(install))
        self.assertTrue(set(project["optional-dependencies"]["dev"]).issubset(install))
        self.assertNotIn("-e", install)
        self.assertNotIn(str(candidate.CORE), install)
        self.assertEqual(check[-1], "check")

    def test_stage_rejects_shadow_before_import(self):
        with (
            patch.object(candidate, "reviewed_wheel", return_value=(self.wheel, "1", "digest")),
            patch.object(candidate.sys, "prefix", str(self.site / "python")),
            # The synthetic prefix has no CPython build metadata. Avoid
            # initializing POSIX sysconfig through the empty search path.
            patch.object(candidate.sysconfig, "get_path", return_value=str(self.site)),
            patch.object(candidate.sys, "path", []),
            self.assertRaisesRegex(RuntimeError, "shadows upstream"),
        ):
            candidate.verify(self.site)

    def test_standard_wheel_excludes_fork(self):
        target = candidate.CONFIG["tool"]["hatch"]["build"]["targets"]["wheel"]
        self.assertEqual(target["packages"], ["collie_core"])
        pin = candidate.PIN.read_text(encoding="utf-8")
        lock = candidate.LOCK.read_text(encoding="utf-8").splitlines()
        (engine,) = [line for line in lock if line.startswith("nanobot-ai==")]
        requirement, digest = engine.split()
        self.assertIn(requirement, candidate.CONFIG["project"]["dependencies"])
        self.assertIn(requirement + " ", pin)
        self.assertIn(digest, pin)

    def test_windows_production_uses_only_hash_locked_wheels(self):
        lock = self.site / "lock.txt"
        lock.write_text("nanobot-ai==1 --hash=sha256:digest")
        with (
            patch.object(candidate.sys, "platform", "win32"),
            patch.object(candidate.sys, "version_info", (3, 12)),
            patch.object(candidate.sysconfig, "get_platform", return_value="win-amd64"),
            patch.object(candidate, "LOCK", lock),
            patch.object(candidate, "reviewed_wheel", return_value=(self.wheel, "1", "digest")),
            patch.object(candidate.subprocess, "run") as run,
        ):
            candidate.install(production=True)
        install = run.call_args_list[1].args[0]
        self.assertEqual(install[-4:], ["--only-binary=:all:", "--require-hashes", "-r", str(lock)])
