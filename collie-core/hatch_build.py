"""Keep the desktop package independent of the installed upstream engine."""

from pathlib import Path

from hatchling.builders.hooks.plugin.interface import BuildHookInterface


class CollieBuildHook(BuildHookInterface):
    def initialize(self, version: str, build_data: dict) -> None:
        if version == "editable" and any(
            (Path(self.root) / name).exists() for name in ("nanobot", "nanobot.py")
        ):
            raise RuntimeError("Editable checkout would shadow the installed nanobot-ai wheel.")
