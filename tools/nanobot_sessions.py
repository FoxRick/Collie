"""Read-only, aggregate JSONL preflight for a trusted, offline sessions copy."""

import argparse
import base64
import json
import re
import stat
from dataclasses import asdict, dataclass
from pathlib import Path


@dataclass
class Inventory:
    files: int = 0
    messages: int = 0
    legacy_names: int = 0
    duplicate_keys: int = 0
    private_sessions: int = 0
    invalid_files: int = 0
    unexpected_entries: int = 0

    @property
    def needs_review(self) -> bool:
        return bool(
            self.invalid_files
            or self.duplicate_keys
            or self.private_sessions
            or self.unexpected_entries
        )


def _check_path(path: Path, *, directory: bool = False) -> None:
    info = path.lstat()
    expected = stat.S_ISDIR if directory else stat.S_ISREG
    if (
        not expected(info.st_mode)
        or getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT
    ):
        raise ValueError("Expected a local, unlinked entry")
    if not directory and info.st_nlink != 1:
        raise ValueError("Linked file")


def _session(path: Path) -> tuple[str, int, bool]:
    _check_path(path)
    key = None
    messages = 0
    with path.open(encoding="utf-8") as stream:
        for line in stream:
            if not line.strip():
                continue
            row = json.loads(line)
            if not isinstance(row, dict):
                raise TypeError("Expected object")
            if key is None:
                key = row.get("key")
                if (
                    row.get("_type") != "metadata"
                    or not isinstance(key, str)
                    or not key.strip()
                ):
                    raise ValueError("Missing identity")
            elif (
                row.get("_type") == "metadata"
                or not isinstance(row.get("role"), str)
                or not row["role"]
            ):
                raise ValueError("Expected message")
            else:
                messages += 1
    if key is None:
        raise ValueError("Missing metadata")
    canonical = base64.urlsafe_b64encode(key.encode()).decode().rstrip("=")
    legacy = re.sub(r'[<>:"/\\|?*]', "_", key).strip()
    if path.stem not in {canonical, legacy}:
        raise ValueError("Identity mismatch")
    return key, messages, path.stem != canonical


def inventory(directory: Path) -> Inventory:
    """Check structure and identity only. Never resolve fallback paths or repair files."""
    _check_path(directory, directory=True)
    result = Inventory()
    seen = set()
    for entry in directory.iterdir():
        if entry.suffix != ".jsonl":
            result.unexpected_entries += 1
            continue
        result.files += 1
        try:
            key, count, legacy = _session(entry)
        except (TypeError, ValueError, OSError, RecursionError):
            result.invalid_files += 1
            continue
        if key.startswith(("ghost:", "shared-private:")):
            result.private_sessions += 1
            continue
        result.legacy_names += int(legacy)
        result.duplicate_keys += int(key in seen)
        seen.add(key)
        result.messages += count
    return result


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
