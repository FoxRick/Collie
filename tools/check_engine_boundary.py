"""Keep new nanobot imports in collie_core/engine as the fork is retired.

Each legacy dependency is a source path and imported name. Aliases, line
numbers and repeated imports do not change the baseline. This is a static
check, covering Python import statements and literal import calls only.
"""

from __future__ import annotations

import argparse
import ast
import sys
from collections.abc import Iterator
from pathlib import Path

CORE = Path(__file__).resolve().parents[1] / "collie-core"
BASELINE = Path(__file__).with_name("engine_boundary.txt")


def imported_names(tree: ast.AST) -> Iterator[str]:
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for item in node.names:
                yield item.name
        elif isinstance(node, ast.ImportFrom) and not node.level:
            for item in node.names:
                yield f"{node.module}.{item.name}"
        elif isinstance(node, ast.Call):
            if not (
                isinstance(node.func, ast.Name)
                and node.func.id in {"__import__", "import_module"}
                or isinstance(node.func, ast.Attribute)
                and node.func.attr == "import_module"
            ):
                continue
            name = (
                node.args[0]
                if node.args
                else next((kw.value for kw in node.keywords if kw.arg == "name"), None)
            )
            if isinstance(name, ast.Constant) and isinstance(name.value, str):
                yield name.value


def inventory(core: Path) -> set[str]:
    if not (core / "collie_core").is_dir():
        raise FileNotFoundError(f"Missing Collie sources under {core}")
    result = set()
    for source, target in (("collie_core", "nanobot"), ("nanobot", "collie_core")):
        for path in (core / source).rglob("*.py"):
            if path.is_relative_to(core / "collie_core" / "engine"):
                continue
            tree = ast.parse(path.read_bytes(), filename=str(path))
            for name in imported_names(tree):
                if name.partition(".")[0] == target:
                    result.add(f"{path.relative_to(core).as_posix()} -> {name}")
    return result


def check(actual: set[str], baseline: Path, *, prune: bool = False) -> int:
    allowed = set(baseline.read_text(encoding="utf-8").splitlines())
    added = actual - allowed
    removed = allowed - actual
    if added:
        print(
            "New engine dependencies must go through collie_core/engine:",
            file=sys.stderr,
        )
        for edge in sorted(added):
            print(f"+ {edge}", file=sys.stderr)
    if removed and prune and not added:
        baseline.write_text(
            "".join(f"{s}\n" for s in sorted(actual)), encoding="utf-8", newline="\n"
        )
        print(f"Removed {len(removed)} legacy dependencies from the baseline.")
    elif removed:
        print(
            "Drop obsolete entries with python tools/check_engine_boundary.py --prune",
            file=sys.stderr,
        )
        for edge in sorted(removed):
            print(f"- {edge}", file=sys.stderr)
        return 1
    if added:
        return 1
    print(f"Engine boundary verified ({len(actual)} legacy dependencies remaining).")
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    modes = parser.add_mutually_exclusive_group()
    modes.add_argument(
        "--inventory", action="store_true", help="List direct legacy imports"
    )
    modes.add_argument(
        "--prune", action="store_true", help="Remove obsolete allowances only"
    )
    args = parser.parse_args()
    actual = inventory(CORE)
    if args.inventory:
        for edge in sorted(actual):
            print(edge)
        return 0
    return check(actual, BASELINE, prune=args.prune)


if __name__ == "__main__":
    raise SystemExit(main())
