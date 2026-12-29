import unittest

from check_nanobot_release import check, render, stable_releases
from packaging.version import Version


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


if __name__ == "__main__":
    unittest.main()
