import base64
import json
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import Mock

from check_nanobot_release import check, plan, render, stable_releases
from packaging.version import Version
from propose_nanobot_upgrade import PIN, PROJECT, changes, check_lock, propose


def wheel(name="windows", digest="a", yanked=False):
    return {
        "filename": name,
        "packagetype": "bdist_wheel",
        "digests": {"sha256": digest * 64},
        "yanked": yanked,
    }


class NanobotReleaseTests(unittest.TestCase):
    def test_stable_wheels_and_numeric_order(self):
        releases = stable_releases(
            {
                "0.9": [wheel()],
                "0.10": [wheel()],
                "0.11rc1": [wheel()],
                "0.11": [wheel(yanked=True)],
                "0.12": [{"packagetype": "sdist"}],
                "0.13.dev1": [wheel()],
            }
        )
        pin = render(Version("0.9"), releases)
        self.assertEqual(check(pin, releases), (Version("0.9"), Version("0.10")))

    def test_pin_is_deterministic_and_detects_changed_files(self):
        version = Version("1.0")
        releases = {
            version: [wheel("b", "b"), wheel("a"), wheel("c", "c", yanked=True)]
        }
        pin = render(version, releases)
        self.assertEqual(pin.count("--hash"), 2)
        releases[version].reverse()
        self.assertEqual(check(pin, releases), (version, version))
        releases[version].pop()
        with self.assertRaises(ValueError):
            check(pin, releases)

    def test_reject_malformed_digest_and_missing_versions(self):
        with self.assertRaises(ValueError):
            render(Version("1"), {Version("1"): [wheel(digest="x")]})
        with self.assertRaises(ValueError):
            render(Version("2"), {Version("1"): [wheel()]})
        with self.assertRaises(ValueError):
            stable_releases({"1.0": [wheel(yanked=True)]})


class UpgradeTests(unittest.TestCase):
    def setUp(self):
        self.current, self.latest = Version("1.0"), Version("1.1.post1")
        self.releases = {
            self.current: [wheel()],
            self.latest: [wheel(), wheel("linux", "b")],
        }
        self.pin = render(self.latest, self.releases)
        self.root = Path(self.enterContext(TemporaryDirectory()))
        self.reviewed = render(self.current, self.releases)
        (self.root / PIN).parent.mkdir()
        (self.root / PIN).write_text(self.reviewed)
        (self.root / PROJECT).parent.mkdir()
        self.project = '[project]\ndependencies = ["nanobot-ai==1.0", "other==1.0"]\n'
        (self.root / PROJECT).write_text(self.project)

    def test_stale_lock_requires_manual_regeneration(self):
        lock = "nanobot-ai==1.0 --hash=sha256:" + "a" * 64
        check_lock(self.reviewed, lock)
        for stale in [
            lock,
            "",
            lock.replace("1.0", "1.1.post1").replace("a" * 64, "c" * 64),
        ]:
            with self.assertRaises(ValueError):
                check_lock(self.pin, stale)

    def test_mismatched_or_duplicate_project_dependency(self):
        for replacement in ['"nanobot-ai==2"', '"nanobot-ai==1.0", "nanobot-ai==2"']:
            (self.root / PROJECT).write_text(
                self.project.replace('"nanobot-ai==1.0"', replacement)
            )
            with self.assertRaises(ValueError):
                changes(self.pin, self.root)

    def test_read_only_or_no_upgrade(self):
        for enabled, current in [(False, self.current), (True, self.latest)]:
            self.assertEqual(
                plan(current, self.latest, self.releases, enabled),
                'targets=["reviewed"]\npin=\n',
            )

    def test_exact_matrix_pins_are_only_draft_changes(self):
        outputs = plan(self.current, self.latest, self.releases, True)
        values = dict(line.split("=", 1) for line in outputs.splitlines())
        self.assertEqual(json.loads(values["targets"]), ["reviewed", "upgrade"])
        pin = base64.b64decode(values["pin"], validate=True).decode("ascii")
        self.assertEqual(pin, self.pin)
        api = Mock(
            side_effect=[
                {"object": {"sha": "base"}},
                [],
                {"tree": {"sha": "old"}},
                {"sha": "new"},
                {"sha": "commit"},
                {},
                {"html_url": "fixture"},
            ]
        )
        propose(pin, "main", "base", "run", api, self.root)
        tree, commit, ref, draft = api.call_args_list[3:]
        self.assertEqual(
            tree.kwargs,
            {
                "base_tree": "old",
                "tree": [
                    {
                        "path": "tools/nanobot-candidate.txt",
                        "mode": "100644",
                        "type": "blob",
                        "content": pin,
                    },
                    {
                        "path": PROJECT,
                        "mode": "100644",
                        "type": "blob",
                        "content": self.project.replace(
                            "nanobot-ai==1.0", "nanobot-ai==1.1.post1"
                        ),
                    },
                ],
            },
        )
        self.assertEqual(commit.kwargs["parents"], ["base"])
        self.assertEqual(ref.kwargs["ref"], "refs/heads/automation/nanobot-1.1.post1")
        self.assertEqual(draft.args, ("pulls",))
        self.assertTrue(draft.kwargs["draft"])
        self.assertEqual(draft.kwargs["base"], "main")
        self.assertIn("build_upstream_lock.py", draft.kwargs["body"])

    def test_no_writes_on_stale_base_or_existing_branch(self):
        api = Mock(return_value={"object": {"sha": "changed"}})
        with self.assertRaises(ValueError):
            propose(self.pin, "main", "base", "run", api, self.root)
        self.assertEqual(api.call_count, 1)
        api = Mock(
            side_effect=[
                {"object": {"sha": "base"}},
                [{"ref": "refs/heads/automation/nanobot-1.1.post1"}],
            ]
        )
        propose(self.pin, "main", "base", "run", api, self.root)
        self.assertEqual(api.call_count, 2)

    def test_reject_unexpected_content_before_api_access(self):
        api = Mock()
        for pin in [
            self.pin + "extra\n",
            self.pin.replace("1.1.post1", "1.2rc1"),
            self.pin.replace("sha256:", "md5:"),
        ]:
            with self.assertRaises(ValueError):
                propose(pin, "main", "base", "run", api, self.root)
        api.assert_not_called()


if __name__ == "__main__":
    unittest.main()
