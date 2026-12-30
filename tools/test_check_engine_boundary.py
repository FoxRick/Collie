import io
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path

from check_engine_boundary import check, inventory


class EngineBoundaryTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.core = Path(tmp.name)
        (self.core / "collie_core").mkdir()
        self.baseline = self.core / "baseline.txt"

    def source(self, relative, code):
        file = self.core / relative
        file.parent.mkdir(parents=True, exist_ok=True)
        file.write_text(code, encoding="utf-8")

    def test_imports_in_both_directions_and_nested_imports(self):
        self.source(
            "collie_core/storage/bridge.py",
            """
import os, nanobot as vendor
def run():
    from nanobot.tools import A as alias, B
    import nanobot.tools as tools
    from nanobot.tools import A
""",
        )
        self.source("nanobot/tools.py", "from collie_core import policy")
        self.assertEqual(
            inventory(self.core),
            {
                "collie_core/storage/bridge.py -> nanobot",
                "collie_core/storage/bridge.py -> nanobot.tools",
                "collie_core/storage/bridge.py -> nanobot.tools.A",
                "collie_core/storage/bridge.py -> nanobot.tools.B",
                "nanobot/tools.py -> collie_core.policy",
            },
        )

    def test_only_adapter_package_is_exempt(self):
        self.source("collie_core/engine/versions/latest.py", "import nanobot")
        self.source("collie_core/engine_extra/main.py", "import nanobot")
        self.source(
            "collie_core/app.py",
            """
from .nanobot import local
import nanobot_extras
from collie_core.engine import start
# import nanobot
""",
        )
        self.source("nanobot/agent.py", "import collie_core.engine")
        self.assertEqual(
            inventory(self.core),
            {
                "collie_core/engine_extra/main.py -> nanobot",
                "nanobot/agent.py -> collie_core.engine",
            },
        )

    def test_literal_dynamic_imports_without_installed_engine(self):
        self.source(
            "collie_core/main.py",
            """
__import__("nanobot.tools")
importlib.import_module("nanobot.module")
import_module(name="nanobot.session")
""",
        )
        self.assertEqual(
            inventory(self.core),
            {
                "collie_core/main.py -> nanobot.tools",
                "collie_core/main.py -> nanobot.module",
                "collie_core/main.py -> nanobot.session",
            },
        )

    def test_prune_cannot_accept_new_dependencies_even_when_others_disappear(self):
        self.baseline.write_bytes(b"a\nb\n")
        error = io.StringIO()
        with redirect_stderr(error):
            self.assertEqual(check({"a", "c"}, self.baseline, prune=True), 1)
        self.assertIn("+ c", error.getvalue())
        self.assertIn("- b", error.getvalue())
        self.assertEqual(self.baseline.read_bytes(), b"a\nb\n")

    def test_removed_entries_must_be_pruned_and_cannot_return(self):
        self.baseline.write_bytes(b"a\nb\nc\n")
        with redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()):
            self.assertEqual(check({"c", "a"}, self.baseline), 1)
            self.assertEqual(check({"c", "a"}, self.baseline, prune=True), 0)
            self.assertEqual(self.baseline.read_bytes(), b"a\nc\n")
            self.assertEqual(check({"a", "c"}, self.baseline), 0)
            self.assertEqual(check({"a", "b", "c"}, self.baseline), 1)
            self.assertEqual(check(set(), self.baseline, prune=True), 0)
            self.assertEqual(self.baseline.read_bytes(), b"")


if __name__ == "__main__":
    unittest.main()
