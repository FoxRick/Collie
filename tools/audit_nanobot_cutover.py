"""Offline cutover audit. Run with the candidate interpreter and -I -B."""

import argparse
import base64
import hashlib
import json
import os
import re
import runpy
import sys
from importlib import metadata, util
from importlib.machinery import PathFinder
from pathlib import Path

import tomllib

ROOT = Path(__file__).resolve().parents[1]

# Stable report names in the order of nanobot-coverage.md.
HOLD_IDS = (
    "providers",
    "streaming",
    "storage",
    "files",
    "mcp",
    "children",
    "memory",
    "scheduler",
    "shared",
    "desktop",
    "provenance",
    "recovery",
)
HOLDS = dict(
    zip(
        HOLD_IDS,
        (
            "Provider selection, OAuth refresh and media after restart",
            "Streaming, replacement, cancellation and single usage accounting",
            "Private checkpoints, migration fidelity, deletion and rollback",
            "File scopes, attachment ownership and denied device effects",
            "MCP reload, revocation and undisclosed tool rejection",
            "Child authority, final execution checks and usage",
            "Memory isolation, skills and context governance",
            "Single scheduler, restart deduplication and messenger delivery",
            "Shared execution leases and headless parity",
            "Desktop reconnect, capability reset and saved settings",
            "Reviewed platform locks, packaged provenance and native assets",
            "Offline install, upgrade, recovery and authorized sandbox smoke",
        ),
        strict=True,
    )
)


def pin(path):
    lines = [
        s.strip()
        for s in path.read_text(encoding="utf-8").splitlines()
        if s.strip() and not s.lstrip().startswith("#")
    ]
    match = re.fullmatch(
        r"nanobot-ai==(\d+\.\d+\.\d+(?:\.post\d+)?)(?:\s+--hash=sha256:[a-f0-9]{64})+",
        "\n".join(lines).replace("\\\n", " "),
    )
    if not match:
        raise ValueError("invalid wheel pin")
    return match[1]


def origin(spec):
    if not spec or not spec.origin:
        raise ValueError("missing package")
    return Path(spec.origin).resolve(strict=True)


def verify_wheel(version):
    if not sys.flags.isolated or sys.prefix == sys.base_prefix:
        raise ValueError("expected isolated venv")
    (dist,) = metadata.distributions(name="nanobot-ai")
    package = Path(dist.locate_file("nanobot")).resolve(strict=True)
    if dist.version != version or not package.is_relative_to(
        Path(sys.prefix).resolve()
    ):
        raise ValueError("wrong wheel")
    if util.find_spec("collie_core") is not None:
        raise ValueError("candidate contaminated with Collie")
    init = origin(util.find_spec("nanobot"))
    if init != package / "__init__.py":
        raise ValueError("shadowed wheel")
    verify_record(dist, package)
    return f"nanobot-ai {version} / {init.relative_to(Path(sys.prefix).resolve()).as_posix()}"


def verify_record(dist, package):
    recorded = set()
    for entry in dist.files or ():
        if entry.parts[0] != "nanobot" or entry.suffix == ".pyc":
            continue
        path = Path(dist.locate_file(entry)).resolve(strict=True)
        if (
            not path.is_relative_to(package)
            or not entry.hash
            or entry.hash.mode != "sha256"
        ):
            raise ValueError("unverified wheel file")
        digest = hashlib.sha256(path.read_bytes()).digest()
        if base64.urlsafe_b64encode(digest).decode().rstrip("=") != entry.hash.value:
            raise ValueError("wheel file changed")
        recorded.add(path)
    required = {
        "__init__.py",
        "agent/loop.py",
        "providers/base.py",
        "session/manager.py",
    }
    if not {package / name for name in required} <= recorded:
        raise ValueError("incomplete wheel")
    if any(
        p not in recorded
        for p in package.rglob("*")
        if p.is_file() and p.suffix != ".pyc"
    ):
        raise ValueError("unexpected wheel file")


def boundary(root):
    inventory = runpy.run_path(str(root / "tools/check_engine_boundary.py"))[
        "inventory"
    ]
    actual = inventory(root / "collie-core")
    baseline = set(
        (root / "tools/engine_boundary.txt").read_text(encoding="utf-8").splitlines()
    )
    reverse = sum(edge.startswith("nanobot/") for edge in actual)
    return (
        not actual and not baseline,
        (
            f"{len(actual) - reverse} host imports, {reverse} reverse, "
            f"{len(baseline)} baseline, {len(actual ^ baseline)} differences"
        ),
    )


def packaging(core, version):
    data = tomllib.loads((core / "pyproject.toml").read_text(encoding="utf-8"))
    wheel = data["tool"]["hatch"]["build"]["targets"]["wheel"]
    return (
        wheel["packages"] == ["collie_core"]
        and "nanobot" not in wheel.get("sources", {})
        and f"nanobot-ai=={version}" in data["project"]["dependencies"]
    )


def stage(bundle, version):
    if not bundle.is_dir():
        raise FileNotFoundError
    python = bundle / "python"
    sites = [
        p
        for p in [
            python / "Lib/site-packages",
            *python.glob("lib/python*/site-packages"),
        ]
        if p.is_dir()
    ]
    (site,) = sites
    if not site.resolve().is_relative_to(bundle.resolve()):
        return False
    paths = [str(bundle), str(site)]
    (dist,) = metadata.distributions(name="nanobot-ai", path=[str(site)])
    verify_record(dist, site / "nanobot")
    return (
        dist.version == version
        and not (bundle / "nanobot").exists()
        and origin(PathFinder.find_spec("nanobot", paths))
        == site / "nanobot/__init__.py"
        and origin(PathFinder.find_spec("collie_core", paths))
        == bundle / "collie_core/__init__.py"
    )


def host_sources(host):
    """Compare exact relative names and bytes without importing staged code."""

    def fail(error):
        raise error

    if host.resolve(strict=True) != host:
        raise ValueError("linked host")
    files = {}
    for parent, folders, names in os.walk(host, onerror=fail):
        for folder in folders:
            path = Path(parent) / folder
            if path.is_symlink() or path.is_junction():
                raise ValueError("linked host directory")
        for name in names:
            if not name.lower().endswith(".py"):
                continue
            path = Path(parent) / name
            if path.is_symlink() or not path.is_file():
                raise ValueError("invalid host source")
            files[path.relative_to(host).as_posix()] = digest(path)
    if "__init__.py" not in files:
        raise ValueError("missing host package")
    return files


def source_parity(root, bundle):
    expected = host_sources(root / "collie-core/collie_core")
    actual = host_sources(bundle / "collie_core")
    missing = len(expected.keys() - actual.keys())
    obsolete = len(actual.keys() - expected.keys())
    changed = sum(expected[p] != actual[p] for p in expected.keys() & actual.keys())
    staged = bundle / "nanobot-candidate.txt"
    if not staged.is_file() or staged.is_symlink():
        pin_status = "missing or linked"
    elif staged.read_bytes() != (root / "tools/nanobot-candidate.txt").read_bytes():
        pin_status = "changed"
    else:
        pin_status = "matched"
    if missing or obsolete or changed or pin_status != "matched":
        return (
            False,
            f"{missing} missing, {changed} changed, {obsolete} obsolete host files, pin {pin_status}",
        )
    return True, f"{len(expected)} host files and pin matched"


def workflow(source):
    """Check command placement. Workflow semantics still need release review."""
    lines = [
        line.strip()
        for line in source.splitlines()
        if line.strip() and not line.lstrip().startswith("#")
    ]
    smoke = [
        i
        for i, line in enumerate(lines)
        if line.startswith("run: npm run smoke:packaged-core")
    ]
    gate = [
        i
        for i, line in enumerate(lines)
        if re.fullmatch(
            r"run: \S*python(?:\.exe)? -I -B tools/audit_nanobot_cutover\.py --resources collie-ui/dist/win-unpacked/resources (?:--evidence [\w./-]+|--draft-package)",
            line,
        )
    ]
    if len(gate) != 1 or len(smoke) != 1 or gate[0] <= smoke[0]:
        return False
    index = gate[0]
    start = max((i for i in range(index) if lines[i].startswith("- name:")), default=-1)
    end = next(
        (i for i in range(index + 1, len(lines)) if lines[i].startswith("- ")),
        len(lines),
    )
    return (
        start > smoke[0]
        and not any("win-unpacked" in line and "rm " in line for line in lines[:index])
        and not any(
            line.startswith(("continue-on-error:", "if:"))
            and line != "if: runner.os == 'Windows'"
            for line in lines[start:end]
        )
    )


def digest(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def bundle_digest(bundle):
    """Bind evidence to the full Windows core, including its Python runtime."""

    def fail(error):
        raise error

    if not (bundle / "python/python.exe").is_file():
        raise FileNotFoundError
    result = hashlib.sha256()
    for parent, folders, files in os.walk(bundle, onerror=fail):
        folders.sort()
        for name in folders + sorted(files):
            path = Path(parent) / name
            if path.is_symlink() or path.is_junction():
                raise ValueError("linked core entry")
            if name not in folders:
                result.update(path.relative_to(bundle).as_posix().encode() + b"\0")
                result.update(bytes.fromhex(digest(path)))
    return result.hexdigest()


def unique(pairs):
    result = dict(pairs)
    if len(result) != len(pairs):
        raise ValueError("duplicate key")
    return result


def evidence(directory, identity):
    """One strict review record and matching non-empty report per hold."""
    accepted = {}
    if not directory or not identity:
        return accepted
    directory = directory.absolute()
    for key in HOLDS:
        try:
            record = directory / f"{key}.json"
            report = directory / f"{key}.txt"
            if any(
                p.resolve(strict=True) != p or not p.is_file() for p in (record, report)
            ):
                continue
            data = json.loads(
                record.read_text(encoding="utf-8"), object_pairs_hook=unique
            )
            if (
                not isinstance(data, dict)
                or not report.read_text(encoding="utf-8").strip()
            ):
                continue
            run = data.get("run")
            reviewer = data.get("reviewer")
            if not all(
                isinstance(v, str)
                and re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]{0,99}", v)
                for v in (run, reviewer)
            ):
                continue
            sha = digest(report)
            if data == {
                **identity,
                "hold": key,
                "status": "passed",
                "run": run,
                "reviewer": reviewer,
                "report_sha256": sha,
            }:
                accepted[key] = sha
        except (OSError, ValueError, RecursionError, RuntimeError):
            continue
    return accepted


def audit(root, resources=None, evidence_dir=None):
    blockers = []
    passed = {}

    def check(name, fn):
        try:
            ok, detail = fn()
        except (
            OSError,
            ValueError,
            TypeError,
            KeyError,
            SyntaxError,
            ImportError,
            RuntimeError,
        ) as error:
            # Do not print exception content, paths or environment values.
            blockers.append(f"{name} unavailable ({type(error).__name__})")
        else:
            if ok:
                passed[name] = detail
            else:
                blockers.append(f"{name} - {detail}")

    core = root / "collie-core"
    ui = root / "collie-ui"
    bundle = (resources or ui / ".electron-bundle").absolute() / "collie-core"
    identity = {}

    def inspect_stage():
        if bundle.resolve(strict=True) != bundle or not stage(bundle, version()):
            return False, "invalid Windows package origins"
        matches, detail = source_parity(root, bundle)
        if not matches:
            return False, detail
        identity.update(
            target="windows", version=version(), core_sha256=bundle_digest(bundle)
        )
        return True, f"packaged host and site-packages wheel, {detail}"

    engine = core / "collie_core/engine/__init__.py"

    def version():
        return pin(root / "tools/nanobot-candidate.txt")

    check("isolated origin", lambda: (True, verify_wheel(version())))
    check(
        "source path",
        lambda: (
            PathFinder.find_spec("nanobot", [str(core)]) is None,
            "collie-core must not supply nanobot",
        ),
    )
    check(
        "engine export",
        lambda: (
            "vendored" not in engine.read_text(encoding="utf-8")
            and engine.stat().st_size > 0,
            "remove vendored assembly from default exports",
        ),
    )
    check("boundary", lambda: boundary(root))
    check(
        "wheel packaging",
        lambda: (
            packaging(core, version()),
            "require Collie only and exact dependency",
        ),
    )
    check(
        "staging script",
        lambda: (
            not re.search(
                r"""coreRoot\s*,\s*['"]nanobot['"]""",
                (ui / "scripts/stage-core.cjs").read_text(encoding="utf-8"),
            ),
            "remove fork copy",
        ),
    )
    check("staged origins", inspect_stage)
    check(
        "release workflow",
        lambda: (
            workflow(
                (root / ".github/workflows/release.yml").read_text(encoding="utf-8")
            ),
            "require blocking Windows audit after packaged smoke",
        ),
    )
    accepted = evidence(evidence_dir, identity)
    pending = {key: label for key, label in HOLDS.items() if key not in accepted}
    return {
        "ready": not blockers and bool(identity) and not pending,
        "identity": identity,
        "evidence": accepted,
        "passed": passed,
        "blockers": blockers,
        "unverified": pending,
    }


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--resources",
        type=Path,
        help="Windows resources directory containing collie-core",
    )
    parser.add_argument(
        "--evidence", type=Path, help="Directory of reviewed records and reports"
    )
    parser.add_argument(
        "--draft-package",
        action="store_true",
        help="Verify draft integrity only. Does not authorize promotion.",
    )
    args = parser.parse_args()
    if args.draft_package and (not args.resources or args.evidence):
        parser.error(
            "Draft checks require packaged resources and no promotion evidence"
        )
    report = audit(ROOT, args.resources, args.evidence)
    print(json.dumps(report, indent=2))
    if args.draft_package:
        sys.exit(0 if report["identity"] and not report["blockers"] else 1)
    sys.exit(0 if report["ready"] else 1)
