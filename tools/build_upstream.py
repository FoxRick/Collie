"""Run from a fresh collie-core/.venv or .venv-next with python -I.

--install resolves app and test dependencies without installing Collie.
--install --production uses a platform-specific wheel hash lock.
--build checks the standard Collie wheel. --stage checks the bundled interpreter.
"""

import argparse
import hashlib
import platform
import re
import subprocess
import sys
import sysconfig
from importlib.metadata import distributions
from importlib.util import find_spec
from pathlib import Path
from zipfile import ZipFile

import tomllib

ROOT = Path(__file__).resolve().parents[1]
CORE = ROOT / "collie-core"
LOCAL = ROOT / ".venv-next"
RELEASE = LOCAL / "release"
STANDARD = CORE / ".venv"
ENV = LOCAL if Path(sys.prefix).resolve() == LOCAL.resolve() else STANDARD
if Path(sys.prefix).resolve() == RELEASE.resolve():
    ENV = RELEASE
CONFIG = tomllib.loads((CORE / "pyproject.toml").read_text(encoding="utf-8"))
PIN = ROOT / "tools/nanobot-candidate.txt"
LOCK = ROOT / "tools/build_upstream_win_amd64_cp312.txt"


def reviewed_wheel():
    pin = PIN.read_text(encoding="utf-8")
    version = re.search(r"^nanobot-ai==(\S+)", pin, re.MULTILINE)[1]
    if f"nanobot-ai=={version}" not in CONFIG["project"]["dependencies"]:
        raise RuntimeError("pyproject.toml and reviewed nanobot pin disagree")
    wheels = list((ENV / "wheels").glob(f"nanobot_ai-{version}-*.whl"))
    if len(wheels) != 1:
        raise RuntimeError(
            f"Expected one reviewed wheel under {ENV / 'wheels'}. "
            "Run python -I tools/build_upstream.py --install in a fresh build environment."
        )
    wheel = wheels[0]
    with wheel.open("rb") as stream:
        digest = hashlib.file_digest(stream, "sha256").hexdigest()
    if digest not in re.findall(r"--hash=sha256:([a-f0-9]{64})\b", pin):
        raise RuntimeError("Unreviewed nanobot wheel")
    return wheel, version, digest


def install(production=False):
    pip = [sys.executable, "-I", "-m", "pip"]
    subprocess.run(
        [
            *pip,
            "download",
            "--no-deps",
            "--only-binary=:all:",
            "--require-hashes",
            "-r",
            str(PIN),
            "-d",
            str(ENV / "wheels"),
        ],
        check=True,
    )
    wheel, version, digest = reviewed_wheel()
    project = CONFIG["project"]
    requirements = [str(wheel), *project["dependencies"]]
    lock = LOCK
    if production and sys.platform == "win32":
        if sys.version_info[:2] != (3, 12) or sysconfig.get_platform() != "win-amd64":
            raise RuntimeError("Windows production requires CPython 3.12 x64")
    elif production:
        target = {
            ("linux", "x86_64"): "linux_x86_64",
            ("darwin", "arm64"): "macos_arm64",
        }.get((sys.platform, platform.machine()))
        if not target or sys.version_info[:2] != (3, 11):
            raise RuntimeError("Expected Linux x64 or macOS arm64 CPython 3.11")
        lock = ROOT / f"tools/build_upstream_{target}_cp311.txt"
    if production:
        if f"nanobot-ai=={version} --hash=sha256:{digest}" not in lock.read_text().splitlines():
            raise RuntimeError("Production lock does not contain the reviewed wheel")
        requirements = ["--only-binary=:all:", "--require-hashes", "-r", str(lock)]
    else:
        requirements.extend(project["optional-dependencies"]["dev"])
        requirements.extend(CONFIG["build-system"]["requires"])
    subprocess.run([*pip, "install", *requirements], check=True)
    subprocess.run([*pip, "check"], check=True)


def check_payload(wheel, site):
    """Check actual bytes against the reviewed archive, including native files and notices."""
    with ZipFile(wheel) as archive:
        expected = {n for n in archive.namelist() if not n.endswith(("/", ".dist-info/RECORD"))}
        for name in expected:
            path = site / name
            if not path.resolve().is_relative_to(site) or path.read_bytes() != archive.read(name):
                raise RuntimeError(f"Changed upstream file: {name}")
    for path in (site / "nanobot").rglob("*"):
        if path.is_file() and path.relative_to(site).as_posix() not in expected:
            if path.suffix == ".pyc" and path.parent.name == "__pycache__":
                continue
            raise RuntimeError(f"Unexpected upstream file: {path}")


def verify(stage=None):
    wheel, version, digest = reviewed_wheel()
    site = Path(sysconfig.get_path("purelib")).resolve()
    if stage:
        if Path(sys.prefix).resolve() != (stage / "python").resolve():
            raise RuntimeError("Expected bundled interpreter")
        sys.path.insert(0, str(stage))
        if (stage / "nanobot").exists() or (stage / "nanobot.py").exists():
            raise RuntimeError("Vendored nanobot shadows upstream")
        if (stage / "nanobot-candidate.txt").read_bytes() != PIN.read_bytes():
            raise RuntimeError("Staged release pin differs from reviewed requirements")
        if Path(find_spec("collie_core").origin).resolve() != stage / "collie_core/__init__.py":
            raise RuntimeError("Expected staged Collie source")
    elif find_spec("collie_core") is not None:
        raise RuntimeError("Remove installed or editable collie-core from candidate environment")
    matches = list(distributions(name="nanobot-ai"))
    if len(matches) != 1 or not site.is_relative_to(Path(sys.prefix).resolve()):
        raise RuntimeError("Expected exactly one local nanobot-ai distribution")
    dist = matches[0]
    origin = site / "nanobot/__init__.py"
    if (
        dist.version != version
        or dist.locate_file("nanobot/__init__.py").resolve() != origin
        or Path(find_spec("nanobot").origin).resolve() != origin
    ):
        raise RuntimeError("Wrong or shadowed nanobot-ai installation")
    check_payload(wheel, site)
    import nanobot

    if nanobot.__version__ != version or Path(nanobot.__file__).resolve() != origin:
        raise RuntimeError("Loaded engine differs from the reviewed wheel")
    print(f"Verified nanobot-ai {version} sha256={digest} at {origin}")


def build():
    from hatchling.builders.wheel import WheelBuilder

    builder = WheelBuilder(str(CORE))
    (output,) = builder.build(directory=str(ENV / "wheels"), versions=["standard"])
    with ZipFile(output) as archive:
        if "collie_core/runtime.py" not in archive.namelist() or any(
            n.startswith("nanobot/") for n in archive.namelist()
        ):
            raise RuntimeError("Invalid upstream Collie wheel layout")
    print(output)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--install", action="store_true")
    parser.add_argument("--build", action="store_true")
    parser.add_argument("--stage", type=Path)
    parser.add_argument("--next", action="store_true", help="Verify stage against .venv-next")
    parser.add_argument("--release", action="store_true", help="Verify local production stage")
    parser.add_argument("--production", action="store_true")
    args = parser.parse_args()
    if args.production and not args.install:
        parser.error("--production requires --install")
    if args.release:
        ENV = RELEASE
    elif args.next:
        ENV = LOCAL
    if not sys.flags.isolated:
        parser.error("Use python -I")
    if args.stage:
        if args.install or args.build:
            parser.error("Stage verification is read-only")
        verify(args.stage.resolve())
    else:
        if Path(sys.prefix).resolve() != ENV.resolve():
            parser.error("Use collie-core/.venv or .venv-next")
        if args.install:
            install(args.production)
        verify()
        if args.build:
            build()
