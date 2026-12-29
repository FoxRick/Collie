"""Guard against shadowing or drift between candidate and desktop installs."""

import tomllib
from pathlib import Path

from collie_core.engine.metadata import engine_info


def test_installed_engine_matches_reviewed_pin():
    core = Path(__file__).resolve().parents[1]
    assert not (core / "nanobot").exists()
    project = tomllib.loads((core / "pyproject.toml").read_text(encoding="utf-8"))["project"]
    info = engine_info()
    assert info["source"] == "upstream"
    pin = f"nanobot-ai=={info['version']}"
    assert pin in project["dependencies"]
    assert pin in (core.parent / "tools/nanobot-candidate.txt").read_text().split()
