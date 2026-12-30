"""Exercise desktop integration after verifying the isolated upstream installation."""

import os
import runpy
import sys
from pathlib import Path
from tempfile import TemporaryDirectory

ROOT = Path(__file__).resolve().parents[1]
CORE = ROOT / "collie-core"
REQUIRED = (
    "test_desktop_upstream.py",
    "test_engine_sessions.py",
    "test_engine_governance.py",
    "test_engine_privacy.py",
    "test_runtime_usage.py",
    "test_temporary_chat.py",
)


class RequiredSuites:
    def __init__(self):
        self.pending = set(REQUIRED)

    def pytest_runtest_logreport(self, report):
        if report.when == "call" and report.passed:
            self.pending.discard(Path(report.nodeid.split("::")[0]).name)


def exercise():
    # Verify and import the installed wheel before exposing any checkout modules.
    runpy.run_path(str(ROOT / "tools/build_upstream.py"))["verify"]()
    sys.path.insert(0, str(CORE))
    import pytest
    from collie_core.engine.metadata import upstream_active

    if not upstream_active():
        raise RuntimeError("Desktop did not select the upstream engine")
    suites = RequiredSuites()
    tests = CORE / "tests/collie"
    files = {tests / name for name in REQUIRED}
    files.update(tests.glob("test_engine_*.py"))
    files.update(tests.glob("test_*_upstream.py"))
    result = pytest.main(
        ["-q", "-p", "no:cacheprovider", *map(str, sorted(files))], plugins=[suites]
    )
    if result:
        return result
    if suites.pending:
        raise RuntimeError(f"No passing test in {sorted(suites.pending)}")
    return 0


if __name__ == "__main__":
    if not sys.flags.isolated or sys.prefix == sys.base_prefix:
        raise SystemExit("Run in a dedicated venv with python -I")
    with TemporaryDirectory(dir=sys.prefix) as temp:
        for key in (
            "TMP",
            "TEMP",
            "TMPDIR",
            "HOME",
            "USERPROFILE",
            "COLLIE_HOME",
            "COLLIE_OAUTH_ROOT",
            "LOCALAPPDATA",
            "APPDATA",
            "XDG_CONFIG_HOME",
            "XDG_DATA_HOME",
        ):
            os.environ[key] = temp
        raise SystemExit(exercise())
