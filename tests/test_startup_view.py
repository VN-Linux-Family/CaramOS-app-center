"""The Startup apps page (ui/startup.py) and its groups (desktop_files.startup_groups): everything that starts at
login, not only what Linux Mint's Startup Applications lists. GTK tests skip without a display; they run without a
.mo file, so they assert the English msgids."""

from __future__ import annotations

import shutil
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from caramos_app_center import desktop_files as df
from caramos_app_center.protected import load_protected
from test_search_view import NEEDS_DISPLAY, GtkCase

ROOT = Path(__file__).parents[1]
# What a CaramOS Cinnamon machine has in /etc/xdg/autostart (11/12, caram1.5.4), cut down to one file of each kind.
FILES = {
    "flameshot.desktop": "Name=Flameshot\nExec=flameshot\n",
    "mintupdate.desktop": "Name=Update Manager\nName[vi]=Trình Quản lý Cập nhật\nExec=mintupdate-launcher\n",
    "gnome-keyring-ssh.desktop": "Name=SSH Key Agent\nName[vi]=Đại diện khóa SSH\nExec=gnome-keyring-daemon --start "
                                 "--components=ssh\nOnlyShowIn=GNOME;Unity;MATE;\n",
    "gnome-keyring-secrets.desktop": "Name=Secret Storage Service\nExec=gnome-keyring-daemon --start "
                                     "--components=secrets\nOnlyShowIn=GNOME;Unity;MATE;\nNoDisplay=true\n",
    "org.fcitx.Fcitx5.desktop": "Name=Fcitx 5\nExec=fcitx5 -d --replace\nNoDisplay=true\n"
                                "OnlyShowIn=X-Cinnamon;GNOME;MATE;XFCE;LXQt;KDE;\n",
    "nm-applet.desktop": "Name=NetworkManager Applet\nExec=nm-applet\nNoDisplay=true\nNotShowIn=KDE;GNOME;\n",
    "cinnamon-settings-daemon-power.desktop": "Name=Power\nExec=csd-power\nNoDisplay=true\nOnlyShowIn=X-Cinnamon;\n",
    "cinnamon-settings-daemon-color.desktop": "Name=Color\nExec=csd-color\nNoDisplay=true\nOnlyShowIn=X-Cinnamon;\n",
    "sticky.desktop": "Name=Sticky Notes\nExec=sticky --autostart\nNoDisplay=true\n",
    "orca-autostart.desktop": "Name=Orca Screen Reader\nExec=orca\nNoDisplay=true\n"
                              "AutostartCondition=GSettings org.gnome.desktop.a11y.applications screen-reader-enabled\n",
    "caramos-theme.desktop": "Name=CaramOS Theme Applier\nExec=caramos-theme-apply\nNoDisplay=true\n"
                             "AutostartCondition=unless-exists caramos-theme-applied\n",
    "onboard-autostart.desktop": "Name=Onboard\nExec=onboard\nNoDisplay=true\nOnlyShowIn=Unity;MATE;\n",
    "print-applet.desktop": "Name=Print Queue Applet\nExec=system-config-printer-applet\n"
                            "NotShowIn=KDE;GNOME;Cinnamon;LXDE;Unity;\n",
}


class StartupFiles(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.system = self.tmp / "etc-xdg-autostart"
        self.home = self.tmp / "home"
        self.config = self.home / ".config"
        self.system.mkdir()
        (self.config / "autostart").mkdir(parents=True)
        for name, body in FILES.items():
            (self.system / name).write_text("[Desktop Entry]\nType=Application\n" + body, encoding="utf-8")

    def groups(self):
        items = df.scan_autostart(self.system, self.config / "autostart", df.desktop_names({"XDG_CURRENT_DESKTOP":
                                                                                             "X-Cinnamon"}), "vi")
        found = df.startup_groups(items, self.config)
        return [sorted(i.file_name for i in group) for group in (found.apps, found.settings, found.system)]


class StartupGroupsTests(StartupFiles):
    def test_mints_list_then_the_apps_with_their_own_setting_then_the_hidden_parts_that_still_start(self):
        apps, settings, system = self.groups()
        # Linux Mint's Startup Applications: files without NoDisplay that Cinnamon starts.
        self.assertEqual(["flameshot.desktop", "gnome-keyring-ssh.desktop", "mintupdate.desktop"], apps)
        self.assertEqual(["orca-autostart.desktop", "sticky.desktop"], settings)
        # Up to 11/12 the page left these out: the Vietnamese input method seemed not to start at all.
        self.assertEqual(["caramos-theme.desktop", "cinnamon-settings-daemon-color.desktop",
                          "cinnamon-settings-daemon-power.desktop", "gnome-keyring-secrets.desktop",
                          "nm-applet.desktop", "org.fcitx.Fcitx5.desktop"], system)

    def test_a_hidden_file_that_does_not_start_is_left_out(self):
        (self.config / "caramos-theme-applied").touch()   # unless-exists: done once
        (self.config / "autostart" / "nm-applet.desktop").write_text("[Desktop Entry]\nHidden=true\n",
                                                                       encoding="utf-8")
        system = self.groups()[2]
        self.assertNotIn("caramos-theme.desktop", system)
        self.assertNotIn("nm-applet.desktop", system)
        self.assertIn("org.fcitx.Fcitx5.desktop", system)

    def test_a_name_translated_in_the_files_gettext_domain(self):
        # gnome-keyring-ssh.desktop has no Name[vi]: its Vietnamese name is in the gnome-keyring catalog, which
        # Startup Applications reads (11/12: the page said "SSH Key Agent" next to Mint's "Đại diện khóa SSH").
        import subprocess

        po = self.tmp / "gnome-keyring.po"
        po.write_text('msgid ""\nmsgstr "Content-Type: text/plain; charset=UTF-8\\n"\n\n'
                      'msgid "SSH Key Agent"\nmsgstr "Đại diện khóa SSH"\n', encoding="utf-8")
        folder = self.tmp / "langpack" / "vi" / "LC_MESSAGES"
        folder.mkdir(parents=True)
        subprocess.run(["msgfmt", "-o", str(folder / "gnome-keyring.mo"), str(po)], check=True)
        fields = {"Name": "SSH Key Agent", "X-Ubuntu-Gettext-Domain": "gnome-keyring"}
        df._catalog.cache_clear()
        self.addCleanup(df._catalog.cache_clear)
        with patch.object(df, "GETTEXT_DIRS", (self.tmp / "langpack", self.tmp / "none")):
            self.assertEqual("Đại diện khóa SSH", df.localized_value(fields, "Name", "vi_VN.UTF-8"))
            self.assertEqual("SSH Key Agent", df.localized_value(fields, "Name", "en"))
            self.assertEqual("Other", df.localized_value({"Name": "Other"}, "Name", "vi"))

    def test_own_settings(self):
        item = lambda name, condition="": df.AutostartItem(name, name, "", "", "", True, "", "", False, True, condition)
        self.assertEqual(("org.x.sticky", "autostart", True), df.own_setting(item("sticky.desktop")))
        self.assertEqual(("org.gnome.desktop.a11y.applications", "screen-reader-enabled", False),
                         df.own_setting(item("orca-autostart.desktop", "GSettings org.gnome.desktop.a11y.applications "
                                                                       "screen-reader-enabled")))
        self.assertIsNone(df.own_setting(item("caramos-theme.desktop", "unless-exists caramos-theme-applied")))
        self.assertTrue(df.file_condition_holds(item("x.desktop", "if-exists /"), self.config))
        self.assertFalse(df.file_condition_holds(item("x.desktop", "if-exists nothing-here"), self.config))


class FakeSettings:
    def __init__(self, values) -> None:
        self.values = values
        self.props = SimpleNamespace(settings_schema=SimpleNamespace(list_keys=lambda: list(values)))

    def get_boolean(self, key):
        return self.values[key]

    def set_boolean(self, key, value):
        self.values[key] = value


@NEEDS_DISPLAY
class StartupViewTests(StartupFiles, GtkCase):
    def setUp(self) -> None:
        StartupFiles.setUp(self)
        GtkCase.setUp(self)

    def view(self, entries=None):
        from caramos_app_center.ui import startup

        self.opened = []
        self.sticky = FakeSettings({"autostart": False})
        self.a11y = FakeSettings({"screen-reader-enabled": False})
        schemas = {"org.x.sticky": self.sticky, "org.gnome.desktop.a11y.applications": self.a11y}
        real = startup.startup_groups
        protected = load_protected(ROOT / "usr/share/caramos-app-center/protected.json")
        with patch.object(startup, "load_protected", lambda: protected), patch.object(startup, "startup_groups",
                          lambda home, environ=None: real(home, {"XDG_CURRENT_DESKTOP": "X-Cinnamon", "LANGUAGE": "vi"},
                                                          self.system)):
            view = startup.StartupView(home=self.home, settings_of=schemas.get,
                                       entry_of=lambda name: (entries or {}).get(name),
                                       on_open_entry=lambda entry: self.opened.append(entry.id))
        return view

    def titles(self, view):
        return [row.get_title() for row in self.widgets(view, self.Adw.ActionRow)]

    def test_the_page_shows_everything_that_starts(self):
        view = self.view()
        titles = self.titles(view)
        self.assertEqual(["Đại diện khóa SSH", "Flameshot", "Trình Quản lý Cập nhật"], titles[:3])   # Đ sorts as D
        self.assertIn("Sticky Notes", titles)
        self.assertIn("Fcitx 5", titles)
        labels = [label.get_label() for label in self.widgets(view, self.Gtk.Label)]
        self.assertIn("Parts of the system that start at login", labels)
        self.assertIn("Start when their own setting is on", labels)

    def test_what_app_center_1_3_hid_comes_back_switched_off_as_in_mints_list(self):
        # App Center 1.0 to 1.3 switched an entry off with Hidden=true: in Cinnamon it left Linux Mint's Startup
        # Applications and this page (found in check round 1, 12/12).
        (self.config / "autostart" / "own.desktop").write_text(
            "[Desktop Entry]\nType=Application\nName=Own app\nExec=own\nHidden=true\n"
            "X-GNOME-Autostart-enabled=false\n", encoding="utf-8")
        view = self.view()
        self.assertIn("Own app", self.titles(view))
        (item,) = [i for i in view.items if i.file_name == "own.desktop"]
        self.assertFalse(item.enabled)
        self.assertIn("Hidden=false", (self.config / "autostart" / "own.desktop").read_text(encoding="utf-8"))

    def test_one_row_per_entry_and_a_click_opens_it(self):
        csd = SimpleNamespace(id="deb:cinnamon-settings-daemon", name="Cinnamon settings service", explanation="",
                              autostart=("cinnamon-settings-daemon-color.desktop",
                                         "cinnamon-settings-daemon-power.desktop"), icon="", kind=None)
        keyring = SimpleNamespace(id="deb:gnome-keyring", name="Password store", explanation="",
                                  autostart=("gnome-keyring-secrets.desktop", "gnome-keyring-ssh.desktop"), icon="",
                                  kind=None)
        entries = {name: csd for name in csd.autostart} | {name: keyring for name in keyring.autostart}
        with patch("caramos_app_center.ui.installed.entry_icon",
                   lambda entry, size: self.Gtk.Image(icon_name="application-x-executable")):
            view = self.view(entries)
            titles = self.titles(view)
            # The SSH agent keeps its own name: switching it off does not stop the whole password store.
            self.assertIn("Đại diện khóa SSH", titles)
            self.assertEqual(1, titles.count("Cinnamon settings service"))
            row = next(row for row in view.system_rows if row.get_title() == "Cinnamon settings service")
            row.emit("activated")
        self.assertEqual(["deb:cinnamon-settings-daemon"], self.opened)

    def test_an_apps_own_setting_is_switched_there(self):
        view = self.view()
        row = next(row for row in self.widgets(view, self.Adw.ActionRow) if row.get_title() == "Sticky Notes")
        switch = next(iter(self.widgets(row, self.Gtk.Switch)))
        switch.set_active(True)
        self.assertTrue(self.sticky.values["autostart"])
        # The screen reader's condition is shown, not switched: turning it on starts reading aloud at once.
        orca = next(row for row in self.widgets(view, self.Adw.ActionRow) if row.get_title() == "Orca Screen Reader")
        self.assertEqual([], list(self.widgets(orca, self.Gtk.Switch)))


if __name__ == "__main__":
    unittest.main()
