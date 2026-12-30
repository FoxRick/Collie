"""Narrow desktop APIs for engine paths, pairing and skill descriptions."""

from pathlib import Path

from nanobot.config.loader import set_config_path
from nanobot.config.paths import get_runtime_subdir
from nanobot.pairing import approve_code, deny_code, revoke
from nanobot.webui.skills_api import webui_skill_detail_payload

from .memory import SkillsLoader

__all__ = ["approve_code", "bind_home", "deny_code", "revoke", "skill_detail", "things_directory"]


def bind_home(home: Path) -> None:
    set_config_path(home / "config.json")


def things_directory() -> Path:
    return get_runtime_subdir("things")


def skill_detail(workspace: Path, name: str, *, disabled_skills: set[str]):
    loader = SkillsLoader(workspace, disabled_skills=disabled_skills)
    if not any(item["name"] == name for item in loader.list_skills(False)):
        return None
    return webui_skill_detail_payload(workspace, name, disabled_skills=disabled_skills)
