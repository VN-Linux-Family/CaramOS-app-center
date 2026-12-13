"""The Startup apps page (ui/startup.py) and its groups (desktop_files.startup_groups): everything that starts at
login, not only what Linux Mint's Startup Applications lists, grouped by what it is: the apps have a switch, the parts
of the system do not. GTK tests skip without a display; they run without a .mo file, so they assert the English
msgids."""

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
    def test_the_apps_then_the_apps_with_their_own_setting_then_the_parts_of_the_system(self):
        apps, settings, system = self.groups()
        # Owner 12/12: Linux Mint's Startup Applications also lists the SSH key agent and Update Manager, with a
        # switch; they are parts of the system all the same.
        self.assertEqual(["flameshot.desktop"], apps)
        self.assertEqual(["orca-autostart.desktop", "sticky.desktop"], settings)
        # Up to 11/12 the page left the hidden ones out: the Vietnamese input method seemed not to start at all.
        self.assertEqual(["caramos-theme.desktop", "cinnamon-settings-daemon-color.desktop",
                          "cinnamon-settings-daemon-power.desktop", "gnome-keyring-secrets.desktop",
                          "gnome-keyring-ssh.desktop", "mintupdate.desktop", "nm-applet.desktop",
                          "org.fcitx.Fcitx5.desktop"], system)

    def test_a_part_that_does_not_start_is_left_out_unless_this_account_switched_it_off(self):
        (self.config / "caramos-theme-applied").touch()   # unless-exists: done once
        # Linux Mint's remove button over the network icon: it no longer starts, and the page says so.
        (self.config / "autostart" / "nm-applet.desktop").write_text("[Desktop Entry]\nHidden=true\n",
                                                                       encoding="utf-8")
        items = df.scan_autostart(self.system, self.config / "autostart", df.desktop_names({"XDG_CURRENT_DESKTOP":
                                                                                             "X-Cinnamon"}), "vi")
        system = {item.file_name: item for item in df.startup_groups(items, self.config).system}
        self.assertNotIn("caramos-theme.desktop", system)
        self.assertFalse(system["nm-applet.desktop"].enabled)
        self.assertTrue(df.switched_off(system["nm-applet.desktop"]))
        self.assertTrue(system["org.fcitx.Fcitx5.desktop"].enabled)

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


INVENTORY = ROOT / "tests" / "data" / "inventory"
CINNAMON = df.desktop_names({"XDG_CURRENT_DESKTOP": "X-Cinnamon"})
XFCE = df.desktop_names({"XDG_CURRENT_DESKTOP": "XFCE"})


class GroupsByRoleTests(unittest.TestCase):
    """Owner 12/12: "đâu phải mint là đúng" — the groups follow what an entry is, not whether Linux Mint's Startup
    Applications shows it. Mint hides the input method, which is a part of the system, and shows the Bluetooth icon
    with a switch, although the computer needs it. Read from the autostart folders of fresh CaramOS installs."""

    def setUp(self) -> None:
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.config = self.tmp / "config"
        self.user = self.config / "autostart"

    def load(self, edition: str) -> None:
        self.system = self.tmp / "etc-xdg-autostart"
        shutil.copytree(INVENTORY / edition / "autostart", self.system)
        shutil.copytree(INVENTORY / edition / "autostart-user", self.user)

    def scan(self, names, system=None):
        return df.scan_autostart(system or self.system, self.user, names, "vi")

    def groups(self, names, system=None):
        found = df.startup_groups(self.scan(names, system), self.config, mint=not df.is_xfce(names))
        return [sorted(i.file_name for i in group) for group in (found.apps, found.settings, found.system)]

    def item(self, names, file_name, system=None):
        return next(i for i in self.scan(names, system) if i.file_name == file_name)

    def test_cinnamon_only_the_persons_apps_have_a_switch(self):
        self.load("cinnamon")
        apps, settings, system = self.groups(CINNAMON)
        # The Welcome Screen says NoDisplay=true, yet a person may switch it off (owner check 13/12).
        self.assertEqual(["flameshot.desktop", "mintwelcome.desktop"], apps)
        self.assertEqual(["orca-autostart.desktop", "sticky.desktop", "warpinator-autostart.desktop"], settings)
        # Mint's list shows these with a switch; switching one off loses the Bluetooth icon, the tray icons, the SSH
        # agent, the update notices, System Reports or the NVIDIA switch.
        for name in ("blueman", "xapp-sn-watcher", "gnome-keyring-ssh", "mintupdate", "mintreport", "nvidia-prime",
                     "org.fcitx.Fcitx5", "nm-applet", "polkit-gnome-authentication-agent-1"):
            self.assertIn(f"{name}.desktop", system)
        self.assertEqual("bluetooth", df.system_role(self.item(CINNAMON, "blueman.desktop")))
        self.assertEqual("tray", df.system_role(self.item(CINNAMON, "xapp-sn-watcher.desktop")))

    def test_xfce_only_the_persons_apps_have_a_switch(self):
        self.load("xfce")
        apps, settings, system = self.groups(XFCE)
        # flameshot says Hidden=true: listed, switched off, as in Session and Startup.
        self.assertEqual(["flameshot.desktop", "mintwelcome.desktop"], apps)
        self.assertEqual(["sticky.desktop", "warpinator-autostart.desktop"], settings)
        for name in ("xfsettingsd", "xiccd", "blueman", "print-applet", "xfce4-power-manager", "xfce4-notifyd",
                     "light-locker", "xscreensaver", "mintupdate", "mintreport", "xapp-sn-watcher", "nvidia-prime"):
            self.assertIn(f"{name}.desktop", system)

    def test_the_print_queue_icon_is_a_part_of_the_system_where_it_starts(self):
        # system-config-printer's applet says NotShowIn=Cinnamon; a copy without it starts in Cinnamon too.
        self.load("cinnamon")
        text = (self.system / "print-applet.desktop").read_text(encoding="utf-8")
        (self.system / "print-applet.desktop").write_text(text.replace("NotShowIn=", "X-Was-NotShowIn="),
                                                          encoding="utf-8")
        self.assertIn("print-applet.desktop", self.groups(CINNAMON)[2])
        self.assertEqual("printing", df.system_role(self.item(CINNAMON, "print-applet.desktop")))

    def test_what_the_person_installed_has_a_switch(self):
        self.load("cinnamon")
        # An app whose package put its entry in /etc/xdg/autostart, and one that added its own to this account.
        (self.system / "dropbox.desktop").write_text("[Desktop Entry]\nType=Application\nName=Dropbox\n"
                                                     "Exec=dropbox start -i\n", encoding="utf-8")
        (self.user / "zalo.desktop").write_text("[Desktop Entry]\nType=Application\nName=Zalo\nExec=zalo --hidden\n",
                                                encoding="utf-8")
        # A file of this account's own named like a part of the system, with no system file under it: it is the
        # person's, so it has a switch.
        (self.user / "caramos-own.desktop").write_text("[Desktop Entry]\nType=Application\nName=Mine\nExec=mine\n",
                                                       encoding="utf-8")
        apps = self.groups(CINNAMON)[0]
        self.assertEqual(["caramos-own.desktop", "dropbox.desktop", "flameshot.desktop", "mintwelcome.desktop",
                          "zalo.desktop"], apps)
        self.assertEqual("", df.system_role(self.item(CINNAMON, "dropbox.desktop")))

    def test_xfces_tips_and_clipboard_history_are_apps(self):
        self.load("xfce")
        for name in ("xfce4-tips-autostart", "xfce4-clipman-plugin-autostart", "xfce4-screensaver"):
            (self.system / f"{name}.desktop").write_text(f"[Desktop Entry]\nType=Application\nName={name}\n"
                                                         f"Exec={name}\n", encoding="utf-8")
        apps, _settings, system = self.groups(XFCE)
        self.assertEqual(["flameshot.desktop", "mintwelcome.desktop", "xfce4-clipman-plugin-autostart.desktop",
                          "xfce4-tips-autostart.desktop"], apps)
        self.assertIn("xfce4-screensaver.desktop", system)

    def test_the_apps_are_what_installeds_filter_counts(self):
        # Installed's "Starts at login" filter counts the apps of the page's first group that are on (owner 12/12).
        self.load("cinnamon")
        (self.user / "zalo.desktop").write_text("[Desktop Entry]\nType=Application\nName=Zalo\nExec=zalo\n",
                                                encoding="utf-8")
        items = self.scan(CINNAMON)
        apps = sorted(i.file_name for i in items if df.is_app(i))
        self.assertEqual(apps, self.groups(CINNAMON)[0])
        self.assertEqual(["flameshot.desktop", "mintwelcome.desktop", "zalo.desktop"], apps)
        self.assertFalse(df.is_app(self.item(CINNAMON, "blueman.desktop")))
        self.assertFalse(df.is_app(self.item(CINNAMON, "sticky.desktop")))

    def test_a_file_that_runs_nothing_is_left_out(self):
        # Linux Mint's /etc/xdg/xdg-xfce/autostart/xfce4-tips-autostart.desktop says only Hidden=true, over a program
        # that CaramOS does not install: the page showed "xfce4-tips-autostart" with a switch (12/12).
        self.load("xfce")
        mint = self.tmp / "xdg-xfce-autostart"
        mint.mkdir()
        (mint / "xfce4-tips-autostart.desktop").write_text("[Desktop Entry]\nHidden=true\n", encoding="utf-8")
        self.assertNotIn("xfce4-tips-autostart.desktop", sum(self.groups(XFCE, [mint, self.system]), []))

    def test_a_part_switched_off_in_mints_list_shows_off_and_turns_back_on_as_mint_does(self):
        self.load("cinnamon")
        original = (self.system / "blueman.desktop").read_text(encoding="utf-8")
        # What Linux Mint's switch writes: a copy of the system's entry that says X-GNOME-Autostart-enabled=false.
        (self.user / "blueman.desktop").write_text(original.rstrip("\n") + "\nX-GNOME-Autostart-enabled=false\n",
                                                   encoding="utf-8")
        found = df.startup_groups(self.scan(CINNAMON), self.config)
        (blueman,) = [i for i in found.system if i.file_name == "blueman.desktop"]
        self.assertNotIn(blueman, found.apps)
        self.assertFalse(blueman.enabled)
        self.assertTrue(df.switched_off(blueman))
        df.set_autostart(blueman, True, self.user, CINNAMON)   # "Turn back on"
        text = (self.user / "blueman.desktop").read_text(encoding="utf-8")
        self.assertIn("X-GNOME-Autostart-enabled=true", text)   # what Mint's switch writes to turn it on
        self.assertNotIn("Hidden=true", text)
        again = self.item(CINNAMON, "blueman.desktop")
        self.assertTrue(again.enabled)
        self.assertFalse(df.switched_off(again))
        # Mint's remove button (Hidden=true) takes it off Mint's list; here it shows off, and comes back on.
        (self.user / "xapp-sn-watcher.desktop").write_text("[Desktop Entry]\nType=Application\nHidden=true\n",
                                                           encoding="utf-8")
        watcher = self.item(CINNAMON, "xapp-sn-watcher.desktop")
        self.assertIn(watcher, df.startup_groups(self.scan(CINNAMON), self.config).system)
        self.assertTrue(df.switched_off(watcher))
        df.set_autostart(watcher, True, self.user, CINNAMON)
        self.assertTrue(self.item(CINNAMON, "xapp-sn-watcher.desktop").enabled)
        self.assertFalse(self.item(CINNAMON, "xapp-sn-watcher.desktop").hidden)   # back in Mint's list

    def test_what_an_old_app_center_switched_off_comes_back_by_taking_its_file_away(self):
        self.load("cinnamon")
        df.set_autostart(self.item(CINNAMON, "mintupdate.desktop"), False, self.user, CINNAMON)
        off = self.item(CINNAMON, "mintupdate.desktop")
        self.assertTrue(off.ours and df.switched_off(off))
        df.set_autostart(off, True, self.user, CINNAMON)
        self.assertFalse((self.user / "mintupdate.desktop").exists())
        self.assertTrue(self.item(CINNAMON, "mintupdate.desktop").enabled)

    def test_a_part_switched_off_in_xfces_session_and_startup_turns_back_on_as_xfce_does(self):
        self.load("xfce")
        original = (self.system / "xfsettingsd.desktop").read_text(encoding="utf-8")
        # What Session and Startup writes when its box is unticked.
        (self.user / "xfsettingsd.desktop").write_text(original.rstrip("\n") + "\nHidden=true\n", encoding="utf-8")
        found = df.startup_groups(self.scan(XFCE), self.config, mint=False)
        (settings,) = [i for i in found.system if i.file_name == "xfsettingsd.desktop"]
        self.assertEqual([], [i for i in found.apps if i.file_name == "xfsettingsd.desktop"])
        self.assertFalse(settings.enabled)
        self.assertTrue(df.switched_off(settings))
        df.set_autostart(settings, True, self.user, XFCE)
        text = (self.user / "xfsettingsd.desktop").read_text(encoding="utf-8")
        self.assertIn("Hidden=false", text)   # Session and Startup's box, ticked
        self.assertTrue(self.item(XFCE, "xfsettingsd.desktop").enabled)

    def test_a_part_the_system_itself_keeps_off_is_left_out(self):
        # CaramOS Xfce keeps colour profiles off at login in /etc/xdg/caramos-xfce/autostart (migration
        # 20261119100200): that is the system's choice, not something to turn back on.
        self.load("xfce")
        caramos = self.tmp / "caramos-xfce-autostart"
        caramos.mkdir()
        text = (self.system / "xiccd.desktop").read_text(encoding="utf-8")
        (caramos / "xiccd.desktop").write_text(text.rstrip("\n") + "\nHidden=true\n", encoding="utf-8")
        item = self.item(XFCE, "xiccd.desktop", [caramos, self.system])
        self.assertFalse(item.enabled)
        self.assertFalse(df.switched_off(item))
        self.assertNotIn("xiccd.desktop", sum(self.groups(XFCE, [caramos, self.system]), []))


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

    def view(self, entries=None, on_toast=None):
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
            view = startup.StartupView(home=self.home, settings_of=schemas.get, on_toast=on_toast,
                                       entry_of=lambda name: (entries or {}).get(name),
                                       on_open_entry=lambda entry: self.opened.append(entry.id))
        # The page reads the folders again after a change, still those of this test.
        self.patches = (patch.object(startup, "load_protected", lambda: protected),
                        patch.object(startup, "startup_groups", lambda home, environ=None: real(
                            home, {"XDG_CURRENT_DESKTOP": "X-Cinnamon", "LANGUAGE": "vi"}, self.system)))
        for active in self.patches:
            active.start()
            self.addCleanup(active.stop)
        return view

    def titles(self, view):
        return [row.get_title() for row in self.widgets(view, self.Adw.ActionRow)]

    def test_the_page_shows_everything_that_starts(self):
        view = self.view()
        titles = self.titles(view)
        self.assertEqual(["Flameshot"], titles[:1])
        self.assertEqual(["flameshot.desktop"], list(view.rows))   # the only switches: the apps
        self.assertIn("Sticky Notes", titles)
        self.assertIn("Fcitx 5", titles)
        # Mint's list shows these two with a switch; here they are parts of the system, without one.
        self.assertIn("Đại diện khóa SSH", titles)
        self.assertIn("Trình Quản lý Cập nhật", titles)
        for row in view.system_rows:
            self.assertEqual([], list(self.widgets(row, self.Gtk.Switch)))
        labels = [label.get_label() for label in self.widgets(view, self.Gtk.Label)]
        self.assertIn("Apps that start when you log in", labels)
        self.assertIn("Parts of the system that start at login", labels)
        self.assertIn("Start when their own setting is on", labels)

    def test_a_part_switched_off_says_so_and_turns_back_on(self):
        # Switched off in Linux Mint's Startup Applications (or by an older App Center): the update notices stop.
        (self.config / "autostart" / "mintupdate.desktop").write_text(
            "[Desktop Entry]\nType=Application\nName=Update Manager\nName[vi]=Trình Quản lý Cập nhật\n"
            "Exec=mintupdate-launcher\nX-GNOME-Autostart-enabled=false\n", encoding="utf-8")
        toasts = []
        view = self.view(on_toast=toasts.append)
        row = next(row for row in view.system_rows if row.get_title() == "Trình Quản lý Cập nhật")
        self.assertIs(row, view.system_rows[0])   # what is off comes first
        self.assertIn("Off", self.labels(row))
        self.assertEqual("Needed to tell you about updates, security fixes first.", row.get_subtitle())
        (button,) = [b for b in self.widgets(row, self.Gtk.Button) if b.get_label() == "Turn back on"]
        button.emit("clicked")
        text = (self.config / "autostart" / "mintupdate.desktop").read_text(encoding="utf-8")
        self.assertIn("X-GNOME-Autostart-enabled=true", text)
        row = next(row for row in view.system_rows if row.get_title() == "Trình Quản lý Cập nhật")
        self.assertNotIn("Off", self.labels(row))
        self.assertEqual([], self.buttons(row))
        self.assertEqual(["Trình Quản lý Cập nhật will start again the next time you log in."], toasts)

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
            # The SSH agent is a part of the password store: one row for both, as for Cinnamon's settings service.
            self.assertEqual(1, titles.count("Password store"))
            self.assertNotIn("Đại diện khóa SSH", titles)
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
