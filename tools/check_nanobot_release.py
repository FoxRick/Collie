"""Review PyPI releases without installing anything. Requires packaging."""

import argparse
import base64
import json
import re
import sys
from pathlib import Path
from urllib.request import urlopen

from packaging.version import InvalidVersion, Version

PIN = Path(__file__).with_name("nanobot-candidate.txt")
INDEX = "https://pypi.org/pypi/nanobot-ai/json"


def stable_wheels(files):
    return sorted(
        (
            item
            for item in files
            if item["packagetype"] == "bdist_wheel" and not item["yanked"]
        ),
        key=lambda item: item["filename"],
    )


def stable_releases(releases):
    result = {}
    for name, files in releases.items():
        try:
            version = Version(name)
        except InvalidVersion:
            continue
        if version.is_prerelease or version.local or not stable_wheels(files):
            continue
        result[version] = files
    if not result:
        raise ValueError("No stable releases with usable wheels found")
    return result


def render(version, releases):
    if version not in releases:
        raise ValueError(f"{version} has no usable stable release")
    lines = [f"nanobot-ai=={version}"]
    for file in stable_wheels(releases[version]):
        digest = file["digests"]["sha256"]
        if not re.fullmatch("[a-f0-9]{64}", digest):
            raise ValueError("Invalid wheel digest")
        lines.append("    --hash=sha256:" + digest)
    header = "# Reviewed desktop dependency. Regenerate with python tools/check_nanobot_release.py --render VERSION\n"
    return header + " \\\n".join(lines) + "\n"


def check(pin, releases):
    match = re.search(r"^nanobot-ai==(\S+)", pin, re.MULTILINE)
    if not match:
        raise ValueError("Missing nanobot-ai pin")
    version = Version(match[1])
    if render(version, releases) != pin:
        raise ValueError(
            f"Review {version} wheel hashes against PyPI before running the probe"
        )
    return version, max(releases)


def plan(current, latest, releases, upgrades):
    targets = ["reviewed"]
    pin = ""
    if upgrades and latest > current:
        if latest.epoch or latest.is_prerelease or latest.local:
            raise ValueError("Version needs manual review")
        pin = base64.b64encode(render(latest, releases).encode("ascii")).decode("ascii")
        targets.append("upgrade")
    return f"targets={json.dumps(targets)}\npin={pin}\n"


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--render", type=Version, help="Print a proposed replacement pin for review"
    )
    parser.add_argument(
        "--output", type=Path, help="Append matrix and pin to GITHUB_OUTPUT"
    )
    parser.add_argument("--include-upgrade", action="store_true")
    args = parser.parse_args()
    try:
        with urlopen(INDEX, timeout=20) as response:
            releases = stable_releases(json.load(response)["releases"])
        if args.render is not None:
            sys.stdout.write(render(args.render, releases))
            return 0
        current, latest = check(PIN.read_text(encoding="utf-8"), releases)
        if args.output:
            proposal = plan(current, latest, releases, args.include_upgrade)
            with args.output.open("a", encoding="utf-8") as output:
                output.write(proposal)
    except (ValueError, KeyError, OSError, TypeError) as exc:
        print(f"Release verification failed: {exc}", file=sys.stderr)
        return 1
    print(
        f"Verified nanobot candidate {current}. Latest stable with wheels is {latest}."
    )
    if latest > current:
        print(
            f"::warning::Review https://github.com/HKUDS/nanobot/releases/tag/v{latest}"
        )
        print(f"python tools/check_nanobot_release.py --render {latest}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
