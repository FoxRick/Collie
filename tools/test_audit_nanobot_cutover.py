import base64
import hashlib
import json
import tempfile
import unittest
from importlib.machinery import PathFinder
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import audit_nanobot_cutover as cutover


class AuditTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.site = self.root / "python/Lib/site-packages"

    def write(self, path, content=""):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content, encoding="utf-8")
        return path

    def wheel(self):
        records = []
        for name in [
            "__init__.py",
            "agent/loop.py",
            "providers/base.py",
            "session/manager.py",
        ]:
            path = self.write(self.site / "nanobot" / name, "raise AssertionError")
            digest = hashlib.sha256(path.read_bytes()).digest()
            records.append(
                f"nanobot/{name},sha256={base64.urlsafe_b64encode(digest).decode().rstrip('=')},20"
            )
        info = self.site / "nanobot_ai-0.5.1.dist-info"
        self.write(info / "METADATA", "Name: nanobot-ai\nVersion: 0.5.1\n")
        self.write(info / "RECORD", "\n".join(records))

    def test_record_and_untracked_code(self):
        self.wheel()
        fake = SimpleNamespace(
            flags=SimpleNamespace(isolated=True), prefix=str(self.root), base_prefix=""
        )
        with (
            patch.object(cutover, "sys", fake),
            patch("sys.path", [str(self.site)]),
            patch.object(
                cutover.util,
                "find_spec",
                side_effect=lambda name: PathFinder.find_spec(name, [str(self.site)]),
            ),
        ):
            self.assertIn("0.5.1", cutover.verify_wheel("0.5.1"))
            with self.assertRaises(ValueError):
                cutover.verify_wheel("0.5.0")
            extra = self.write(self.site / "nanobot/extra.py")
            with self.assertRaises(ValueError):
                cutover.verify_wheel("0.5.1")
            extra.unlink()
            self.write(self.site / "nanobot/agent/loop.py", "changed")
            with self.assertRaises(ValueError):
                cutover.verify_wheel("0.5.1")

    def test_stage_shadow_and_version(self):
        self.wheel()
        self.write(self.root / "collie_core/__init__.py")
        self.assertTrue(cutover.stage(self.root, "0.5.1"))
        self.assertFalse(cutover.stage(self.root, "0.5.0"))
        self.write(self.root / "nanobot/__init__.py")
        self.assertFalse(cutover.stage(self.root, "0.5.1"))

    def test_missing_inputs_block_even_without_manual_holds(self):
        with patch.object(cutover, "HOLDS", {}):
            report = cutover.audit(self.root)
        self.assertFalse(report["ready"])
        self.assertGreaterEqual(len(report["blockers"]), 6)
        self.assertNotIn(str(self.root), str(report))

    def test_pin_requires_one_hashed_requirement(self):
        path = self.root / "pin"
        line = "nanobot-ai==0.5.1"
        self.assertEqual(
            cutover.pin(self.write(path, line + ".post1 --hash=sha256:" + "a" * 64)),
            "0.5.1.post1",
        )
        for invalid in ["", line, line + " --hash=sha256:123", line + "\n" + line]:
            with self.assertRaises(ValueError):
                cutover.pin(self.write(path, invalid))
        self.assertEqual(
            cutover.pin(self.write(path, line + " \\\n --hash=sha256:" + "a" * 64)),
            "0.5.1",
        )

    def workflow(self):
        return (
            "        run: npm run smoke:packaged-core\n"
            "      - name: Audit nanobot cutover\n"
            "        if: runner.os == 'Windows'\n"
            "        working-directory: .\n"
            "        run: python -I -B tools/audit_nanobot_cutover.py --resources collie-ui/dist/win-unpacked/resources --evidence evidence\n"
        )

    def test_workflow_requires_blocking_step_in_order(self):
        step = self.workflow()
        self.assertTrue(cutover.workflow(step))
        self.assertTrue(
            cutover.workflow(step.replace("--evidence evidence", "--draft-package"))
        )
        for invalid in [
            step.replace("smoke:packaged-core", "stage:core"),
            step + "        continue-on-error: true",
            step.replace("run: python", "if: false\n        run: python"),
            step.replace(
                "run: python", "run: rm -rf dist/win-unpacked\n        run: python"
            ),
            step.replace("windows", "linux").replace("Windows", "Linux"),
            step.replace("--evidence evidence", "--evidence evidence || true"),
        ]:
            self.assertFalse(cutover.workflow(invalid))

    def record(self, directory, identity, key):
        report = self.write(directory / f"{key}.txt", f"synthetic case {key} passed")
        data = {
            **identity,
            "hold": key,
            "status": "passed",
            "reviewer": "fixture",
            "run": "run-1",
            "report_sha256": cutover.digest(report),
        }
        return self.write(directory / f"{key}.json", json.dumps(data))

    def test_invalid_evidence(self):
        identity = {"target": "windows", "version": "0.5.1", "core_sha256": "a" * 64}
        path = self.record(self.root, identity, "mcp")
        valid = path.read_text()
        for invalid in [
            "{",
            "[]",
            valid.replace("passed", "failed"),
            valid.replace("mcp", "files"),
            valid.replace("fixture", ""),
            valid.replace("windows", "linux"),
            valid.replace("0.5.1", "0.5.0"),
            '{"hold":"mcp",' + valid[1:],
        ]:
            self.write(path, invalid)
            self.assertFalse(cutover.evidence(self.root, identity))
        self.write(path, valid)
        self.write(self.root / "mcp.txt", "changed")
        self.assertFalse(cutover.evidence(self.root, identity))

    def test_source_parity_rejects_missing_changed_obsolete_and_stale_pin(self):
        bundle = self.root / "stage"
        host = self.root / "collie-core/collie_core"
        self.write(host / "__init__.py")
        self.write(host / "engine/desktop.py", "before")
        self.write(bundle / "collie_core/__init__.py")
        reviewed = "nanobot-ai==0.5.1 --hash=sha256:" + "a" * 64
        self.write(self.root / "tools/nanobot-candidate.txt", reviewed)

        def blocked(reason):
            ok, detail = cutover.source_parity(self.root, bundle)
            self.assertFalse(ok)
            self.assertIn(reason, detail)

        blocked("1 missing")
        staged = self.write(bundle / "collie_core/engine/desktop.py", "after")
        blocked("1 changed")
        self.write(staged, "before")
        blocked("pin missing")
        pin = self.write(bundle / "nanobot-candidate.txt", reviewed[:-1] + "b")
        blocked("pin changed")
        self.write(pin, reviewed)
        self.assertTrue(cutover.source_parity(self.root, bundle)[0])
        self.write(bundle / "collie_core/engine/vendored.py")
        blocked("1 obsolete")

    def test_complete_package_then_stale_evidence(self):
        resources = self.root / "collie-ui/dist/win-unpacked/resources"
        bundle = resources / "collie-core"
        self.site = bundle / "python/Lib/site-packages"
        self.wheel()
        launcher = self.write(bundle / "python/python.exe", "synthetic")
        self.write(bundle / "collie_core/__init__.py")
        self.write(self.root / "collie-core/collie_core/__init__.py")
        self.write(
            bundle / "collie_core/engine/__init__.py",
            "from .desktop import build_agent_loop",
        )
        reviewed = self.write(
            self.root / "tools/nanobot-candidate.txt",
            "nanobot-ai==0.5.1 --hash=sha256:" + "a" * 64,
        )
        self.write(
            self.root / "collie-core/collie_core/engine/__init__.py",
            "from .desktop import build_agent_loop",
        )
        self.write(
            self.root / "collie-core/pyproject.toml",
            '[project]\ndependencies=["nanobot-ai==0.5.1"]\n[tool.hatch.build.targets.wheel]\npackages=["collie_core"]',
        )
        (bundle / "nanobot-candidate.txt").write_bytes(reviewed.read_bytes())
        self.write(self.root / "collie-ui/scripts/stage-core.cjs", "stageSource()")
        self.write(self.root / ".github/workflows/release.yml", self.workflow())
        reports = self.root / "evidence"
        with (
            patch.object(cutover, "verify_wheel", return_value="fixture"),
            patch.object(cutover, "boundary", return_value=(True, "empty")),
        ):

            def run():
                return cutover.audit(self.root, resources, reports)

            result = run()
            self.assertFalse(result["ready"])
            for key in cutover.HOLDS:
                self.record(reports, result["identity"], key)
            self.assertTrue(run()["ready"])
            self.write(reports / "mcp.txt", "modified")
            self.assertEqual(list(run()["unverified"]), ["mcp"])
            self.write(launcher, "new build")
            self.assertEqual(run()["unverified"], cutover.HOLDS)
            self.write(bundle / "collie_core/engine/vendored.py")
            stale = run()
            self.assertFalse(stale["identity"])
            self.assertTrue(any("1 obsolete" in b for b in stale["blockers"]))
