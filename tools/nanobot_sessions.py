"""Read-only, aggregate JSONL preflight for a trusted, offline sessions copy."""

import argparse
import json
import runpy
from dataclasses import asdict
from pathlib import Path

# Keep this standard-library check independent of either engine installation.
adapter = (
    Path(__file__).resolve().parents[1] / "collie-core/collie_core/engine/migration.py"
)
inventory = runpy.run_path(str(adapter))["inventory"]


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "directory", type=Path, help="Explicit offline sessions directory"
    )
    args = parser.parse_args()
    try:
        result = inventory(args.directory)
    except (ValueError, OSError):
        parser.error("Cannot read the offline sessions directory")
    print(json.dumps(asdict(result), sort_keys=True))
    return int(result.needs_review)


if __name__ == "__main__":
    raise SystemExit(main())
