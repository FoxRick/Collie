import base64
import json
import stat
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from nanobot_sessions import inventory


class SessionInventoryTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)

    def fixture(self, key, stem=None):
        stem = stem or base64.urlsafe_b64encode(key.encode()).decode().rstrip("=")
        path = self.root / f"{stem}.jsonl"
        path.write_text(
            json.dumps({"_type": "metadata", "key": key})
            + '\n\n{"role":"user","content":"CANARY"}\n',
            encoding="utf-8",
        )
        return path

    def run_cli(self, directory):
        return subprocess.run(
            [
                sys.executable,
                Path(__file__).with_name("nanobot_sessions.py"),
                directory,
            ],
            capture_output=True,
            text=True,
            check=False,
        )

    def test_aggregate_only_no_rewrite(self):
        self.fixture("collie:CANARY-犬")
        self.fixture("telegram:CANARY", "telegram_CANARY")
        before = {p.name: p.read_bytes() for p in self.root.iterdir()}
        run = self.run_cli(self.root)
        self.assertEqual(run.returncode, 0)
        self.assertEqual(run.stderr, "")
        self.assertNotIn("CANARY", run.stdout)
        self.assertNotIn(str(self.root), run.stdout)
        result = json.loads(run.stdout)
        self.assertEqual(
            (result["files"], result["messages"], result["legacy_names"]), (2, 2, 1)
        )
        self.assertEqual(before, {p.name: p.read_bytes() for p in self.root.iterdir()})

    def test_blocks_duplicate_and_ephemeral_sessions(self):
        self.fixture("collie:a")
        self.fixture("collie:a", "collie_a")
        self.fixture("ghost:a")
        self.fixture("shared-private:b")
        result = inventory(self.root)
        self.assertEqual(result.duplicate_keys, 1)
        self.assertEqual(result.private_sessions, 2)
        self.assertEqual(result.messages, 2)
        self.assertTrue(result.needs_review)

    def test_corruption_residue_and_unexpected_paths(self):
        self.fixture("collie:x", "collie_y")
        for i, data in enumerate(
            [b"", b"[]", b"{CANARY", b"\xff", b'{"_type":"metadata"}']
        ):
            (self.root / f"{i}.jsonl").write_bytes(data)
        with self.fixture("collie:b").open("a", encoding="utf-8") as stream:
            stream.write('{"_type":"metadata","key":"collie:b"}')
        (self.root / "orphan.jsonl.tmp").touch()
        (self.root / "subdirectory.jsonl").mkdir()
        run = self.run_cli(self.root)
        self.assertEqual(run.returncode, 1)
        self.assertNotIn("CANARY", run.stdout + run.stderr)
        result = json.loads(run.stdout)
        self.assertEqual(
            (result["invalid_files"], result["unexpected_entries"]), (8, 1)
        )

    def test_linked_files_are_rejected(self):
        source = self.fixture("collie:a")
        directory = self.root.lstat()
        for attributes, links in [(0, 2), (stat.FILE_ATTRIBUTE_REPARSE_POINT, 1)]:
            linked = SimpleNamespace(
                st_mode=source.stat().st_mode,
                st_nlink=links,
                st_file_attributes=attributes,
            )
            with (
                patch.object(Path, "lstat", side_effect=[directory, linked]),
                patch.object(Path, "open") as reader,
            ):
                self.assertEqual(inventory(self.root).invalid_files, 1)
                reader.assert_not_called()

    def test_missing_directory_is_not_created_or_printed(self):
        missing = self.root / "CANARY"
        run = self.run_cli(missing)
        self.assertEqual(run.returncode, 2)
        self.assertNotIn("CANARY", run.stderr)
        self.assertFalse(missing.exists())


if __name__ == "__main__":
    unittest.main()
