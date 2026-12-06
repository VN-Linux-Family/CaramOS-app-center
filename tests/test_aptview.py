import os
import tempfile
import unittest
from pathlib import Path

from caramos_app_center import aptview

try:
    import apt_pkg  # noqa: F401
except ImportError:
    apt_pkg = None


class OriginTests(unittest.TestCase):
    def test_origin_of(self):
        self.assertEqual(aptview.origin_of("Ubuntu", "Ubuntu", "archive.ubuntu.com"), "distro")
        self.assertEqual(aptview.origin_of("linuxmint", "Linux Mint", "packages.linuxmint.com"), "distro")
        self.assertEqual(aptview.origin_of("LP-PPA-vietnamlinuxfamily-caram-os", "", "ppa.launchpadcontent.net"),
                         "caramos-repo")
        self.assertEqual(aptview.origin_of("", "", ""), "local")
        self.assertEqual(aptview.origin_of("Google LLC", "", "dl.google.com"), "other:Google LLC")
        self.assertEqual(aptview.origin_of("", "x", "example.org"), "other:example.org")


class ListsAgeTests(unittest.TestCase):
    def test_apt_lists_age(self):
        with tempfile.TemporaryDirectory() as tmp:
            stamp, lists = Path(tmp) / "stamp", Path(tmp) / "lists"
            stamp.write_text("")
            lists.mkdir()
            now = 1_000_000_000.0
            os.utime(stamp, (now - 30 * 3600, now - 30 * 3600))
            os.utime(lists, (now - 5 * 3600, now - 5 * 3600))
            self.assertAlmostEqual(aptview.apt_lists_age_hours(stamp, lists, now), 30, places=3)
            stamp.unlink()
            self.assertAlmostEqual(aptview.apt_lists_age_hours(stamp, lists, now), 5, places=3)
            self.assertIsNone(aptview.apt_lists_age_hours(stamp, Path(tmp) / "none", now))


@unittest.skipIf(apt_pkg is None, "apt_pkg is not installed")
class ReadTests(unittest.TestCase):
    def test_read_views_of_unknown_name_is_empty(self):
        try:
            views = aptview.read_apt_views(["no-such-package-caramos-test"])
        except aptview.AptUnavailable:
            self.skipTest("apt cache cannot be opened here")
        self.assertEqual(views, {})

    def test_installed_package_has_view(self):
        try:
            views = aptview.read_apt_views(["dpkg"])
        except aptview.AptUnavailable:
            self.skipTest("apt cache cannot be opened here")
        view = views["dpkg"]
        self.assertTrue(view.installed and view.candidate)
        self.assertFalse(view.held)


if __name__ == "__main__":
    unittest.main()
