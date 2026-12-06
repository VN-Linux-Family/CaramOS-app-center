"""Package database readers: dpkg status, apt states, baseline, apt history, file owners."""

from __future__ import annotations

import gzip
import tempfile
import unittest
from datetime import datetime
from pathlib import Path

from caramos_app_center import pkgdb

FIX = Path(__file__).parent / "data" / "inventory"

HISTORY_SAMPLE = """Start-Date: 2026-12-04  10:02:11
Commandline: apt install nginx
Requested-By: user (1000)
Install: nginx:amd64 (1.24.0-2ubuntu7), nginx-common:amd64 (1.24.0-2ubuntu7, automatic)
Upgrade: firefox:amd64 (132.0+linuxmint1, 133.0+linuxmint1)
Remove: oldtool:amd64 (1.0), libfoo:i386 (2.0)
Purge: gone:all (3.0)
End-Date: 2026-12-04  10:02:20
"""


def _damaged_gz(root: Path, name: str = "bad.gz") -> Path:
    """A gzip file with a good header and a corrupted deflate body."""

    raw = bytearray(gzip.compress(("Package: a\nStatus: install ok installed\n\n" * 200).encode()))
    for i in range(14, 24):
        raw[i] ^= 0xFF
    path = root / name
    path.write_bytes(bytes(raw))
    return path


class PackagesTests(unittest.TestCase):
    def test_keeps_installed_only(self) -> None:
        out = ("nginx\tnginx\t1.24.0-2ubuntu7\tamd64\t1200\t\toptional\thttpd\tinstalled\tsmall web server\n"
               "oldpkg\toldpkg\t1.0\tamd64\t10\t\toptional\tmisc\tconfig-files\told\n")
        pkgs = pkgdb.parse_packages(out)
        self.assertEqual({"nginx"}, set(pkgs))
        self.assertEqual(1200, pkgs["nginx"].installed_kib)
        self.assertEqual("small web server", pkgs["nginx"].summary)

    def test_essential_and_priority(self) -> None:
        p = pkgdb.parse_packages("dpkg\tdpkg\t1.22\tamd64\t6000\tyes\trequired\tadmin\tinstalled\tDebian pkg\n")["dpkg"]
        self.assertTrue(p.essential)
        self.assertEqual("required", p.priority)

    def test_foreign_arch_keyed_with_arch_in_any_order(self) -> None:
        a = "libc6\tglibc\t2\tamd64\t1\t\toptional\tlibs\tinstalled\tx\n"
        b = "libc6\tglibc\t2\ti386\t1\t\toptional\tlibs\tinstalled\tx\n"
        for out in (a + b, b + a):
            pkgs = pkgdb.parse_packages(out)
            self.assertEqual({"libc6", "libc6:i386"}, set(pkgs))
            self.assertEqual("amd64", pkgs["libc6"].arch)

    def test_fixtures(self) -> None:
        cin = pkgdb.parse_packages((FIX / "cinnamon/dpkg-query.txt").read_text())
        xfce = pkgdb.parse_packages((FIX / "xfce/dpkg-query.txt").read_text())
        self.assertEqual(1980, len(cin))
        self.assertEqual(1950, len(xfce))
        self.assertIn("7zip", cin)

    def test_read_packages_uses_runner(self) -> None:
        seen: list[list[str]] = []

        def run(args: list[str]) -> str:
            seen.append(args)
            return "a\ta\t1\tall\t5\t\toptional\tmisc\tinstalled\ts\n"

        self.assertEqual({"a"}, set(pkgdb.read_packages(run)))
        self.assertEqual("dpkg-query", seen[0][0])
        self.assertIn(pkgdb.DPKG_FORMAT, " ".join(seen[0]))


class StatesAndBaselineTests(unittest.TestCase):
    def test_extended_states(self) -> None:
        text = ("Package: nginx-common\nArchitecture: amd64\nAuto-Installed: 1\n\n"
                "Package: git\nArchitecture: amd64\nAuto-Installed: 0\n")
        self.assertEqual({"nginx-common"}, pkgdb.parse_extended_states(text))

    def test_extended_states_key_another_architecture_with_it(self) -> None:
        # As parse_packages keys it, so an i386 copy wine32 pulled in is not mistaken for one chosen by hand.
        text = ("Package: libcups2t64\nArchitecture: i386\nAuto-Installed: 1\n\n"
                "Package: libcups2t64\nArchitecture: amd64\nAuto-Installed: 1\n\n"
                "Package: fonts-wine\nArchitecture: all\nAuto-Installed: 1\n\n"
                "Package: no-arch-line\nAuto-Installed: 1\n")
        self.assertEqual({"libcups2t64:i386", "libcups2t64", "fonts-wine", "no-arch-line"},
                         pkgdb.parse_extended_states(text))

    def test_extended_states_fixture(self) -> None:
        self.assertGreater(len(pkgdb.parse_extended_states((FIX / "cinnamon/extended_states").read_text())), 90)

    def test_baseline_gz_plain_and_missing(self) -> None:
        text = ("Package: a\nStatus: install ok installed\n\nPackage: b\nStatus: install ok installed\n\n"
                "Package: c\nStatus: deinstall ok config-files\n")
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "x.gz").write_bytes(gzip.compress(text.encode()))
            (root / "plain-named.gz").write_text(text)
            (root / "bad.gz").write_bytes(b"\x1f\x8bnot really gzip")
            self.assertEqual({"a", "b"}, pkgdb.read_baseline(root / "x.gz"))
            self.assertEqual({"a", "b"}, pkgdb.read_baseline(root / "plain-named.gz"))
            self.assertIsNone(pkgdb.read_baseline(root / "bad.gz"))
            self.assertIsNone(pkgdb.read_baseline(root / "nope.gz"))

    def test_baseline_keys_another_architecture_with_it(self) -> None:
        text = ("Package: libc6\nStatus: install ok installed\nArchitecture: i386\n\n"
                "Package: libc6\nStatus: install ok installed\nArchitecture: amd64\n\n"
                "Package: tzdata\nStatus: install ok installed\nArchitecture: all\n")
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "initial-status.gz"
            path.write_bytes(gzip.compress(text.encode()))
            self.assertEqual({"libc6:i386", "libc6", "tzdata"}, pkgdb.read_baseline(path))

    def test_baseline_damaged_deflate_body(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            self.assertIsNone(pkgdb.read_baseline(_damaged_gz(Path(tmp))))

    def test_baseline_fixture(self) -> None:
        base = pkgdb.read_baseline(FIX / "cinnamon/initial-status.txt")
        self.assertIsNotNone(base)
        self.assertIn("7zip", base or set())


class HistoryTests(unittest.TestCase):
    def test_apt_history(self) -> None:
        ev = pkgdb.parse_apt_history(HISTORY_SAMPLE)[0]
        self.assertEqual(datetime(2026, 12, 4, 10, 2, 11), ev.start)
        self.assertEqual("apt install nginx", ev.commandline)
        self.assertEqual("user (1000)", ev.requested_by)
        self.assertIn(("nginx", "1.24.0-2ubuntu7", False), ev.installed)
        self.assertIn(("nginx-common", "1.24.0-2ubuntu7", True), ev.installed)
        self.assertIn(("firefox", "132.0+linuxmint1", "133.0+linuxmint1"), ev.upgraded)
        self.assertEqual(("oldtool", "libfoo:i386", "gone"), ev.removed)

    def test_no_requested_by_and_bad_date(self) -> None:
        text = ("Start-Date: nonsense\nCommandline: x\nInstall: a:amd64 (1)\n\n"
                "Start-Date: 2026-01-08  18:43:35\nCommandline: y\nDowngrade: a:amd64 (2, 1)\n")
        events = pkgdb.parse_apt_history(text)
        self.assertEqual(1, len(events))
        self.assertEqual("", events[0].requested_by)
        self.assertEqual((), events[0].installed)

    def test_old_install_fixture(self) -> None:
        events = pkgdb.parse_apt_history((FIX / "old-install/history.log").read_text())
        self.assertGreater(len(events), 20)

    def test_read_history_skips_damaged_deflate_body(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            _damaged_gz(root, "history.log.2.gz")
            (root / "history.log").write_text("Start-Date: 2026-01-04  10:00:00\nCommandline: c4\n\n")
            self.assertEqual(["c4"], [e.commandline for e in pkgdb.read_apt_history(root)])

    def test_read_history_order_and_unreadable(self) -> None:
        def stanza(day: int) -> str:
            return f"Start-Date: 2026-01-{day:02d}  10:00:00\nCommandline: c{day}\n\n"

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "history.log").write_text(stanza(4))
            (root / "history.log.1.gz").write_bytes(gzip.compress(stanza(3).encode()))
            (root / "history.log.9.gz").write_bytes(gzip.compress(stanza(1).encode()))
            (root / "history.log.10.gz").write_bytes(gzip.compress(stanza(2).encode()))
            (root / "history.log.5.gz").write_bytes(b"broken")
            got = [e.commandline for e in pkgdb.read_apt_history(root)]
            # 10 is oldest, then 9, then 1, then the live log; 5 is skipped
            self.assertEqual(["c2", "c1", "c3", "c4"], got)
            self.assertEqual([], pkgdb.read_apt_history(root / "missing"))


class OwnersTests(unittest.TestCase):
    def test_skip_diversions_take_first_strip_arch(self) -> None:
        out = ("diversion by dash from: /bin/sh\ndiversion by dash to: /bin/sh.distrib\n"
               "local diversion from: /a\nlibreoffice-common, libreoffice-core: /usr/lib/x\n"
               "pipewire:amd64: /usr/lib/systemd/user/pipewire.service\n"
               "libc6:i386: /usr/lib/i386/y\n")
        self.assertEqual({"/usr/lib/x": "libreoffice-common",
                          "/usr/lib/systemd/user/pipewire.service": "pipewire",
                          "/usr/lib/i386/y": "libc6:i386"}, pkgdb.parse_owners(out))

    def test_owners_chunks_of_500(self) -> None:
        calls: list[list[str]] = []

        def run(args: list[str]) -> str:
            calls.append(args)
            return "".join(f"pkg: {p}\n" for p in args[3:])

        paths = [f"/usr/bin/p{i}" for i in range(1001)]
        result = pkgdb.owners(paths, run)
        self.assertEqual([3 + 500, 3 + 500, 3 + 1], [len(c) for c in calls])
        self.assertEqual(["dpkg-query", "-S", "--"], calls[0][:3])
        self.assertEqual(1001, len(result))

    def test_owners_fixture(self) -> None:
        got = pkgdb.parse_owners((FIX / "cinnamon/owners.txt").read_text())
        self.assertEqual("at-spi2-core", got["/etc/xdg/autostart/at-spi-dbus-bus.desktop"])
        self.assertEqual("pipewire", got["/usr/lib/systemd/user/pipewire.service"])

    def test_package_files(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "a.list").write_text("/usr/bin/a\n/usr/share/a\n")
            (root / "b:amd64.list").write_text("/usr/bin/b\n")
            self.assertEqual(["/usr/bin/a", "/usr/share/a"], pkgdb.package_files("a", "amd64", root))
            self.assertEqual(["/usr/bin/b"], pkgdb.package_files("b", "amd64", root))
            self.assertEqual([], pkgdb.package_files("c", "amd64", root))

    def test_program_files(self) -> None:
        files = ["/usr/bin/git", "/usr/share/doc/git/README", "/usr/bin/sub/x", "/usr/bin", "/sbin/ip", "/bin/ls"]
        self.assertEqual(["/usr/bin/git", "/sbin/ip", "/bin/ls"], pkgdb.program_files(files))


if __name__ == "__main__":
    unittest.main()
