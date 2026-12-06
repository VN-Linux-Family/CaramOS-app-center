"""systemd unit readers: show output, unit files, memory, names."""

from __future__ import annotations

import tempfile
import unittest
from datetime import datetime
from pathlib import Path

from caramos_app_center import units
from caramos_app_center.units import Unit

FIX = Path(__file__).parent / "data" / "inventory"

SHOW = """Result=success
Id=nginx.service
Description=A high performance web server
LoadState=loaded
ActiveState=active
SubState=running
FragmentPath=/usr/lib/systemd/system/nginx.service
UnitFileState=enabled
ActiveEnterTimestamp=Fri 2026-12-04 11:07:54 +07

Result=success
Id=foo.timer
Description=Foo = timer
LoadState=loaded
ActiveState=inactive
SubState=dead
FragmentPath=
UnitFileState=disabled
ActiveEnterTimestamp=

Result=success
LoadState=loaded
"""


def unit(**kw) -> Unit:
    base = dict(name="a.service", scope="system", description="", load="loaded", active="inactive", sub="dead",
                file_state="disabled", fragment="", result="success", since=None)
    base.update(kw)
    return Unit(**base)


class ParseTests(unittest.TestCase):
    def test_parse_show_blocks(self):
        found = units.parse_show(SHOW, "system")
        self.assertEqual([u.name for u in found], ["nginx.service", "foo.timer"])
        first, second = found
        self.assertEqual((first.active, first.sub, first.file_state), ("active", "running", "enabled"))
        self.assertEqual(first.fragment, "/usr/lib/systemd/system/nginx.service")
        self.assertEqual(first.since, datetime(2026, 12, 4, 11, 7, 54))
        self.assertEqual(second.description, "Foo = timer")
        self.assertIsNone(second.since)
        self.assertEqual(second.scope, "system")

    def test_timestamp(self):
        self.assertEqual(units.parse_timestamp("Fri 2026-12-04 11:07:54 +07"), datetime(2026, 12, 4, 11, 7, 54))
        for text in ("", "n/a", "garbage"):
            self.assertIsNone(units.parse_timestamp(text))

    def test_unit_files(self):
        self.assertEqual(units.parse_unit_files("nginx.service enabled enabled\n"), {"nginx.service": "enabled"})
        self.assertEqual(units.parse_unit_files("a.service   static   -\n\nb.timer  masked  enabled\n"),
                         {"a.service": "static", "b.timer": "masked"})

    def test_visible_by_default(self):
        self.assertTrue(units.visible_by_default(unit(active="active")))
        self.assertTrue(units.visible_by_default(unit(file_state="enabled")))
        self.assertTrue(units.visible_by_default(unit(file_state="enabled-runtime")))
        self.assertTrue(units.visible_by_default(unit(active="failed")))
        self.assertFalse(units.visible_by_default(unit()))
        self.assertFalse(units.visible_by_default(unit(file_state="static")))

    def test_unit_names(self):
        for name in ("getty@tty1.service", r"dev-disk-by\x2duuid.timer"):
            self.assertTrue(units.is_valid_unit_name(name), name)
        for name in ("-x.service", "x.socket", "../x.service", "a b.service", "", "a/b.service", "a..b.service"):
            self.assertFalse(units.is_valid_unit_name(name), name)

    def test_cinnamon_fixture_units(self):
        found = {u.name: u for u in units.parse_show((FIX / "cinnamon" / "systemctl-show.txt").read_text(), "system")}
        self.assertEqual(found["cups.service"].active, "active")


class ReadUnitsTests(unittest.TestCase):
    def test_not_loaded_units(self):
        listing = ("nginx.service enabled enabled\nold.service disabled enabled\ntpl@.service static -\n"
                   "al.service alias -\nbad name.service disabled -\nt.timer enabled enabled\n")
        seen = []

        def run(args):
            seen.append(args)
            return SHOW if args[1] == "show" or "show" in args else listing

        with tempfile.TemporaryDirectory() as tmp:
            etc = Path(tmp) / "etc/systemd/system"
            etc.mkdir(parents=True)
            (etc / "old.service").write_text("")
            found = {u.name: u for u in units.read_units("system", run, root=Path(tmp))}
        self.assertEqual(set(found), {"nginx.service", "foo.timer", "old.service", "t.timer"})
        old = found["old.service"]
        self.assertEqual((old.load, old.active, old.sub, old.file_state), ("not-loaded", "inactive", "dead",
                                                                           "disabled"))
        self.assertEqual(old.fragment, str(etc / "old.service"))
        self.assertEqual(found["t.timer"].fragment, "")
        self.assertTrue(all("--no-pager" in a and "--user" not in a for a in seen))
        self.assertIn("*.service", seen[0])

    def test_user_scope_adds_flag(self):
        seen = []
        units.read_units("user", lambda args: seen.append(args) or "")
        self.assertTrue(all("--user" in a for a in seen))


class MemoryTests(unittest.TestCase):
    def _cgroup(self, root: Path, *parts: str, current="52428800", file="10485760") -> None:
        d = root.joinpath(*parts)
        d.mkdir(parents=True)
        (d / "memory.current").write_text(current + "\n")
        (d / "memory.stat").write_text(f"anon 1\nfile {file}\nkernel 5\n")

    def test_service_memory(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            self._cgroup(root, "system.slice", "nginx.service")
            self.assertEqual(units.service_memory(unit(name="nginx.service"), root), 41943040)
            self.assertIsNone(units.service_memory(unit(name="none.service"), root))

    def test_floor_and_malformed(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            self._cgroup(root, "system.slice", "a.service", current="10", file="99")
            self.assertEqual(units.service_memory(unit(name="a.service"), root), 0)
            self._cgroup(root, "system.slice", "b.service", current="x")
            self.assertIsNone(units.service_memory(unit(name="b.service"), root))

    def test_user_session_slice_fallback_and_timer(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            self._cgroup(root, "user.slice/user-1000.slice/user@1000.service/session.slice", "pipewire.service")
            u = unit(name="pipewire.service", scope="user")
            self.assertEqual(units.service_memory(u, root, uid=1000), 41943040)
            self.assertIsNone(units.service_memory(u, root, uid=1001))
            self.assertIsNone(units.service_memory(unit(name="t.timer"), root))


if __name__ == "__main__":
    unittest.main()
