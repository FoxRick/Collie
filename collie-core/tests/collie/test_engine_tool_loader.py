"""Host-only tool construction under the active engine and isolated candidate."""

import os
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import patch

from nanobot.agent.tools.base import Tool
from nanobot.agent.tools.registry import ToolRegistry
from nanobot.config.schema import Config

from collie_core.engine import tool_loader


class CollieLoaderTests(TestCase):
    def setUp(self):
        home = self.enterContext(TemporaryDirectory())
        self.enterContext(patch.dict(os.environ, COLLIE_HOME=home))
        self.loop = SimpleNamespace(
            workspace=Path(home),
            tools_config=Config().tools,
            bus=None,
            sessions=None,
            subagents=object(),
            context=SimpleNamespace(timezone=None),
            tools=ToolRegistry(),
        )

    def test_real_collie_package_without_default_tools_or_plugins(self):
        # The package loader must not consult engine entry points, which
        # would allow unrelated installed extensions to load in the host.
        with patch("nanobot.agent.tools.loader.entry_points") as plugins:
            raw = tool_loader.load_collie_tools(self.loop)
        plugins.assert_not_called()
        self.assertEqual(self.loop.tools.tool_names, [])
        self.assertIsNot(raw, self.loop.tools)
        self.assertTrue(
            {"browser", "local_files", "save_thing", "load_skill"} <= set(raw.tool_names)
        )
        self.assertNotIn("call_subagent", raw.tool_names)
        for name in raw.tool_names:
            self.assertTrue(type(raw.get(name)).__module__.startswith("collie_core.tools."))
        self.assertEqual(len(raw.get_definitions()), len(raw.tool_names))

    def test_only_explicit_child_manager_is_available(self):
        manager = object()
        raw = tool_loader.load_collie_tools(self.loop, children=manager)
        self.assertIs(raw.get("call_subagent")._manager, manager)

    def test_factory_cannot_replace_another_tool(self):
        class First(Tool):
            name = "collie_test"
            description = "Synthetic"

            @property
            def parameters(self):
                return {"type": "object"}

            async def execute(self, **kwargs):
                raise AssertionError("Unexpected execution")

        class Second(First):
            pass

        with (
            patch.object(tool_loader, "_collie_classes", return_value=[First, Second]),
            self.assertRaisesRegex(ValueError, "Duplicate Collie tool"),
        ):
            tool_loader.load_collie_tools(self.loop)
        self.assertEqual(self.loop.tools.tool_names, [])

    def test_tool_import_failure_is_not_silent(self):
        with (
            patch.object(
                tool_loader, "import_module", side_effect=ImportError("missing engine API")
            ),
            self.assertRaisesRegex(ImportError, "missing engine API"),
        ):
            tool_loader.load_collie_tools(self.loop)
