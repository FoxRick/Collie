"""Create a draft from a tested pin. Run only on a fresh trusted Actions runner."""

import base64
import json
import os
import re
import subprocess
import sys
from pathlib import Path

import tomllib

PIN = "tools/nanobot-candidate.txt"
PROJECT = "collie-core/pyproject.toml"
LOCK = "tools/build_upstream_win_amd64_cp312.txt"
ROOT = Path(__file__).resolve().parents[1]


def github(path, **payload):
    cmd = ["gh", "api", "repos/{owner}/{repo}/" + path]
    if payload:
        cmd.extend(["--method", "POST", "--input", "-"])
    result = subprocess.run(
        cmd,
        input=json.dumps(payload) if payload else None,
        text=True,
        stdout=subprocess.PIPE,
        check=True,
    )
    return json.loads(result.stdout)


def checklist(version, sha, run):
    return f"""Review [upstream v{version}](https://github.com/HKUDS/nanobot/releases/tag/v{version}).
[Windows and Linux candidate checks]({run}) used base {sha} and both proposed pins.
**Release blocked until a maintainer regenerates and reviews all three production locks.**

- [ ] On Windows x64 CPython 3.12, resolve a fresh wheel directory and run `python -I tools/build_upstream_lock.py WHEEL_DIRECTORY`. Review and commit `tools/build_upstream_win_amd64_cp312.txt`.
- [ ] In a fresh Windows build venv run `python -I tools/build_upstream.py --install --production` to verify the locked wheel and dependencies.

- [ ] Verify the source tag, PyPI wheel hashes, license, security and migration notes.
- [ ] Repeat the wheel download, lock generation and clean production install on Linux x64 and macOS arm64 with CPython 3.11.
- [ ] Compare platform dependency locks, new tools, defaults and permissions.
- [ ] Update [feature adoption decisions](docs/engineering/architecture/nanobot-coverage.md) and record adapter changes and temporary patches.
- [ ] Test denial, cancellation, private data handling and connector revocation with synthetic accounts.
- [ ] Rehearse previous-version data migration, restart and recovery on disposable copies.
- [ ] Run backend, desktop and packaged smoke checks on the current merge base before approval.
"""


def pin_version(pin):
    match = re.fullmatch(
        r"# Reviewed desktop dependency\. Regenerate with python tools/check_nanobot_release\.py --render VERSION\n"
        r"nanobot-ai==(\d+(?:\.\d+)*(?:\.post\d+)?)"
        r"(?: \\\n    --hash=sha256:[0-9a-f]{64})+\n",
        pin,
        re.ASCII,
    )
    if not match:
        raise ValueError("Unexpected proposal format")
    return match[1]


def check_lock(pin, lock):
    version = pin_version(pin)
    expected = {
        f"nanobot-ai=={version} --hash=sha256:{digest}"
        for digest in re.findall(r"--hash=sha256:([0-9a-f]{64})", pin)
    }
    rows = [row for row in lock.splitlines() if row.startswith("nanobot-ai==")]
    if len(rows) != 1 or rows[0] not in expected:
        raise ValueError(f"Regenerate and review {LOCK} for nanobot-ai {version}")


def changes(pin, root=ROOT):
    version = pin_version(pin)
    current = pin_version((root / PIN).read_text(encoding="utf-8"))
    project = (root / PROJECT).read_text(encoding="utf-8")
    old = f"nanobot-ai=={current}"
    deps = tomllib.loads(project)["project"]["dependencies"]
    if [d for d in deps if re.match(r"(?i)^nanobot[-_.]ai\b", d)] != [
        old
    ] or project.count(f'"{old}"') != 1:
        raise ValueError("Expected exactly one matching desktop dependency")
    return {PIN: pin, PROJECT: project.replace(f'"{old}"', f'"nanobot-ai=={version}"')}


def propose(pin, base, sha, run, api=github, root=ROOT):
    files = changes(pin, root)
    version = pin_version(pin)
    branch = f"automation/nanobot-{version}"
    title = f"Review nanobot-ai {version} for Collie desktop"
    if api(f"git/ref/heads/{base}")["object"]["sha"] != sha:
        raise ValueError("Default branch changed. Rerun candidate checks.")
    refs = api(f"git/matching-refs/heads/{branch}")
    if any(ref["ref"] == f"refs/heads/{branch}" for ref in refs):
        print(f"{branch} exists. Leaving it unchanged for manual review.")
        return
    tree = api("git/commits/" + sha)["tree"]["sha"]
    updated = api(
        "git/trees",
        base_tree=tree,
        tree=[
            {"path": path, "mode": "100644", "type": "blob", "content": content}
            for path, content in files.items()
        ],
    )
    commit = api("git/commits", message=title, parents=[sha], tree=updated["sha"])
    api("git/refs", ref=f"refs/heads/{branch}", sha=commit["sha"])
    draft = api(
        "pulls",
        title=title,
        base=base,
        head=branch,
        draft=True,
        body=checklist(version, sha, run),
    )
    print(draft["html_url"])


if __name__ == "__main__":
    env = os.environ
    if sys.argv[1:] == ["--preflight"]:
        reviewed = (ROOT / PIN).read_text(encoding="utf-8")
        check_lock(reviewed, (ROOT / LOCK).read_text(encoding="utf-8"))
        encoded = env.get("PROPOSED_PIN")
        candidate = (
            base64.b64decode(encoded, validate=True).decode("ascii")
            if encoded
            else reviewed
        )
        files = changes(candidate)
        if encoded:
            if env.get("GITHUB_ACTIONS") != "true":
                raise SystemExit(
                    "Apply proposed pins only in disposable Actions checkouts"
                )
            for path, content in files.items():
                (ROOT / path).write_text(content, encoding="utf-8", newline="\n")
        sys.exit(0)
    if sys.argv[1:]:
        raise SystemExit("Unexpected arguments")
    if (
        env["GITHUB_EVENT_NAME"] not in {"schedule", "workflow_dispatch"}
        or env["GITHUB_REF"] != "refs/heads/" + env["DEFAULT_BRANCH"]
    ):
        raise SystemExit("Expected trusted default branch")
    propose(
        base64.b64decode(env["PROPOSED_PIN"], validate=True).decode("ascii"),
        env["DEFAULT_BRANCH"],
        env["GITHUB_SHA"],
        f"{env['GITHUB_SERVER_URL']}/{env['GITHUB_REPOSITORY']}/actions/runs/{env['GITHUB_RUN_ID']}",
    )
