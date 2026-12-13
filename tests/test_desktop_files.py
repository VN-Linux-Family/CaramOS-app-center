import os
import shutil
import tempfile
import unittest
from pathlib import Path

from caramos_app_center import desktop_files as df

DATA = Path(__file__).parent / "data" / "desktop"
CINNAMON = ["X-Cinnamon"]
XFCE = ["XFCE"]


class DesktopFilesTest(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.system = self.tmp / "system"
        self.user = self.tmp / "user"
        self.system.mkdir()
        self.user.mkdir()

    def put(self, directory, name, text=None):
        path = directory / name
        path.parent.mkdir(parents=True, exist_ok=True)
        if text is None:
            shutil.copy(DATA / name, path)
        else:
            path.write_text(text, encoding="utf-8")
        return path

    def scan(self, names=CINNAMON, lang="vi"):
        return df.scan_launchers([self.user, self.system], names, lang)

    def test_localized_name_prefers_vi(self):
        self.put(self.system, "files.desktop")
        (launcher,) = self.scan()
        self.assertEqual(launcher.name, "Tệp")
        self.assertEqual(launcher.generic_name, "File Manager")
        self.assertEqual(launcher.categories, ("Utility", "FileManager"))
        self.assertEqual(self.scan(lang="en")[0].name, "Files")

    def test_only_show_in_and_not_show_in(self):
        only = df.parse_desktop((DATA / "xfce-only.desktop").read_text())
        self.assertFalse(df.shown_in(only, CINNAMON))
        self.assertTrue(df.shown_in(only, XFCE))
        not_in = df.parse_desktop((DATA / "not-xfce.desktop").read_text())
        self.assertTrue(df.shown_in(not_in, CINNAMON))
        self.assertFalse(df.shown_in(not_in, ["xfce"]))

    def test_desktop_names_splits_list(self):
        self.assertEqual(df.desktop_names({"XDG_CURRENT_DESKTOP": "ubuntu:GNOME"}), ["ubuntu", "GNOME"])
        self.assertEqual(df.desktop_names({}), [])

    def test_cinnamon_shows_launchers_made_for_gnome(self):
        # Mint's Cinnamon menu lists gnome-terminal, whose launcher says OnlyShowIn=GNOME;Unity;
        cinnamon = df.desktop_names({"XDG_CURRENT_DESKTOP": "X-Cinnamon"})
        xfce = df.desktop_names({"XDG_CURRENT_DESKTOP": "XFCE"})
        self.assertEqual(["X-Cinnamon", "GNOME"], cinnamon)
        self.assertEqual(["XFCE"], xfce)
        self.assertEqual(["X-Cinnamon", "GNOME"], df.desktop_names({"XDG_CURRENT_DESKTOP": "X-Cinnamon:GNOME"}))
        self.put(self.system, "terminal.desktop",
                 "[Desktop Entry]\nType=Application\nName=Terminal\nExec=gnome-terminal\nOnlyShowIn=GNOME;Unity;\n")
        self.assertEqual([True], [l.visible for l in self.scan(names=cinnamon)])
        self.assertEqual([False], [l.visible for l in self.scan(names=xfce)])

    def test_cinnamon_keeps_what_gnome_leaves_out(self):
        # Cinnamon starts nm-applet, whose autostart file says NotShowIn=KDE;GNOME;: cinnamon-session and the
        # Cinnamon menu take GNOME's OnlyShowIn, not its NotShowIn.
        cinnamon = df.desktop_names({"XDG_CURRENT_DESKTOP": "X-Cinnamon"})
        self.put(self.system, "nm-applet.desktop", "[Desktop Entry]\nType=Application\nName=Network\nExec=nm-applet\n"
                                                   "NotShowIn=KDE;GNOME;\n")
        self.assertEqual(["nm-applet.desktop"], [item.file_name for item in self.autostart(cinnamon)])
        self.assertEqual([], self.autostart(["GNOME"]))
        self.assertFalse(df.shown_in({"NotShowIn": "GNOME;X-Cinnamon;"}, cinnamon))
        # cinnamon-session does not start system-config-printer's applet (NotShowIn=KDE;GNOME;Cinnamon;LXDE;Unity;),
        # and Linux Mint's Startup Applications does not list it (2026-12-11).
        self.assertFalse(df.shown_in({"NotShowIn": "KDE;GNOME;Cinnamon;LXDE;Unity;"}, cinnamon))

    def test_add_and_remove_an_app_at_login(self):
        # Startup apps (ui/startup.py): an app of the menu added like Mint's Startup Applications adds one, then taken
        # away again; a system file can only be switched off.
        self.put(self.tmp / "apps", "org.example.Notes.desktop", "[Desktop Entry]\nType=Application\nName=Notes\n"
                                                         "Name[vi]=Ghi chú\nExec=notes %U\nIcon=notes\nCategories=Office;\n"
                                                         "MimeType=text/plain;\n")
        launcher = next(l for l in df.scan_launchers([self.tmp / "apps"], ["X-Cinnamon"], "vi")
                        if l.desktop_id == "org.example.Notes.desktop")
        self.assertEqual("org.example.Notes.desktop", df.add_autostart(launcher, self.user))
        text = (self.user / "org.example.Notes.desktop").read_text()
        self.assertIn("Name[vi]=Ghi chú\n", text)
        self.assertIn("Exec=notes %U\n", text)
        self.assertIn("X-GNOME-Autostart-enabled=true\n", text)
        self.assertNotIn("MimeType", text)
        self.assertNotIn(df.OVERRIDE_KEY, text)
        item = next(i for i in self.autostart(["X-Cinnamon"]) if i.file_name == "org.example.Notes.desktop")
        self.assertTrue(item.enabled and df.removable(item))
        df.remove_autostart(item, self.user)
        self.assertFalse((self.user / "org.example.Notes.desktop").exists())
        self.put(self.system, "blueman.desktop", "[Desktop Entry]\nType=Application\nName=Blueman\nExec=blueman-applet\n")
        system = next(i for i in self.autostart(["X-Cinnamon"]) if i.file_name == "blueman.desktop")
        self.assertFalse(df.removable(system))
        with self.assertRaises(ValueError):
            df.remove_autostart(system, self.user)

    def test_no_display_autostart_files_are_marked(self):
        # Warpinator and Notes start only when their own setting says so; Linux Mint does not list them either.
        self.put(self.system, "sticky.desktop", "[Desktop Entry]\nType=Application\nName=Notes\nExec=sticky\n"
                                                "NoDisplay=true\n")
        self.put(self.system, "flameshot.desktop", "[Desktop Entry]\nType=Application\nName=Flameshot\nExec=flameshot\n")
        items = {item.file_name: item.no_display for item in self.autostart(["X-Cinnamon"])}
        self.assertEqual({"sticky.desktop": True, "flameshot.desktop": False}, items)

    def test_application_dirs_order(self):
        dirs = df.application_dirs(Path("/home/u"), {})
        self.assertEqual(
            [str(d) for d in dirs],
            [
                "/home/u/.local/share/applications",
                "/home/u/.local/share/flatpak/exports/share/applications",
                "/var/lib/flatpak/exports/share/applications",
                "/usr/local/share/applications",
                "/usr/share/applications",
            ],
        )

    def test_user_launcher_overrides_system(self):
        self.put(self.system, "files.desktop")
        self.put(self.user, "files.desktop", "[Desktop Entry]\nType=Application\nName=Mine\nExec=x\n")
        launchers = self.scan()
        self.assertEqual([(l.desktop_id, l.name) for l in launchers], [("files.desktop", "Mine")])

    def test_nodisplay_and_tryexec_hide(self):
        self.put(self.system, "nodisplay.desktop")
        self.put(self.system, "tryexec.desktop")
        self.put(self.system, "xfce-only.desktop")
        launchers = {l.desktop_id: l for l in self.scan()}
        self.assertEqual(len(launchers), 3)
        self.assertFalse(launchers["nodisplay.desktop"].visible)
        self.assertFalse(launchers["tryexec.desktop"].visible)
        self.assertFalse(launchers["xfce-only.desktop"].visible)

    def test_hidden_user_file_deletes_launcher(self):
        self.put(self.system, "files.desktop")
        self.put(self.user, "files.desktop", "[Desktop Entry]\nType=Application\nName=Files\nHidden=true\n")
        self.assertEqual(self.scan(), [])

    def test_hidden_user_file_without_name_deletes_launcher(self):
        self.put(self.system, "files.desktop")
        self.put(self.user, "files.desktop", "[Desktop Entry]\nHidden=true\n")
        self.assertEqual(self.scan(), [])

    def test_broken_files_are_skipped(self):
        (self.system / "binary.desktop").write_bytes(b"\xff\xfe")
        self.put(self.system, "noname.desktop", "[Desktop Entry]\nType=Application\nExec=x\n")
        self.put(self.system, "link.desktop", "[Desktop Entry]\nType=Link\nName=Web\nURL=http://x\n")
        self.put(self.system, "files.desktop")
        self.assertEqual([l.desktop_id for l in self.scan()], ["files.desktop"])

    def test_nested_id_uses_dash(self):
        self.put(self.system, "files.desktop")
        self.put(self.system, "kde/files.desktop", (DATA / "files.desktop").read_text())
        self.assertIn("kde-files.desktop", [l.desktop_id for l in self.scan()])

    def test_flatpak_and_appimage(self):
        self.put(self.system, "krita.desktop")
        self.put(self.system, "foo-appimage.desktop")
        launchers = {l.desktop_id: l for l in self.scan()}
        self.assertEqual(launchers["krita.desktop"].flatpak_id, "org.kde.krita")
        self.assertEqual(launchers["foo-appimage.desktop"].appimage, "/home/user/Apps/Foo.AppImage")

    def autostart(self, names=CINNAMON):
        return df.scan_autostart(self.system, self.user, names, "vi")

    def test_autostart_user_override_disables(self):
        self.put(self.system, "autostart-sample.desktop")
        (item,) = self.autostart()
        self.assertTrue(item.enabled)
        self.assertEqual(item.name, "Đồng bộ")
        self.put(self.user, "autostart-sample.desktop", "[Desktop Entry]\nType=Application\nHidden=true\n")
        (item,) = self.autostart()
        self.assertFalse(item.enabled)
        self.assertEqual(item.exec, "synctool --background")
        self.assertFalse(item.ours)

    def test_autostart_for_other_desktop_not_listed(self):
        self.put(
            self.system,
            "x.desktop",
            "[Desktop Entry]\nType=Application\nName=X\nExec=x\nOnlyShowIn=KDE;\n",
        )
        self.assertEqual(self.autostart(), [])

    def test_set_autostart_off_in_cinnamon_is_linux_mints_switch(self):
        # Linux Mint's Startup Applications switches with X-GNOME-Autostart-enabled; Hidden=true is its remove button,
        # and App Center 1.0 to 1.3 wrote it: the entry left Mint's list (found in check round 1, 12/12).
        self.put(self.system, "autostart-sample.desktop")
        (item,) = self.autostart()
        target = self.tmp / "config" / "autostart"  # missing directory is created
        df.set_autostart(item, False, target, CINNAMON)
        text = (target / "autostart-sample.desktop").read_text(encoding="utf-8")
        self.assertIn("Hidden=false", text)
        self.assertNotIn("Hidden=true", text)
        self.assertIn("X-GNOME-Autostart-enabled=false", text)
        self.assertIn(f"{df.OVERRIDE_KEY}=true", text)
        self.assertIn("Exec=synctool --background", text)
        self.assertEqual([p.name for p in target.iterdir()], ["autostart-sample.desktop"])
        (again,) = df.scan_autostart(self.system, target, CINNAMON, "vi")
        self.assertFalse(again.enabled)
        self.assertFalse(again.hidden)   # Mint's list keeps it, switched off
        self.assertTrue(again.ours)
        self.assertEqual(["autostart-sample.desktop"],
                         [i.file_name for i in df.startup_groups([again], self.tmp / "config").apps])

    def test_set_autostart_off_in_xfce_is_session_and_startups_box(self):
        # xfce4-session reads Hidden (and X-XFCE-Autostart-Override), not X-GNOME-Autostart-enabled.
        self.put(self.system, "autostart-sample.desktop")
        (item,) = self.autostart(XFCE)
        df.set_autostart(item, False, self.user, XFCE)
        text = (self.user / "autostart-sample.desktop").read_text(encoding="utf-8")
        self.assertIn("Hidden=true", text)
        self.assertIn("X-GNOME-Autostart-enabled=false", text)
        (again,) = self.autostart(XFCE)
        self.assertFalse(again.enabled)
        self.assertEqual(["autostart-sample.desktop"],   # Xfce lists it, switched off
                         [i.file_name for i in df.startup_groups([again], self.tmp, mint=False).apps])
        df.set_autostart(again, True, self.user, XFCE)
        self.assertFalse((self.user / "autostart-sample.desktop").exists())
        self.assertTrue(self.autostart(XFCE)[0].enabled)

    def test_xfce_starts_what_says_x_gnome_autostart_enabled_false(self):
        self.put(self.system, "g.desktop", "[Desktop Entry]\nType=Application\nName=G\nExec=g\n"
                                           "X-GNOME-Autostart-enabled=false\n")
        self.assertFalse(self.autostart(CINNAMON)[0].enabled)
        self.assertTrue(self.autostart(XFCE)[0].enabled)

    def test_hidden_entries_leave_mints_list_but_not_xfces(self):
        self.put(self.system, "autostart-sample.desktop")
        self.put(self.user, "autostart-sample.desktop", "[Desktop Entry]\nType=Application\nHidden=true\n")
        (item,) = self.autostart()
        self.assertTrue(item.hidden)
        self.assertEqual([], df.startup_groups([item], self.tmp).apps)
        self.assertEqual([item], df.startup_groups([item], self.tmp, mint=False).apps)

    def test_the_systems_autostart_folders_follow_xdg_config_dirs(self):
        self.assertEqual([Path("/etc/xdg/xdg-cinnamon/autostart"), Path("/etc/xdg/autostart")],
                         df.autostart_dirs({"XDG_CONFIG_DIRS": "/etc/xdg/xdg-cinnamon:/etc/xdg:/etc/xdg"}))
        self.assertEqual([Path("/etc/xdg/autostart")], df.autostart_dirs({}))
        self.assertEqual([Path("/etc/xdg/autostart")], df.autostart_dirs({"XDG_CONFIG_DIRS": "relative:"}))

    def test_cinnamons_own_folder_wins_as_in_linux_mints_list(self):
        # CaramOS switches the print queue icon off for Cinnamon only, in /etc/xdg/xdg-cinnamon/autostart. Up to
        # 12/12 the App Center read /etc/xdg/autostart alone and said it started (found in check round 1).
        cinnamon = self.tmp / "xdg-cinnamon" / "autostart"
        self.put(self.system, "print-applet.desktop", "[Desktop Entry]\nType=Application\nName=Print\n"
                                                      "Exec=system-config-printer-applet\n")
        self.put(cinnamon, "print-applet.desktop", "[Desktop Entry]\nType=Application\nName=Print\nHidden=true\n")
        (item,) = df.scan_autostart([cinnamon, self.system], self.user, CINNAMON, "vi")
        self.assertFalse(item.enabled)
        self.assertEqual(str(cinnamon / "print-applet.desktop"), item.system_path)
        groups = df.startup_groups([item], self.tmp)
        self.assertEqual(([], [], []), (groups.apps, groups.settings, groups.system))
        (alone,) = df.scan_autostart(self.system, self.user, CINNAMON, "vi")
        self.assertTrue(alone.enabled)

    def test_repair_brings_back_what_the_app_center_switched_off_with_hidden(self):
        self.put(self.system, "autostart-sample.desktop")
        old = ("[Desktop Entry]\nType=Application\nName=Đồng bộ\nExec=synctool --background\nHidden=true\n"
               f"X-GNOME-Autostart-enabled=false\n{df.OVERRIDE_KEY}=true\n")
        self.put(self.user, "autostart-sample.desktop", old)
        # Mint's remove button over a system entry: it stays removed.
        self.put(self.system, "mine.desktop", "[Desktop Entry]\nType=Application\nName=Mine\nExec=m\n")
        theirs = "[Desktop Entry]\nType=Application\nHidden=true\n"
        self.put(self.user, "mine.desktop", theirs)
        # The account's own file (Flameshot's from /etc/skel) that App Center 1.3 switched off: no marker, since the
        # file was not ours; Mint's remove button deletes such a file, so Hidden=true there was the App Center's.
        own = ("[Desktop Entry]\nName=Flameshot\nExec=flameshot\nType=Application\nHidden=true\n"
               "X-GNOME-Autostart-enabled=false\n")
        self.put(self.user, "flameshot.desktop", own)
        self.assertEqual([], df.repair_overrides(self.user, self.system, XFCE))   # in Xfce Hidden=true is the switch
        self.assertEqual(old, (self.user / "autostart-sample.desktop").read_text(encoding="utf-8"))
        self.assertEqual(["autostart-sample.desktop", "flameshot.desktop"],
                         df.repair_overrides(self.user, self.system, CINNAMON))
        self.assertEqual(theirs, (self.user / "mine.desktop").read_text(encoding="utf-8"))
        items = {i.file_name: i for i in self.autostart()}
        self.assertEqual((False, False, True), (items["autostart-sample.desktop"].enabled,
                                                items["autostart-sample.desktop"].hidden,
                                                items["autostart-sample.desktop"].ours))
        self.assertEqual((False, False, False), (items["flameshot.desktop"].enabled, items["flameshot.desktop"].hidden,
                                                 items["flameshot.desktop"].ours))
        self.assertIn("Name=Flameshot", (self.user / "flameshot.desktop").read_text(encoding="utf-8"))
        self.assertEqual([], df.repair_overrides(self.user, self.system, CINNAMON))   # once
        item = items["autostart-sample.desktop"]
        df.set_autostart(item, True, self.user, CINNAMON)   # and it can be switched on again
        self.assertTrue(next(i for i in self.autostart() if i.file_name == "autostart-sample.desktop").enabled)

    def test_the_welcome_screen_is_an_app_switched_by_its_own_box(self):
        # Owner check 13/12 (role rule of 12/12): Linux Mint's Welcome Screen sits among the parts of the system because
        # its file says NoDisplay=true, yet a person may switch it off. Its switch is the file its own "Show this
        # dialog at startup" box writes, so the two always agree.
        self.put(self.system, "mintwelcome.desktop", "[Desktop Entry]\nType=Application\nName=mintwelcome\n"
                                                     "Exec=mintwelcome-launcher\nNoDisplay=true\n")
        home = self.tmp / "home"
        flag = home / ".linuxmint/mintwelcome/norun.flag"
        scan = lambda: df.scan_autostart(self.system, self.user, CINNAMON, "vi", home=home)
        (item,) = scan()
        self.assertTrue(item.enabled)
        self.assertTrue(df.is_app(item))
        self.assertEqual(["mintwelcome.desktop"], [i.file_name for i in df.startup_groups([item], self.tmp).apps])
        old_umask = os.umask(0o002)   # a desktop session's
        try:
            df.set_autostart(item, False, self.user, CINNAMON, home=home)
        finally:
            os.umask(old_umask)
        self.assertTrue(flag.is_file())
        self.assertEqual(0o644, flag.stat().st_mode & 0o777)   # round 2: it was 0664
        self.assertEqual([], list(self.user.iterdir()))   # no file of its own: the box's file says it
        (item,) = scan()
        self.assertFalse(item.enabled)
        self.assertEqual(["mintwelcome.desktop"], [i.file_name for i in df.startup_groups([item], self.tmp).apps])
        df.set_autostart(item, True, self.user, CINNAMON, home=home)
        self.assertFalse(flag.exists())
        self.assertEqual([], list(self.user.iterdir()))
        self.assertTrue(scan()[0].enabled)
        # Switched off another way (Mint's Startup Applications, an old App Center): on takes both away.
        self.put(self.user, "mintwelcome.desktop", "[Desktop Entry]\nType=Application\nName=mintwelcome\n"
                                                   "Exec=mintwelcome-launcher\nNoDisplay=true\nHidden=true\n")
        flag.parent.mkdir(parents=True, exist_ok=True)
        flag.touch()
        (item,) = scan()
        self.assertFalse(item.enabled)
        df.set_autostart(item, True, self.user, CINNAMON, home=home)
        self.assertFalse(flag.exists())
        self.assertTrue(scan()[0].enabled)

    def test_set_autostart_on_removes_only_our_override(self):
        self.put(self.system, "autostart-sample.desktop")
        (item,) = self.autostart()
        df.set_autostart(item, False, self.user, CINNAMON)
        (ours,) = self.autostart()
        df.set_autostart(ours, True, self.user, CINNAMON)
        self.assertFalse((self.user / "autostart-sample.desktop").exists())
        self.assertTrue(self.autostart()[0].enabled)

        self.put(
            self.user,
            "autostart-sample.desktop",
            "[Desktop Entry]\nType=Application\nName=Mine\nExec=m\nHidden=true\n",
        )
        (theirs,) = self.autostart()
        self.assertFalse(theirs.ours)
        df.set_autostart(theirs, True, self.user, CINNAMON)
        text = (self.user / "autostart-sample.desktop").read_text(encoding="utf-8")
        self.assertIn("Hidden=false", text)
        self.assertIn("X-GNOME-Autostart-enabled=true", text)
        self.assertNotIn(df.OVERRIDE_KEY, text)
        self.assertTrue(self.autostart()[0].enabled)


if __name__ == "__main__":
    unittest.main()
