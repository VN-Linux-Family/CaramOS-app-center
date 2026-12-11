import tempfile
import unittest
from pathlib import Path

from caramos_app_center import memory
from caramos_app_center.memory import Proc
from caramos_app_center.model import Entry, Kind, Tab
from caramos_app_center.units import Unit


def entry(id, **kw):
    return Entry(id=id, name=id, kind=Kind.APP, tab=Tab.YOURS, section="windows", **kw)


def proc(pid, ppid=1, exe="", cgroup="/", appimage="", pss=1000):
    return Proc(pid=pid, ppid=ppid, uid=1000, exe=exe, cgroup=cgroup, appimage=appimage, pss=pss)


def unit(name, scope="system"):
    return Unit(name=name, scope=scope, description="", load="loaded", active="active", sub="running",
                file_state="enabled", fragment="", result="success", since="")


class AssignTests(unittest.TestCase):
    def test_parse_pss(self):
        self.assertEqual(memory.parse_pss("Rss: 2000 kB\nPss:  1234 kB\n"), 1263616)
        self.assertEqual(memory.parse_pss("Pss_Anon: 5 kB\n"), None)
        self.assertEqual(memory.parse_pss(""), None)

    def test_flatpak_by_cgroup(self):
        e = entry("flatpak:org.onlyoffice.desktopeditors", flatpak_id="org.onlyoffice.desktopeditors")
        p = proc(10, cgroup="/user.slice/app.slice/app-flatpak-org.onlyoffice.desktopeditors-4242.scope", pss=500)
        self.assertEqual(memory.assign_memory([p], [e], {}), {e.id: 500})

    def test_launcher_scope_with_and_without_launcher_segment(self):
        e = entry("deb:gnome-terminal", launchers=("org.gnome.Terminal.desktop",))
        a = proc(1, cgroup="/app.slice/app-gnome-org.gnome.Terminal-99.scope", pss=100)
        b = proc(2, cgroup="/app.slice/app-org.gnome.Terminal-98.scope", pss=200)
        self.assertEqual(memory.assign_memory([a, b], [e], {}), {e.id: 300})

    def test_scope_escape(self):
        e = entry("deb:chrome", launchers=("google-chrome.desktop",))
        p = proc(1, cgroup="/app.slice/app-gnome-google\\x2dchrome-7.scope", pss=100)
        self.assertEqual(memory.assign_memory([p], [e], {}), {e.id: 100})

    def test_zalo_by_appimage(self):
        e = entry("catalog:zalo-full", appimage="/usr/local/bin/Zalo.AppImage")
        p = proc(5, appimage="/usr/local/bin/Zalo.AppImage", exe="/tmp/.mount_x/zalo", pss=700)
        self.assertEqual(memory.assign_memory([p], [e], {}), {e.id: 700})

    def test_exe_owner(self):
        e = entry("deb:vlc", packages=("vlc", "libfoo:i386"))
        owners = {"/usr/bin/vlc": "vlc", "/usr/lib/i386/foo": "libfoo"}
        ps = [proc(1, exe="/usr/bin/vlc", pss=10), proc(2, exe="/usr/lib/i386/foo", pss=5)]
        self.assertEqual(memory.assign_memory(ps, [e], owners), {e.id: 15})

    def test_child_counts_to_parent(self):
        e = entry("deb:vlc", packages=("vlc",))
        ps = [proc(100, exe="/usr/bin/vlc", pss=10), proc(200, ppid=100, exe="/usr/bin/unknown", pss=5)]
        self.assertEqual(memory.assign_memory(ps, [e], {"/usr/bin/vlc": "vlc"}), {e.id: 15})

    def test_unreadable_pss_skipped(self):
        e = entry("deb:vlc", packages=("vlc",))
        ps = [proc(1, exe="/usr/bin/vlc", pss=None), proc(2, ppid=1, pss=8)]
        self.assertEqual(memory.assign_memory(ps, [e], {"/usr/bin/vlc": "vlc"}), {e.id: 8})

    def test_unit_process_not_counted_but_children_follow(self):
        e = entry("deb:nginx", packages=("nginx",), units=("nginx.service",))
        ps = [proc(1, cgroup="/system.slice/nginx.service", pss=999),
              proc(2, ppid=1, cgroup="/user.slice/x.scope", pss=4)]
        self.assertEqual(memory.assign_memory(ps, [e], {}), {e.id: 4})

    def test_parent_cycle_does_not_hang(self):
        ps = [proc(1, ppid=2), proc(2, ppid=1)]
        self.assertEqual(memory.assign_memory(ps, [entry("a")], {}), {})


class ServiceRamTests(unittest.TestCase):
    def make(self, root, name, current, file):
        d = Path(root) / "system.slice" / name
        d.mkdir(parents=True)
        (d / "memory.current").write_text(f"{current}\n")
        (d / "memory.stat").write_text(f"anon 1\nfile {file}\n")

    def test_service_ram_sums_units(self):
        with tempfile.TemporaryDirectory() as tmp:
            self.make(tmp, "a.service", 1000, 200)
            self.make(tmp, "b.service", 500, 100)
            e = entry("deb:ab", units=("a.service", "b.service", "gone.service"))
            other = entry("deb:other", units=("zzz.service",))
            us = [unit("a.service"), unit("b.service"), unit("a.service"), unit("gone.service")]
            self.assertEqual(memory.service_ram([e, other], us, Path(tmp)), {e.id: 1200})


class ReadProcessesTests(unittest.TestCase):
    def make(self, root, pid, ppid, uid, exe, cgroup, cmdline="", pss=None, environ=""):
        d = Path(root) / str(pid)
        d.mkdir()
        (d / "stat").write_text(f"{pid} (my (weird) name) S {ppid} 1 1 0 -1\n")
        (d / "status").write_text(f"Name:\tx\nUid:\t{uid}\t{uid}\t{uid}\t{uid}\n")
        (d / "cmdline").write_text(cmdline)
        (d / "cgroup").write_text(f"0::{cgroup}\n")
        if exe:
            (d / "exe").symlink_to(exe)
        if pss is not None:
            (d / "smaps_rollup").write_text(f"Rss: 9 kB\nPss: {pss} kB\n")
        (d / "environ").write_text(environ)

    def test_read(self):
        with tempfile.TemporaryDirectory() as tmp:
            script = Path(tmp) / "tool.py"
            script.write_text("")
            self.make(tmp, 10, 1, 1000, "/usr/bin/python3.12 (deleted)", "/user.slice/x.scope",
                      cmdline=f"python3\0-u\0{script}\0", pss=3, environ="A=b\0APPIMAGE=/opt/Z.AppImage\0")
            self.make(tmp, 11, 1, 0, "/usr/sbin/nginx", "/system.slice/nginx.service", pss=77,
                      environ="APPIMAGE=/no\0")
            self.make(tmp, 12, 2, 0, "", "/", cmdline="")  # kernel thread
            self.make(tmp, 13, 10, 1000, "/usr/bin/bash", "/y.scope", cmdline="bash\0/missing/file\0")
            (Path(tmp) / "self").mkdir()
            (Path(tmp) / "self" / "stat").write_text("garbage")
            got = {p.pid: p for p in memory.read_processes(Path(tmp), uid=1000)}
            self.assertEqual(sorted(got), [10, 11, 13])
            self.assertEqual(got[10], Proc(10, 1, 1000, str(script), "/user.slice/x.scope", "/opt/Z.AppImage", 3072))
            self.assertEqual((got[11].pss, got[11].appimage, got[11].exe), (None, "", "/usr/sbin/nginx"))
            self.assertEqual(got[13].exe, "/usr/bin/bash")


class ScriptPathTests(unittest.TestCase):
    def test_a_program_that_renamed_its_process_is_found_by_its_new_name(self):
        """Mint's Update Manager: setproctitle("mintUpdate") blanks the arguments; /usr/bin/mintupdate starts it."""

        with tempfile.TemporaryDirectory() as tmp:
            bin_dir = Path(tmp)
            (bin_dir / "mintupdate").write_text("")
            blanked = "mintUpdate" + "\0" * 40
            self.assertEqual(str(bin_dir / "mintupdate"),
                             memory._script_path("/usr/bin/python3.12", blanked, (bin_dir,)))
            # the script path still wins, and names that are not commands keep the interpreter
            script = bin_dir / "tool.py"
            script.write_text("")
            self.assertEqual(str(script), memory._script_path("/usr/bin/python3.12", f"mintUpdate\0{script}\0",
                                                              (bin_dir,)))
            for cmdline in ("python3\0-m\0module\0", "unknown-name\0\0", "", "./relative\0"):
                self.assertEqual("/usr/bin/python3.12", memory._script_path("/usr/bin/python3.12", cmdline,
                                                                            (bin_dir,), (bin_dir,)), cmdline)
            # a program that is not an interpreter is never renamed
            self.assertEqual("/usr/bin/firefox", memory._script_path("/usr/bin/firefox", "mintupdate\0", (bin_dir,)))


    def test_a_module_run_with_dash_m_is_its_file(self):
        """The App Center's own scan, `nice -n 10 python3 -m caramos_app_center.inventory`, was "python3.12"."""

        with tempfile.TemporaryDirectory() as tmp:
            lib = Path(tmp)
            (lib / "caramos_app_center").mkdir()
            (lib / "caramos_app_center/inventory.py").write_text("")
            (lib / "tool").mkdir()
            (lib / "tool/__main__.py").write_text("")
            run = lambda cmdline: memory._script_path("/usr/bin/python3.12", cmdline, (), (lib,))
            self.assertEqual(str(lib / "caramos_app_center/inventory.py"),
                             run("/usr/bin/python3\0-m\0caramos_app_center.inventory\0--apt-sizes\0x\0"))
            self.assertEqual(str(lib / "tool/__main__.py"), run("python3\0-m\0tool\0"))
            for cmdline in ("python3\0-m\0missing\0", "python3\0-m\0../../etc/x\0", "python3\0-m\0"):
                self.assertEqual("/usr/bin/python3.12", run(cmdline), cmdline)


class RamByEntryTests(unittest.TestCase):
    def test_sum(self):
        with tempfile.TemporaryDirectory() as tmp:
            d = Path(tmp) / "system.slice" / "n.service"
            d.mkdir(parents=True)
            (d / "memory.current").write_text("100")
            (d / "memory.stat").write_text("file 40\n")
            e = entry("deb:n", packages=("n",), units=("n.service",))
            got = memory.ram_by_entry([e], [unit("n.service")], [proc(1, exe="/usr/sbin/n", pss=5)],
                                      {"/usr/sbin/n": "n"}, cgroup_root=Path(tmp))
            self.assertEqual(got, {e.id: 65})


if __name__ == "__main__":
    unittest.main()
