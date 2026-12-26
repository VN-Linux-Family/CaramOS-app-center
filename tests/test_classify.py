"""Installed software grouped into entries: tabs, sections, names, explanations, origins and locks (spec 7.4)."""

from __future__ import annotations

import dataclasses
import json
import re
import tempfile
import unittest
from datetime import datetime
from pathlib import Path
from unittest import mock

from caramos_app_center import classify, desktop_files, detect, flatpak_info, pkgdb, protected, units
from caramos_app_center.catalog import load_catalog
from caramos_app_center.classify import Sources, build_entries, is_update_run, load_rules
from caramos_app_center.desktop_files import AutostartItem, Launcher
from caramos_app_center.flatpak_info import FlatpakEvent, FlatpakRef
from caramos_app_center.model import SECTIONS, Entry, Kind, Origin, Tab, UpdateInfo, entry_from_dict, entry_to_dict
from caramos_app_center.pkgdb import AptEvent, Package
from caramos_app_center.protected import LockContext
from caramos_app_center.units import Unit

ROOT = Path(__file__).resolve().parent.parent
DATA = ROOT / "usr/share/caramos-app-center"
FIX = Path(__file__).parent / "data" / "inventory"
CATALOG = load_catalog(DATA / "catalog.json", recipe_dir=None)
KERNEL = "6.14.0-37-generic"
METAS = protected.load_protected(DATA / "protected.json").session_metas(["X-Cinnamon"])
ZALO = "/usr/local/bin/Zalo.AppImage"
DAY = datetime(2026, 12, 5, 15, 0, 31)


def pkg(name: str, source: str = "", version: str = "1.0", kib: int = 100, summary: str = "") -> Package:
    return Package(name, source or name, version, "amd64", kib, False, "optional", "misc", summary)


def launcher(desktop_id: str, *, name: str = "App", comment: str = "", generic: str = "", icon: str = "",
             categories: tuple[str, ...] = (), exec_: str = "", visible: bool = True, flatpak_id: str = "",
             appimage: str = "", path: str = "") -> Launcher:
    return Launcher(desktop_id, path or f"/usr/share/applications/{desktop_id}", name, generic, comment, icon,
                    categories, exec_, visible, flatpak_id, appimage)


def unit(name: str, scope: str = "system") -> Unit:
    return Unit(name, scope, "", "loaded", "active", "running", "enabled", f"/usr/lib/systemd/{scope}/{name}",
                "success", None)


def autostart(file_name: str, *, name: str = "", exec_: str = "", system: bool = True, comment: str = "") -> AutostartItem:
    return AutostartItem(file_name, name or file_name, comment, "", exec_, True,
                         f"/etc/xdg/autostart/{file_name}" if system else "",
                         "" if system else f"/home/user/.config/autostart/{file_name}", False)


def event(*installed: str, requested_by: str = "user (1000)", commandline: str = "apt-get install -y x",
          start: datetime = DAY, automatic: tuple[str, ...] = (), removed: tuple[str, ...] = ()) -> AptEvent:
    items = tuple((name, "1.0", name in automatic) for name in installed)
    return AptEvent(start, commandline, requested_by, items, (), removed)


def sources(**overrides) -> Sources:
    fields: dict = dict(packages={}, automatic=set(), baseline=set(), apt_events=[], owners={}, program_files={},
                        apt_origins={}, apt_summaries={}, launchers=[], autostart=[], units=[], flatpaks=[],
                        flatpak_events=[], catalog_installed=set(), zalo_state=None, zalo_state_mtime=None,
                        web_launchers={}, app_center_records=[], file_sizes={})
    fields.update(overrides)
    return Sources(**fields)


def rules(lang: str = "vi", running: str = KERNEL, newest: str = KERNEL, metas: tuple[str, ...] = METAS):
    return load_rules(DATA, LockContext(running, newest, metas), lang)


def entries(srcs: Sources, lang: str = "vi", **rule_args) -> dict[str, Entry]:
    found = build_entries(srcs, CATALOG, rules(lang, **rule_args))
    ids = [e.id for e in found]
    assert len(ids) == len(set(ids)), ids
    return {e.id: e for e in found}


def explained(key: str, lang: str = "vi") -> str:
    return rules().explain["entries"][key][lang]


class GroupingTests(unittest.TestCase):
    def test_nginx_groups_by_source_and_is_your_service(self) -> None:
        srcs = sources(
            packages={"nginx": pkg("nginx", "nginx", "1.24.0-2ubuntu7.21", 1324),
                      "nginx-common": pkg("nginx-common", "nginx", "1.24.0-2ubuntu7.21", 242), "libc6": pkg("libc6")},
            automatic={"nginx-common"}, baseline={"libc6"},
            owners={"/usr/lib/systemd/system/nginx.service": "nginx-common"}, units=[unit("nginx.service")],
            apt_events=[event("nginx", "nginx-common", "git", automatic=("nginx-common",))],
            apt_origins={"nginx": "distro", "nginx-common": "distro"})
        e = entries(srcs)["deb:nginx"]
        self.assertEqual((Kind.SERVICE, Tab.YOURS, "background"), (e.kind, e.tab, e.section))
        self.assertEqual(("nginx", "nginx-common"), e.packages)
        self.assertEqual(("nginx.service",), e.units)
        self.assertIs(True, e.user_installed)
        self.assertEqual(Origin.DISTRO, e.origin)
        self.assertEqual("2026-12-05", e.installed_on)
        self.assertEqual((1324 + 242) * 1024, e.disk_bytes)
        self.assertEqual("1.24.0-2ubuntu7.21", e.version)
        self.assertEqual("Máy chủ web nginx", e.name)   # classify.json names the source
        self.assertEqual(explained("nginx"), e.explanation)
        self.assertTrue(e.usage)
        self.assertEqual("", e.lock)

    def test_git_is_a_command(self) -> None:
        srcs = sources(packages={"git": pkg("git"), "git-man": pkg("git-man", "git")}, automatic={"git-man"},
                       program_files={"git": ["/usr/bin/git", "/usr/bin/git-shell"]}, apt_events=[event("git")])
        e = entries(srcs)["deb:git"]
        self.assertEqual((Kind.COMMAND, Tab.YOURS, "commands"), (e.kind, e.tab, e.section))
        self.assertIs(True, e.user_installed)

    def test_command_installed_with_the_system_is_a_library(self) -> None:
        srcs = sources(packages={"rsync": pkg("rsync")}, baseline={"rsync"}, program_files={"rsync": ["/usr/bin/rsync"]})
        e = entries(srcs)["deb:rsync"]
        self.assertEqual((Kind.LIBRARY, Tab.SYSTEM, "libraries"), (e.kind, e.tab, e.section))
        self.assertIs(False, e.user_installed)

    def test_firefox_is_preinstalled_window_app(self) -> None:
        packages = {"firefox": pkg("firefox", version="146.0.1+linuxmint1+zena"),
                    "firefox-locale-vi": pkg("firefox-locale-vi", "firefox")}
        fox = launcher("firefox.desktop", name="Trình duyệt web Firefox", categories=("Network", "WebBrowser"),
                       exec_="firefox %u", icon="firefox")
        base = dict(packages=packages, baseline=set(packages), launchers=[fox],
                    owners={"/usr/share/applications/firefox.desktop": "firefox"})
        # The catalog lists Firefox as an app CaramOS comes with, so the scan finds it among the catalog's apps.
        for installed, entry_id in (({"firefox"}, "catalog:firefox"), (set(), "deb:firefox")):
            with self.subTest(catalog=bool(installed)):
                e = entries(sources(catalog_installed=installed, **base))[entry_id]
                self.assertEqual((Kind.APP, Tab.YOURS, "windows"), (e.kind, e.tab, e.section))
                self.assertEqual(Origin.PREINSTALLED, e.origin)
                self.assertIs(False, e.user_installed)
                self.assertEqual(("firefox", "firefox-locale-vi"), e.packages)
                self.assertEqual(("firefox.desktop",), e.launchers)
                self.assertIn("WebBrowser", e.categories)
        self.assertEqual("Firefox", entries(sources(catalog_installed={"firefox"}, **base))["catalog:firefox"].name)

    def test_nemo_is_everyday_app_but_locked(self) -> None:
        srcs = sources(packages={"nemo": pkg("nemo"), "nemo-data": pkg("nemo-data", "nemo")}, baseline={"nemo", "nemo-data"},
                       automatic={"nemo-data"},
                       launchers=[launcher("nemo.desktop", name="Tệp tin", categories=("GNOME", "GTK", "Utility", "Core")),
                                  launcher("nemo-autostart.desktop", name="Nemo", visible=False)],
                       owners={"/usr/share/applications/nemo.desktop": "nemo",
                               "/usr/share/applications/nemo-autostart.desktop": "nemo"})
        e = entries(srcs)["deb:nemo"]
        self.assertEqual((Kind.APP, Tab.YOURS, "windows"), (e.kind, e.tab, e.section))
        self.assertEqual("session", e.lock)
        self.assertEqual(("nemo.desktop", "nemo-autostart.desktop"), e.launchers)  # the one in the menu first

    def test_settings_launcher_goes_to_system(self) -> None:
        srcs = sources(
            packages={"gnome-disk-utility": pkg("gnome-disk-utility"), "mintdrivers": pkg("mintdrivers")},
            baseline={"gnome-disk-utility", "mintdrivers"},
            launchers=[launcher("org.gnome.DiskUtility.desktop", name="Ổ đĩa",
                                categories=("GNOME", "GTK", "Utility", "Settings", "HardwareSettings")),
                       launcher("mintdrivers.desktop", name="Trình quản lý driver", categories=("GNOME", "GTK", "System"))],
            owners={"/usr/share/applications/org.gnome.DiskUtility.desktop": "gnome-disk-utility",
                    "/usr/share/applications/mintdrivers.desktop": "mintdrivers"})
        found = entries(srcs)
        for entry_id in ("deb:gnome-disk-utility", "deb:mintdrivers"):  # a Settings launcher; a Mint tool
            with self.subTest(entry_id):
                e = found[entry_id]
                self.assertEqual((Kind.SETTINGS, Tab.SYSTEM, "settings"), (e.kind, e.tab, e.section))
        self.assertEqual("Ổ đĩa", found["deb:gnome-disk-utility"].name)

    def test_caramos_ota_component_with_tool(self) -> None:
        srcs = sources(
            packages={"caramos-ota": pkg("caramos-ota", version="1.5.4-0caramos1", summary="CaramOS over-the-air update")},
            baseline={"caramos-ota"},
            launchers=[launcher("caramos-update-center.desktop", name="Trung tâm cập nhật"),
                       launcher("caramos-driver-check.desktop", name="Kiểm tra driver")],
            units=[unit("caramos-ota.service"), unit("caramos-ota.timer")],
            autostart=[autostart("caramos-ota-notifier.desktop")],
            owners={"/usr/share/applications/caramos-update-center.desktop": "caramos-ota",
                    "/usr/share/applications/caramos-driver-check.desktop": "caramos-ota",
                    "/lib/systemd/system/caramos-ota.service": "caramos-ota",  # dpkg spells it /lib, systemd /usr/lib
                    "/usr/lib/systemd/system/caramos-ota.timer": "caramos-ota",
                    "/etc/xdg/autostart/caramos-ota-notifier.desktop": "caramos-ota"})
        e = entries(srcs)["deb:caramos-ota"]
        self.assertEqual((Kind.COMPONENT, Tab.SYSTEM, "caramos"), (e.kind, e.tab, e.section))
        self.assertEqual("update-center", e.tool)
        self.assertEqual("caramos", e.lock)
        self.assertEqual("Cập nhật CaramOS", e.name)
        self.assertEqual(("caramos-ota.service", "caramos-ota.timer"), e.units)
        self.assertEqual(("caramos-ota-notifier.desktop",), e.autostart)
        self.assertEqual("CaramOS updates", entries(srcs, lang="en")["deb:caramos-ota"].name)

    def test_fcitx5_named_input_in_caramos_section(self) -> None:
        names = ("fcitx5", "fcitx5-data", "fcitx5-modules", "libfcitx5core7")
        srcs = sources(packages={n: pkg(n, "fcitx5") for n in names}, baseline=set(names),
                       automatic={"fcitx5-data", "libfcitx5core7"})
        e = entries(srcs)["deb:fcitx5"]
        self.assertEqual((Kind.COMPONENT, Tab.SYSTEM, "caramos"), (e.kind, e.tab, e.section))
        self.assertEqual("Bộ gõ tiếng Việt", e.name)
        self.assertEqual("caramos", e.lock)
        self.assertEqual("Vietnamese input", entries(srcs, lang="en")["deb:fcitx5"].name)

    def test_cups_is_system_service(self) -> None:
        names = ("cups", "cups-client", "cups-daemon")
        srcs = sources(packages={n: pkg(n, "cups") for n in names}, baseline=set(names),
                       automatic={"cups-client", "cups-daemon"}, units=[unit("cups.service")],
                       owners={"/usr/lib/systemd/system/cups.service": "cups-daemon"})
        e = entries(srcs)["deb:cups"]
        self.assertEqual((Kind.SERVICE, Tab.SYSTEM, "services"), (e.kind, e.tab, e.section))
        self.assertEqual(Origin.PREINSTALLED, e.origin)
        self.assertEqual("In ấn", e.name)
        self.assertEqual(explained("cups"), e.explanation)

    def test_automatic_service_nobody_asked_for_is_system(self) -> None:
        # A service that came along with no install a person asked for stays with the system, and so does one the
        # system came with, even after a person's install put it back.
        base = dict(packages={"avahi-daemon": pkg("avahi-daemon", "avahi")}, automatic={"avahi-daemon"},
                    units=[unit("avahi-daemon.service")],
                    owners={"/usr/lib/systemd/system/avahi-daemon.service": "avahi-daemon"})
        put_back = event("avahi-daemon", automatic=("avahi-daemon",))
        for case, extra in (("no install on record", {}),
                            ("came with the system", dict(baseline={"avahi-daemon"}, apt_events=[put_back]))):
            with self.subTest(case):
                e = entries(sources(**base, **extra))["deb:avahi"]
                self.assertEqual((Kind.SERVICE, Tab.SYSTEM, "services", False),
                                 (e.kind, e.tab, e.section, e.user_installed))

    def test_service_a_person_pulled_in_is_yours(self) -> None:
        # apt install php-fpm: the metapackage comes from php-defaults and brings php8.3-fpm, which runs the service,
        # as automatic. Libraries and commands brought in the same way keep the old rule.
        names = {"php-fpm": "php-defaults", "php8.3-fpm": "php8.3", "libsodium23": "libsodium", "ucf": "ucf"}
        pulled = ("php8.3-fpm", "libsodium23", "ucf")
        base = dict(packages={n: pkg(n, s) for n, s in names.items()}, automatic=set(pulled), baseline={"libc6"},
                    units=[unit("php8.3-fpm.service")], owners={"/usr/lib/systemd/system/php8.3-fpm.service": "php8.3-fpm"},
                    program_files={"ucf": ["/usr/bin/ucf"]}, apt_origins={n: "distro" for n in names})
        by_hand = event(*names, automatic=pulled, start=datetime(2026, 12, 4, 9, 30))
        found = entries(sources(apt_events=[by_hand], **base))
        php = found["deb:php8.3"]
        self.assertEqual((Kind.SERVICE, Tab.YOURS, "background"), (php.kind, php.tab, php.section))
        self.assertEqual((True, Origin.DISTRO, "2026-12-04"), (php.user_installed, php.origin, php.installed_on))
        self.assertEqual(explained("php8.3-fpm.service"), php.explanation)
        self.assertEqual("PHP 8.3", php.name)   # classify.json names the source, not its php8.3-fpm
        for entry_id in ("deb:libsodium", "deb:ucf"):
            with self.subTest(entry_id):
                e = found[entry_id]
                self.assertEqual((Tab.SYSTEM, "libraries", False), (e.tab, e.section, e.user_installed))

        update = event(*names, requested_by="", commandline="apt-get install --yes -- php-fpm", automatic=pulled)
        php = entries(sources(apt_events=[update], **base))["deb:php8.3"]
        self.assertEqual((Tab.SYSTEM, "services", False), (php.tab, php.section, php.user_installed))

    def test_i386_copies_wine32_pulled_in_leave_system_entries_alone(self) -> None:
        # dpkg --add-architecture i386, then apt install wine32: wine32:i386 chosen by hand brings i386 copies of
        # system libraries as automatic. Read through the real parsers, which key another architecture's copy name:arch.
        rows = [("cups", "cups", "amd64", "optional"), ("cups-daemon", "cups", "amd64", "optional"),
                ("libcups2t64", "cups", "amd64", "optional"), ("libcups2t64", "cups", "i386", "optional"),
                ("systemd", "systemd", "amd64", "important"), ("libsystemd0", "systemd", "amd64", "required"),
                ("libsystemd0", "systemd", "i386", "required"), ("wine32", "wine", "i386", "optional")]
        dpkg = "".join(f"{n}\t{s}\t1.0\t{a}\t100\tno\t{p}\tmisc\tinstalled\t{n}\n" for n, s, a, p in rows)
        status = "".join(f"Package: {n}\nStatus: install ok installed\nArchitecture: {a}\n\n"
                         for n, _, a, _ in rows if a == "amd64")
        states = "".join(f"Package: {n}\nArchitecture: {a}\nAuto-Installed: 1\n\n"
                         for n, a in (("cups-daemon", "amd64"), ("libcups2t64", "amd64"), ("libcups2t64", "i386"),
                                      ("libsystemd0", "amd64"), ("libsystemd0", "i386")))
        history = ("Start-Date: 2026-12-05  09:00:00\nCommandline: apt install wine32\nRequested-By: user (1000)\n"
                   "Install: wine32:i386 (9.0), libcups2t64:i386 (1.0, automatic), libsystemd0:i386 (1.0, automatic)\n"
                   "End-Date: 2026-12-05  09:01:00\n")
        owners = ("cups-daemon: /usr/lib/systemd/system/cups.service\n"
                  "systemd: /usr/lib/systemd/system/systemd-logind.service\n")
        with tempfile.TemporaryDirectory() as tmp:
            Path(tmp, "initial-status").write_text(status, encoding="utf-8")
            baseline = pkgdb.read_baseline(Path(tmp, "initial-status"))
        srcs = sources(packages=pkgdb.parse_packages(dpkg), automatic=pkgdb.parse_extended_states(states),
                       baseline=baseline, apt_events=pkgdb.parse_apt_history(history),
                       owners=pkgdb.parse_owners(owners), units=[unit("cups.service"), unit("systemd-logind.service")],
                       apt_origins={n: "distro" for n, _, _, _ in rows})  # one per name, as apt's cache gives them
        found = entries(srcs)
        cups, systemd, wine = found["deb:cups"], found["deb:systemd"], found["deb:wine"]
        self.assertIn("libcups2t64:i386", cups.packages)
        self.assertEqual((Tab.SYSTEM, "services", False, "", "In ấn"),
                         (cups.tab, cups.section, cups.user_installed, cups.lock, cups.name))
        self.assertEqual((Tab.SYSTEM, "services", False, "essential"),
                         (systemd.tab, systemd.section, systemd.user_installed, systemd.lock))
        self.assertEqual((True, Origin.DISTRO, "2026-12-05"), (wine.user_installed, wine.origin, wine.installed_on))

    def test_an_entry_with_a_unit_of_the_lock_list_is_locked(self) -> None:
        # Ruling R64: an entry with a unit that protected.json locks, by the unit's own name as the scan lists it, is
        # locked too, so neither its row nor its page offers Remove (spec 7.4, 7.7). Its packages' lock comes first.
        # bluetooth.service is also dbus-org.bluez.service, a D-Bus alias the scan does not list: no lock.
        units = {"accountsservice": ("accounts-daemon.service", "system"),
                 "rust-zram-generator": ("systemd-zram-setup@zram0.service", "system"),
                 "dconf-service": ("dconf.service", "user"), "bluez": ("bluetooth.service", "system"),
                 "network-manager": ("NetworkManager.service", "system")}
        srcs = sources(packages={name: pkg(name) for name in units}, baseline=set(units),
                       units=[unit(name, scope) for name, scope in units.values()],
                       owners={f"/usr/lib/systemd/{scope}/{name}": package for package, (name, scope) in units.items()})
        found = entries(srcs)
        self.assertEqual({"deb:accountsservice": "core", "deb:rust-zram-generator": "core",
                          "deb:dconf-service": "session", "deb:bluez": "", "deb:network-manager": "core"},
                         {f"deb:{package}": found[f"deb:{package}"].lock for package in units})

    def test_ssh_is_named_with_or_without_the_server(self) -> None:
        # Most machines only have the client, whose ssh-agent runs for each user; openssh-server joins the same entry.
        srcs = sources(packages={"openssh-client": pkg("openssh-client", "openssh")}, baseline={"openssh-client"},
                       units=[unit("ssh-agent.service", "user")],
                       owners={"/usr/lib/systemd/user/ssh-agent.service": "openssh-client"})
        e = entries(srcs)["deb:openssh"]
        self.assertEqual((Tab.SYSTEM, "services", "Kết nối SSH"), (e.tab, e.section, e.name))
        self.assertEqual(explained("openssh-client"), e.explanation)
        self.assertEqual("SSH connections", entries(srcs, lang="en")["deb:openssh"].name)

    def test_autostart_only_group_runs_with_the_session(self) -> None:
        srcs = sources(packages={"policykit-1-gnome": pkg("policykit-1-gnome")}, baseline={"policykit-1-gnome"},
                       autostart=[autostart("polkit-gnome-authentication-agent-1.desktop", name="PolicyKit Agent")],
                       owners={"/etc/xdg/autostart/polkit-gnome-authentication-agent-1.desktop": "policykit-1-gnome"})
        e = entries(srcs)["deb:policykit-1-gnome"]
        self.assertEqual((Kind.SESSION, Tab.SYSTEM, "session"), (e.kind, e.tab, e.section))
        self.assertEqual("autostart", e.lock)  # the package has no lock, its autostart item has

    def test_cinnamon_settings_service_has_the_settings_icon_not_its_helpers_folder(self) -> None:
        # Its only launcher with an icon is the hidden automount helper (Icon=folder): classify.json "icons" wins.
        auto = "/etc/xdg/autostart/cinnamon-settings-daemon-power.desktop"
        srcs = sources(packages={"cinnamon-settings-daemon": pkg("cinnamon-settings-daemon")},
                       baseline={"cinnamon-settings-daemon"},
                       launchers=[launcher("csd-automount.desktop", icon="folder", visible=False)],
                       autostart=[autostart("cinnamon-settings-daemon-power.desktop")],
                       owners={"/usr/share/applications/csd-automount.desktop": "cinnamon-settings-daemon",
                               auto: "cinnamon-settings-daemon"})
        e = entries(srcs)["deb:cinnamon-settings-daemon"]
        self.assertEqual("preferences-desktop", e.icon)
        self.assertEqual(explained("cinnamon-settings-daemon"), e.explanation)

    def test_caramos_updates_has_the_caramos_logo_not_a_terminal(self) -> None:
        # caramos-ota's first launcher by name is caramos-audit (Icon=utilities-terminal): Startup apps showed
        # "CaramOS updates" with a terminal (VM check 13/12). classify.json "icons" gives it the logo of the Update Center.
        srcs = sources(packages={"caramos-ota": pkg("caramos-ota")}, baseline={"caramos-ota"},
                       launchers=[launcher("caramos-audit.desktop", icon="utilities-terminal"),
                                  launcher("caramos-update-center.desktop", icon="caramos-logo")],
                       owners={"/usr/share/applications/caramos-audit.desktop": "caramos-ota",
                               "/usr/share/applications/caramos-update-center.desktop": "caramos-ota"})
        self.assertEqual("caramos-logo", entries(srcs)["deb:caramos-ota"].icon)

    def test_the_welcome_screen_says_caramos_not_linux_mint(self) -> None:
        # Mint's launcher comment is "Introduction to Linux Mint"; CaramOS rebrands the screen itself.
        srcs = sources(packages={"mintwelcome": pkg("mintwelcome")}, baseline={"mintwelcome"},
                       launchers=[launcher("mintwelcome.desktop", name="Màn hình Chào mừng", icon="mintwelcome",
                                           comment="Giới thiệu Linux Mint")],
                       autostart=[autostart("mintwelcome.desktop", name="mintwelcome")],
                       owners={"/usr/share/applications/mintwelcome.desktop": "mintwelcome",
                               "/etc/xdg/autostart/mintwelcome.desktop": "mintwelcome"})
        for lang in ("vi", "en"):
            e = entries(srcs, lang=lang)["deb:mintwelcome"]
            self.assertEqual(explained("mintwelcome", lang), e.explanation)
            self.assertIn("CaramOS", e.explanation)
            self.assertNotIn("Mint", e.explanation)

    def test_an_autostart_file_cinnamon_reads_from_caramos_copy_stays_with_its_package(self) -> None:
        # CaramOS's copy in /etc/xdg/xdg-cinnamon/autostart (a migration's file, no package) hides the package's
        # file: the entry still belongs to the package, with its name, and does not become a lone English row.
        copy = dataclasses.replace(autostart("org.gnome.Evolution-alarm-notify.desktop",
                                             name="Events and Tasks Reminders", exec_="/usr/bin/caramos-alarm"),
                                   system_path="/etc/xdg/xdg-cinnamon/autostart/org.gnome.Evolution-alarm-notify.desktop",
                                   hidden_system_paths=("/etc/xdg/autostart/org.gnome.Evolution-alarm-notify.desktop",))
        srcs = sources(packages={"evolution-data-server": pkg("evolution-data-server")},
                       baseline={"evolution-data-server"}, autostart=[copy],
                       owners={"/etc/xdg/autostart/org.gnome.Evolution-alarm-notify.desktop": "evolution-data-server"})
        found = entries(srcs)
        self.assertEqual(("org.gnome.Evolution-alarm-notify.desktop",), found["deb:evolution-data-server"].autostart)
        self.assertNotIn("Events and Tasks Reminders", [e.name for e in found.values()])

    def test_classify_icons_must_be_theme_icon_names(self) -> None:
        from caramos_app_center.classify import RulesError, _check_classify
        data = json.loads((DATA / "classify.json").read_text(encoding="utf-8"))
        for bad in ("/usr/share/icons/x.png", "Folder Icon", ""):
            data["icons"] = {"cinnamon-settings-daemon": bad}
            with self.assertRaises(RulesError, msg=bad):
                _check_classify(data)

    def test_drivers_firmware_and_nvidia(self) -> None:
        srcs = sources(
            packages={"linux-firmware": pkg("linux-firmware"),
                      "nvidia-driver-580": pkg("nvidia-driver-580", "nvidia-graphics-drivers-580"),
                      "libnvidia-gl-580": pkg("libnvidia-gl-580", "nvidia-graphics-drivers-580")},
            baseline={"linux-firmware"}, automatic={"libnvidia-gl-580"})
        found = entries(srcs)
        firmware, nvidia = found["deb:linux-firmware"], found["deb:nvidia-graphics-drivers-580"]
        for e in (firmware, nvidia):
            self.assertEqual((Kind.DRIVER, Tab.SYSTEM, "drivers"), (e.kind, e.tab, e.section))
        self.assertEqual("driver-check", nvidia.tool)
        self.assertEqual("driver", nvidia.lock)
        self.assertEqual("Driver NVIDIA 580", nvidia.name)
        self.assertEqual("", firmware.tool)

    def test_kernel_entries_per_version(self) -> None:
        names = ("linux-image-6.14.0-37-generic", "linux-modules-6.14.0-37-generic",
                 "linux-modules-extra-6.14.0-37-generic", "linux-headers-6.14.0-37-generic",
                 "linux-hwe-6.14-headers-6.14.0-37", "linux-image-6.8.0-90-generic", "linux-modules-6.8.0-90-generic",
                 "linux-headers-6.8.0-90-generic", "linux-headers-6.8.0-90", "linux-generic-hwe-24.04")
        packages = {n: pkg(n, "linux", "6.x", 1000) for n in names}
        found = entries(sources(packages=packages, baseline=set(names)))
        kernels = {i: e for i, e in found.items() if e.kind == Kind.KERNEL}
        self.assertEqual({"kernel:6.14.0-37-generic", "kernel:6.8.0-90-generic"}, set(kernels))
        running, old = kernels["kernel:6.14.0-37-generic"], kernels["kernel:6.8.0-90-generic"]
        for e in (running, old):
            self.assertEqual((Tab.SYSTEM, "drivers"), (e.tab, e.section))
        self.assertEqual("kernel", running.lock)
        self.assertEqual("", old.lock)
        self.assertEqual(("Nhân Linux 6.14", "Máy đang dùng bản này."), (running.name, running.explanation))
        self.assertEqual(("Nhân Linux 6.8", "Bản cũ, máy không dùng."), (old.name, old.explanation))
        self.assertEqual(("linux-headers-6.8.0-90", "linux-headers-6.8.0-90-generic", "linux-image-6.8.0-90-generic",
                          "linux-modules-6.8.0-90-generic"), old.packages)  # headers without a flavour join it
        self.assertEqual(5 * 1000 * 1024, running.disk_bytes)
        self.assertNotIn("linux-generic-hwe-24.04", running.packages + old.packages)
        english = entries(sources(packages=packages, baseline=set(names)), lang="en")
        self.assertEqual(("Linux kernel 6.8", "An older version this computer does not use."),
                         (english["kernel:6.8.0-90-generic"].name, english["kernel:6.8.0-90-generic"].explanation))

    def test_kernels_sharing_two_numbers_show_the_full_version(self) -> None:
        names = ("linux-image-6.14.0-36-generic", "linux-image-6.14.0-37-generic")
        found = entries(sources(packages={n: pkg(n, "linux-signed-hwe-6.14") for n in names}, baseline=set(names)),
                        running="6.14.0-36-generic", newest="6.14.0-37-generic")
        self.assertEqual("Nhân Linux 6.14.0-36", found["kernel:6.14.0-36-generic"].name)
        self.assertEqual("Nhân Linux 6.14.0-37", found["kernel:6.14.0-37-generic"].name)
        # Installed after the last restart: the computer starts it next time, it is not an old one.
        self.assertEqual("Bản mới, máy sẽ dùng sau khi khởi động lại.", found["kernel:6.14.0-37-generic"].explanation)
        self.assertEqual("kernel", found["kernel:6.14.0-37-generic"].lock)

    def test_libraries_collapsed(self) -> None:
        names = ("libgtk-3-0t64", "libgtk-3-common", "libgtk-3-bin")
        srcs = sources(packages={n: pkg(n, "gtk+3.0", summary="GTK graphical user interface library") for n in names},
                       baseline=set(names), automatic=set(names))
        found = entries(srcs)
        self.assertEqual(["deb:gtk+3.0"], list(found))
        e = found["deb:gtk+3.0"]
        self.assertEqual((Kind.LIBRARY, Tab.SYSTEM, "libraries"), (e.kind, e.tab, e.section))
        self.assertEqual(Origin.PREINSTALLED, e.origin)

    def test_catalog_appimage_entry_has_the_file_and_its_size(self) -> None:
        path = "/opt/chitup-office/CHITUP-Office.AppImage"
        chitup = launcher("chitup-office.desktop", name="CHITUP Office", exec_=f"{path} %F", appimage=path,
                          icon="/usr/share/caramos-app-center/icons/chitup-office.svg", categories=("Office",))
        found = entries(sources(catalog_installed={"chitup-office"}, launchers=[chitup],
                                file_sizes={path: 190_000_000}))
        self.assertEqual(["catalog:chitup-office"], list(found))  # the AppImage is not listed a second time
        e = found["catalog:chitup-office"]
        self.assertEqual((Kind.APP, Tab.YOURS, Origin.CATALOG), (e.kind, e.tab, e.origin))
        self.assertEqual((path, "chitup-office", 190_000_000), (e.appimage, e.catalog_id, e.disk_bytes))
        self.assertEqual(("chitup-office.desktop",), e.launchers)

    def test_another_catalog_appimage_never_takes_zalos_version_or_date(self) -> None:
        path = "/opt/chitup-office/CHITUP-Office.AppImage"
        chitup = launcher("chitup-office.desktop", name="CHITUP Office", exec_=f"{path} %F", appimage=path,
                          icon="/usr/share/caramos-app-center/icons/chitup-office.svg", categories=("Office",))
        zalo = launcher("zalo.desktop", name="Zalo", exec_=ZALO, appimage=ZALO, categories=("Network", "Chat"))
        common = dict(catalog_installed={"chitup-office", "zalo-full"}, launchers=[chitup, zalo],
                      file_sizes={path: 190_000_000, ZALO: 262_144_000},
                      zalo_state={"tag": "v26.10.11", "flavour": "full"},
                      zalo_state_mtime=datetime(2026, 12, 5, 15, 2).timestamp())
        # No App Center record and no file time: no date, and never Zalo's.
        found = entries(sources(**common))
        chitup = found["catalog:chitup-office"]
        self.assertEqual(("", ""), (chitup.version, chitup.installed_on))
        self.assertEqual(("26.10.11", "2026-12-05"),
                         (found["catalog:zalo-full"].version, found["catalog:zalo-full"].installed_on))
        # The AppImage's own time when the App Center has no record of the install.
        found = entries(sources(**common, file_mtimes={path: datetime(2026, 12, 3, 9, 30).timestamp(),
                                                       ZALO: datetime(2026, 12, 1, 8, 0).timestamp()}))
        self.assertEqual(("", "2026-12-03"),
                         (found["catalog:chitup-office"].version, found["catalog:chitup-office"].installed_on))
        self.assertEqual("2026-12-05", found["catalog:zalo-full"].installed_on)   # Zalo keeps its state's time
        # The App Center's record comes first.
        records = [{"time": "2026-12-02T09:00:00+07:00", "action": "install", "items": ["chitup-office"], "ok": True}]
        found = entries(sources(**common, file_mtimes={path: datetime(2026, 12, 3, 9, 30).timestamp()},
                                app_center_records=records))
        self.assertEqual("2026-12-02", found["catalog:chitup-office"].installed_on)

    def test_catalog_zalo_entry_from_state(self) -> None:
        state = {"repository": "VN-Linux-Family/zalo-for-linux", "tag": "v26.10.11", "asset": "Zalo.AppImage",
                 "sha256": "0" * 64, "flavour": "full"}
        zalo = launcher("zalo.desktop", name="Zalo", exec_=ZALO, appimage=ZALO,
                        icon="/usr/share/caramos-app-center/icons/zalo.svg", categories=("Network", "Chat"))
        srcs = sources(catalog_installed={"zalo-full"}, zalo_state=state,
                       zalo_state_mtime=datetime(2026, 12, 5, 15, 2).timestamp(), launchers=[zalo],
                       file_sizes={ZALO: 262_144_000})
        found = entries(srcs)
        self.assertEqual(["catalog:zalo-full"], list(found))  # the AppImage is not listed a second time
        e = found["catalog:zalo-full"]
        self.assertEqual("26.10.11", e.version)
        self.assertEqual((Kind.APP, Tab.YOURS, "windows", Origin.CATALOG), (e.kind, e.tab, e.section, e.origin))
        self.assertEqual(("Zalo", ZALO, "zalo-full"), (e.name, e.appimage, e.catalog_id))
        self.assertEqual(("zalo.desktop",), e.launchers)
        self.assertEqual(262_144_000, e.disk_bytes)
        self.assertEqual("2026-12-05", e.installed_on)
        self.assertIs(True, e.user_installed)
        self.assertEqual(CATALOG.apps["zalo-full"].summary["vi"], e.explanation)

    def test_catalog_install_date_from_app_center_records(self) -> None:
        records = [{"time": "2026-12-01T09:00:00+07:00", "action": "install", "items": ["zalo-full"], "ok": False},
                   {"time": "2026-12-02T09:00:00+07:00", "action": "install", "items": ["zalo-full"], "ok": True}]
        srcs = sources(catalog_installed={"zalo-full"}, zalo_state={"tag": "v26.10.11", "flavour": "full"},
                       zalo_state_mtime=datetime(2026, 12, 5, 15, 2).timestamp(), app_center_records=records)
        self.assertEqual("2026-12-02", entries(srcs)["catalog:zalo-full"].installed_on)

    def test_catalog_app_claims_its_packages_and_stays_removable(self) -> None:
        srcs = sources(packages={"caramos-business": pkg("caramos-business", version="0.4.1-0caramos1", kib=900)},
                       catalog_installed={"caramos-business"}, apt_events=[event("caramos-business", requested_by="")],
                       launchers=[launcher("caramos-business.desktop", name="CaramOS Doanh nghiệp")],
                       owners={"/usr/share/applications/caramos-business.desktop": "caramos-business"})
        found = entries(srcs)
        self.assertNotIn("deb:caramos-business", found)
        e = found["catalog:caramos-business"]
        self.assertEqual((Kind.APP, Tab.YOURS, "windows", Origin.CATALOG), (e.kind, e.tab, e.section, e.origin))
        self.assertEqual(("caramos-business",), e.packages)
        self.assertEqual("", e.lock)
        self.assertEqual("0.4.1-0caramos1", e.version)
        self.assertEqual(900 * 1024, e.disk_bytes)
        self.assertEqual("2026-12-05", e.installed_on)

    def test_catalog_website_entry(self) -> None:
        path = "/usr/share/applications/caramos-web-minimouse.desktop"
        srcs = sources(catalog_installed={"minimouse"}, web_launchers={"minimouse": path},
                       launchers=[launcher("caramos-web-minimouse.desktop", name="MiniMouse", path=path)])
        e = entries(srcs)["web:minimouse"]
        self.assertEqual((Kind.WEB, Tab.YOURS, "web", Origin.CATALOG), (e.kind, e.tab, e.section, e.origin))
        self.assertEqual(("caramos-web-minimouse.desktop",), e.launchers)

    def test_flatpak_catalog_and_plain_and_runtime(self) -> None:
        refs = [FlatpakRef("org.onlyoffice.desktopeditors", "ONLYOFFICE Desktop Editors", "10.0.0", "stable", "system",
                           "flathub", 1_100_000_000, "app"),
                FlatpakRef("org.kde.krita", "Krita", "5.2.9", "stable", "user", "flathub", 400_000_000, "app"),
                FlatpakRef("org.example.Nightly", "Nightly", "1", "master", "user", "example-nightly", 5_000_000, "app"),
                FlatpakRef("org.freedesktop.Platform", "Freedesktop Platform", "25.08.20", "25.08", "system", "flathub",
                           670_900_000, "runtime")]
        exported = [launcher("org.onlyoffice.desktopeditors.desktop", name="ONLYOFFICE",
                             flatpak_id="org.onlyoffice.desktopeditors", categories=("Office", "WordProcessor"),
                             path="/var/lib/flatpak/exports/share/applications/org.onlyoffice.desktopeditors.desktop"),
                    launcher("org.kde.krita.desktop", name="Krita", icon="org.kde.krita", flatpak_id="org.kde.krita",
                             comment="Vẽ tranh kỹ thuật số",
                             path="/home/user/.local/share/flatpak/exports/share/applications/org.kde.krita.desktop")]
        history = [FlatpakEvent(datetime(2026, 12, 1, 9, 0), "deploy install", "org.kde.krita", "stable", "user"),
                   FlatpakEvent(datetime(2026, 12, 2, 9, 0), "uninstall", "org.kde.krita", "stable", "user"),
                   FlatpakEvent(datetime(2026, 12, 4, 9, 0), "pull", "org.kde.krita", "stable", "user"),
                   FlatpakEvent(datetime(2026, 12, 4, 9, 1), "deploy install", "org.kde.krita", "stable", "user"),
                   FlatpakEvent(datetime(2026, 12, 5, 15, 1), "deploy install", "org.onlyoffice.desktopeditors",
                                "stable", "system")]
        found = entries(sources(flatpaks=refs, flatpak_events=history, launchers=exported,
                                catalog_installed={"onlyoffice"}))
        office = found["catalog:onlyoffice"]
        self.assertEqual((Kind.APP, Tab.YOURS, "windows", Origin.CATALOG),
                         (office.kind, office.tab, office.section, office.origin))
        self.assertEqual(("org.onlyoffice.desktopeditors", "system"), (office.flatpak_id, office.flatpak_installation))
        self.assertEqual((1_100_000_000, "10.0.0", "2026-12-05"), (office.disk_bytes, office.version, office.installed_on))
        self.assertEqual(("org.onlyoffice.desktopeditors.desktop",), office.launchers)
        self.assertNotIn("flatpak:org.onlyoffice.desktopeditors", found)

        krita = found["flatpak:org.kde.krita"]
        self.assertEqual((Kind.APP, Tab.YOURS, "windows", Origin.FLATHUB), (krita.kind, krita.tab, krita.section, krita.origin))
        self.assertEqual(("Krita", "org.kde.krita", "Vẽ tranh kỹ thuật số"), (krita.name, krita.icon, krita.explanation))
        self.assertEqual((400_000_000, "user", "2026-12-04"), (krita.disk_bytes, krita.flatpak_installation, krita.installed_on))
        self.assertIs(True, krita.user_installed)

        nightly = found["flatpak:org.example.Nightly"]
        self.assertEqual((Origin.OTHER_REPO, "example-nightly"), (nightly.origin, nightly.repo_label))
        self.assertEqual("Nightly", nightly.name)

        runtime = found["flatpak-runtime:org.freedesktop.Platform/25.08"]
        self.assertEqual((Kind.LIBRARY, Tab.SYSTEM, "libraries"), (runtime.kind, runtime.tab, runtime.section))
        self.assertEqual((670_900_000, Origin.FLATHUB), (runtime.disk_bytes, runtime.origin))

    def test_appimage_launcher_outside_the_catalog(self) -> None:
        path = "/home/user/Apps/Obsidian.AppImage"
        app = launcher("obsidian.desktop", name="Obsidian", exec_=f"{path} %U", appimage=path, comment="Ghi chép",
                       path="/home/user/.local/share/applications/obsidian.desktop")
        e = entries(sources(launchers=[app], file_sizes={path: 120_000_000}))[f"appimage:{path}"]
        self.assertEqual((Kind.APP, Tab.YOURS, "windows", Origin.APPIMAGE), (e.kind, e.tab, e.section, e.origin))
        self.assertEqual(("Obsidian", "Ghi chép", path, 120_000_000), (e.name, e.explanation, e.appimage, e.disk_bytes))

    def test_copyq_update_added_counts_as_preinstalled(self) -> None:
        srcs = sources(packages={"copyq": pkg("copyq"), "copyq-plugins": pkg("copyq-plugins", "copyq")},
                       baseline={"copyq", "copyq-plugins"},
                       launchers=[launcher("com.github.hluk.copyq.desktop", name="CopyQ", categories=("Qt", "Utility"))],
                       owners={"/usr/share/applications/com.github.hluk.copyq.desktop": "copyq"})
        e = entries(srcs)["deb:copyq"]
        self.assertEqual(Origin.UPDATE_ADDED, e.origin)
        self.assertIs(False, e.user_installed)
        self.assertEqual((Kind.APP, Tab.YOURS, "windows"), (e.kind, e.tab, e.section))
        # The same when a person's install of something else pulled it in: CaramOS puts it on every computer.
        both = ("copyq", "copyq-plugins")
        pulled = entries(dataclasses.replace(srcs, baseline=set(), automatic=set(both),
                                             apt_events=[event(*both, automatic=both)]))["deb:copyq"]
        self.assertEqual((Origin.UPDATE_ADDED, False), (pulled.origin, pulled.user_installed))

    def test_unknown_baseline_says_on_this_machine(self) -> None:
        # Review Focus 1: an old install or a live USB without initial-status.gz.
        base = dict(packages={"htop": pkg("htop"), "copyq": pkg("copyq")}, baseline=None,
                    program_files={"htop": ["/usr/bin/htop"]}, apt_origins={"htop": "distro", "copyq": "distro"})
        found = entries(sources(**base))
        self.assertIsNone(found["deb:htop"].user_installed)
        self.assertEqual(Origin.UNKNOWN, found["deb:htop"].origin)
        self.assertEqual((Origin.UPDATE_ADDED, False), (found["deb:copyq"].origin, found["deb:copyq"].user_installed))

        helper_run = event("htop", requested_by="",
                           commandline="apt-get -o DPkg::Lock::Timeout=600 -o APT::Status-Fd=1 -y install -- htop")
        self.assertIsNone(entries(sources(apt_events=[helper_run], **base))["deb:htop"].user_installed)

        by_hand = entries(sources(apt_events=[event("htop")], **base))["deb:htop"]
        self.assertEqual((True, Origin.DISTRO, "2026-12-05"), (by_hand.user_installed, by_hand.origin, by_hand.installed_on))
        self.assertEqual((Kind.COMMAND, Tab.YOURS, "commands"), (by_hand.kind, by_hand.tab, by_hand.section))

    def test_update_signature_marks_old_install_packages(self) -> None:
        self.assertEqual("install --yes", classify.UPDATE_SIGNATURE)
        history = pkgdb.parse_apt_history((FIX / "old-install/history.log").read_text())
        runs = {e.commandline: is_update_run(e) for e in history}
        self.assertTrue(runs["apt-get install --yes -- caramos-ota"])
        self.assertTrue(runs["apt-get install --yes -- systemd-zram-generator"])
        self.assertTrue(runs["apt-get install --yes -- /tmp/caramos-app-center-53k8nuvv/caramos-app-center_0.7.0_all.deb"])
        self.assertFalse(runs["apt-get install -y openssh-server"])  # through sudo: Requested-By
        self.assertFalse(runs["apt-get -o DPkg::Lock::Timeout=600 install -y flameshot tlp copyq"])  # the ISO build
        helper = AptEvent(DAY, "apt-get -o APT::Status-Fd=1 install --yes -- vlc", "", (("vlc", "1", False),), (), ())
        self.assertFalse(is_update_run(helper))

        # power-profiles-daemon is in no hand-kept list: a CaramOS update put it back (the ISO build had removed it).
        srcs = sources(packages={"power-profiles-daemon": pkg("power-profiles-daemon"),
                                 "openssh-server": pkg("openssh-server", "openssh")},
                       baseline={"libc6"}, apt_events=history, units=[unit("power-profiles-daemon.service")],
                       owners={"/usr/lib/systemd/system/power-profiles-daemon.service": "power-profiles-daemon"})
        found = entries(srcs)
        power = found["deb:power-profiles-daemon"]
        self.assertEqual((Origin.UPDATE_ADDED, False), (power.origin, power.user_installed))
        self.assertEqual((Kind.SERVICE, Tab.SYSTEM, "services"), (power.kind, power.tab, power.section))
        self.assertIs(True, found["deb:openssh"].user_installed)

    def test_install_date_is_the_install_still_in_place(self) -> None:
        # The ISO build installed git, purged it, and the user installed it again two days later.
        history = [event("git", requested_by="", commandline="apt-get install -y git", start=datetime(2026, 12, 3, 21, 0)),
                   event(requested_by="", commandline="apt-get purge -y git", start=datetime(2026, 12, 3, 21, 1),
                         removed=("git",)),
                   event("git")]
        e = entries(sources(packages={"git": pkg("git")}, apt_events=history,
                            program_files={"git": ["/usr/bin/git"]}))["deb:git"]
        self.assertEqual("2026-12-05", e.installed_on)

    def test_explanation_order(self) -> None:
        custom = {"schema": 1, "entries": {"foo.service": {"vi": "Câu theo dịch vụ.", "en": "By the service."},
                                           "foo": {"vi": "Câu theo tên.", "en": "By the name."}}}
        with tempfile.TemporaryDirectory() as tmp:
            Path(tmp, "bar.desktop").write_text("[Desktop Entry]\nType=Application\nName=Bar\nExec=bar\n"
                                                "Comment=Notes\nComment[vi]=Ghi chú\n", encoding="utf-8")
            bar = desktop_files.scan_launchers([Path(tmp)], ["X-Cinnamon"], "vi_VN.UTF-8")[0]
        bar = dataclasses.replace(bar, path="/usr/share/applications/bar.desktop")
        srcs = sources(packages={"foo": pkg("foo", summary="Foo daemon"), "bar": pkg("bar", summary="Bar tool"),
                                 "baz": pkg("baz", summary="Baz library")},
                       baseline={"foo", "bar", "baz"}, units=[unit("foo.service")], launchers=[bar],
                       owners={"/usr/lib/systemd/system/foo.service": "foo", "/usr/share/applications/bar.desktop": "bar"},
                       apt_summaries={"baz": "Thư viện Baz"})
        r = dataclasses.replace(rules(), explain=custom)
        found = {e.id: e for e in build_entries(srcs, CATALOG, r)}
        self.assertEqual("Câu theo dịch vụ.", found["deb:foo"].explanation)  # the unit's sentence beats the name's
        self.assertEqual("Ghi chú", found["deb:bar"].explanation)  # Comment[vi], no sentence of ours
        self.assertEqual("Thư viện Baz", found["deb:baz"].explanation)  # the translated summary
        english = {e.id: e for e in build_entries(srcs, CATALOG, dataclasses.replace(r, lang="en"))}
        self.assertEqual("Baz library", english["deb:baz"].explanation)  # the dpkg summary

    def test_names_from_launchers_autostart_and_package(self) -> None:
        srcs = sources(
            packages={"acme": pkg("acme"), "acme-data": pkg("acme-data", "acme"), "colorcal": pkg("colorcal"),
                      "libfoo1": pkg("libfoo1", "foo")},
            baseline={"acme", "acme-data", "colorcal", "libfoo1"},
            launchers=[launcher("acme-write.desktop", name="Ghi USB"), launcher("acme-format.desktop", name="Định dạng USB"),
                       launcher("acme-hidden.desktop", name="Ẩn", visible=False)],
            autostart=[autostart("colorcal.desktop", name="Màu màn hình")],
            owners={"/usr/share/applications/acme-write.desktop": "acme",
                    "/usr/share/applications/acme-format.desktop": "acme-data",
                    "/usr/share/applications/acme-hidden.desktop": "acme",
                    "/etc/xdg/autostart/colorcal.desktop": "colorcal"})
        found = entries(srcs)
        self.assertEqual("Acme", found["deb:acme"].name)  # several launchers in the menu: the source, capitalized
        self.assertEqual("Màu màn hình", found["deb:colorcal"].name)
        self.assertEqual("libfoo1", found["deb:foo"].name)
        one = sources(packages={"acme": pkg("acme")}, baseline={"acme"},
                      launchers=[launcher("acme-write.desktop", name="Ghi USB"), launcher("acme-hidden.desktop", visible=False)],
                      owners={"/usr/share/applications/acme-write.desktop": "acme",
                              "/usr/share/applications/acme-hidden.desktop": "acme"})
        self.assertEqual("Ghi USB", entries(one)["deb:acme"].name)  # one launcher in the menu: its name


class OneEntryPerCatalogAppTests(unittest.TestCase):
    """Owner 14/12: a catalog app installed from another of its sources (its Flathub or Ubuntu twin, sources.py) is
    one entry, the catalog's, with the source named; never a separate Flatpak or package entry."""

    VLC_FLATPAK = FlatpakRef("org.videolan.VLC", "VLC", "3.0.24", "stable", "system", "flathub", 150_000_000, "app")
    VLC_LAUNCHER = launcher("org.videolan.VLC.desktop", name="VLC media player", flatpak_id="org.videolan.VLC",
                            path="/var/lib/flatpak/exports/share/applications/org.videolan.VLC.desktop")

    def test_vlc_from_flathub_is_the_catalogs_vlc(self) -> None:
        found = entries(sources(flatpaks=[self.VLC_FLATPAK], launchers=[self.VLC_LAUNCHER]))
        self.assertNotIn("flatpak:org.videolan.VLC", found)
        vlc = found["catalog:vlc"]
        self.assertEqual(("VLC", "vlc", ("flathub",)), (vlc.name, vlc.catalog_id, vlc.catalog_sources))
        self.assertEqual(("org.videolan.VLC", "system", Origin.FLATHUB), (vlc.flatpak_id, vlc.flatpak_installation,
                                                                         vlc.origin))
        self.assertEqual(((), 150_000_000, "3.0.24"), (vlc.packages, vlc.disk_bytes, vlc.version))
        self.assertEqual(("org.videolan.VLC.desktop",), vlc.launchers)
        self.assertEqual((Kind.APP, Tab.YOURS, "windows"), (vlc.kind, vlc.tab, vlc.section))

    def test_gimp_from_ubuntu_is_the_catalogs_gimp(self) -> None:
        packages = {"gimp": pkg("gimp", "gimp", "2.10.36-3ubuntu0.24.04.1"),
                    "gimp-data": pkg("gimp-data", "gimp", "2.10.36-3ubuntu0.24.04.1")}
        found = entries(sources(packages=packages, automatic={"gimp-data"}, apt_origins={"gimp": "distro"},
                                apt_events=[event("gimp", "gimp-data", automatic=("gimp-data",))]))
        self.assertNotIn("deb:gimp", found)
        gimp = found["catalog:gimp"]
        self.assertEqual(("GIMP", "gimp", ("ubuntu",)), (gimp.name, gimp.catalog_id, gimp.catalog_sources))
        self.assertEqual((("gimp", "gimp-data"), "", Origin.DISTRO, True),
                         (gimp.packages, gimp.flatpak_id, gimp.origin, gimp.user_installed))

    def test_the_own_way_names_its_source(self) -> None:
        packages = {"vlc": pkg("vlc", "vlc", "3.0.20-3build6")}
        vlc = entries(sources(packages=packages, catalog_installed={"vlc"}, apt_events=[event("vlc")]))["catalog:vlc"]
        self.assertEqual((("ubuntu",), Origin.CATALOG), (vlc.catalog_sources, vlc.origin))
        chrome = entries(sources(packages={"google-chrome-stable": pkg("google-chrome-stable")},
                                 catalog_installed={"google-chrome"}))["catalog:google-chrome"]
        self.assertEqual(("vendor-deb",), chrome.catalog_sources)

    def test_an_app_with_one_source_says_nothing(self) -> None:
        found = entries(sources(packages={"caramos-business": pkg("caramos-business")},
                                catalog_installed={"caramos-business"}))
        self.assertEqual((), found["catalog:caramos-business"].catalog_sources)

    def test_two_copies_are_still_one_entry(self) -> None:
        packages = {"vlc": pkg("vlc", "vlc", "3.0.20-3build6")}
        found = entries(sources(packages=packages, catalog_installed={"vlc"}, apt_events=[event("vlc")],
                                flatpaks=[self.VLC_FLATPAK], launchers=[self.VLC_LAUNCHER]))
        self.assertEqual(["catalog:vlc"], [key for key, e in found.items() if e.catalog_id == "vlc"])
        self.assertNotIn("flatpak:org.videolan.VLC", found)
        vlc = found["catalog:vlc"]
        self.assertEqual((("ubuntu", "flathub"), ("vlc",), "org.videolan.VLC", Origin.CATALOG),
                         (vlc.catalog_sources, vlc.packages, vlc.flatpak_id, vlc.origin))

    def test_a_flatpak_of_this_account_stays_its_own_entry(self) -> None:
        # Flathub twins are installed for the whole computer; one in the person's own installation is theirs.
        ref = dataclasses.replace(self.VLC_FLATPAK, installation="user")
        found = entries(sources(flatpaks=[ref]))
        self.assertNotIn("catalog:vlc", found)
        self.assertIn("flatpak:org.videolan.VLC", found)

    def test_an_ubuntu_twin_needs_every_package(self) -> None:
        self.assertNotIn("catalog:gimp", entries(sources(packages={"gimp-data": pkg("gimp-data", "gimp")})))

    def test_the_json_keeps_the_sources(self) -> None:
        vlc = entries(sources(flatpaks=[self.VLC_FLATPAK], launchers=[self.VLC_LAUNCHER]))["catalog:vlc"]
        self.assertEqual(vlc, entry_from_dict(json.loads(json.dumps(entry_to_dict(vlc)))))


class OwnershipTests(unittest.TestCase):
    def test_autostart_without_owner_joins_the_program_it_runs(self) -> None:
        srcs = sources(packages={"flameshot": pkg("flameshot")}, baseline={"flameshot"},
                       launchers=[launcher("org.flameshot.Flameshot.desktop", name="Flameshot", exec_="flameshot")],
                       autostart=[autostart("flameshot.desktop", system=False,
                                            exec_="env QT_XCB_GL_INTEGRATION=none /usr/bin/flameshot")],
                       owners={"/usr/share/applications/org.flameshot.Flameshot.desktop": "flameshot"})
        found = entries(srcs)
        self.assertEqual(["deb:flameshot"], list(found))
        self.assertEqual(("flameshot.desktop",), found["deb:flameshot"].autostart)

    def test_autostart_of_a_flatpak_and_of_an_appimage(self) -> None:
        image = "/home/user/Apps/Foo.AppImage"
        srcs = sources(flatpaks=[FlatpakRef("org.telegram.desktop", "Telegram", "6", "stable", "system", "flathub", 1, "app"),
                                 FlatpakRef("org.kde.krita", "Krita", "5", "stable", "system", "flathub", 1, "app")],
                       launchers=[launcher("org.kde.krita.desktop", flatpak_id="org.kde.krita",
                                           exec_="/usr/bin/flatpak run --branch=stable org.kde.krita"),
                                  launcher("org.telegram.desktop.desktop", flatpak_id="org.telegram.desktop",
                                           exec_="/usr/bin/flatpak run --branch=stable --command=Telegram org.telegram.desktop -- %u"),
                                  launcher("foo.desktop", exec_=image, appimage=image)],
                       autostart=[autostart("org.telegram.desktop.desktop", system=False,
                                            exec_="flatpak run --command=Telegram org.telegram.desktop -startintray"),
                                  autostart("foo.desktop", system=False, exec_=f"{image} --hidden")])
        found = entries(srcs)
        self.assertEqual(("org.telegram.desktop.desktop",), found["flatpak:org.telegram.desktop"].autostart)
        self.assertEqual((), found["flatpak:org.kde.krita"].autostart)
        self.assertEqual(("foo.desktop",), found[f"appimage:{image}"].autostart)

    def test_autostart_nobody_runs_is_its_own_entry(self) -> None:
        srcs = sources(autostart=[autostart("caramos-theme.desktop", name="CaramOS theme",
                                            exec_="/usr/bin/caramos-theme-apply")])
        e = entries(srcs)["autostart:caramos-theme.desktop"]
        self.assertEqual((Kind.SESSION, Tab.SYSTEM, "session"), (e.kind, e.tab, e.section))
        self.assertEqual(("caramos-theme.desktop",), e.autostart)
        self.assertEqual("caramos", e.lock)
        self.assertEqual(explained("caramos-theme.desktop"), e.explanation)

    def test_user_copy_of_a_launcher_keeps_its_package(self) -> None:
        # Editing a menu entry copies its file to ~/.local/share/applications, which no package owns.
        copy = launcher("firefox.desktop", name="Firefox", categories=("Network", "WebBrowser"),
                        path="/home/user/.local/share/applications/firefox.desktop")
        srcs = sources(packages={"firefox": pkg("firefox")}, baseline={"firefox"}, launchers=[copy],
                       owners={"/usr/share/applications/firefox.desktop": "firefox"})
        e = entries(srcs)["deb:firefox"]
        self.assertEqual((Kind.APP, "windows", ("firefox.desktop",)), (e.kind, e.section, e.launchers))

    def test_every_package_belongs_to_exactly_one_entry(self) -> None:
        packages = {"nginx": pkg("nginx"), "nginx-common": pkg("nginx-common", "nginx"),
                    "linux-image-6.14.0-37-generic": pkg("linux-image-6.14.0-37-generic", "linux-signed-hwe-6.14"),
                    "caramos-business": pkg("caramos-business"), "libgtk-3-0t64": pkg("libgtk-3-0t64", "gtk+3.0")}
        found = entries(sources(packages=packages, catalog_installed={"caramos-business"}))
        owned = [p for e in found.values() for p in e.packages]
        self.assertEqual(sorted(packages), sorted(owned))


class RulesFileTests(unittest.TestCase):
    FORBIDDEN = re.compile(r"\b(gói|ppa|systemd|units?|daemons?|dependenc(y|ies)|migrations?|repositor(y|ies)|packages?)\b",
                           re.IGNORECASE)

    def test_shipped_rules_load(self) -> None:
        r = rules()
        self.assertEqual({"vi": "Cập nhật CaramOS", "en": "CaramOS updates"}, r.classify["names"]["caramos-ota"])
        self.assertEqual({"vi": "Bộ gõ tiếng Việt", "en": "Vietnamese input"}, r.classify["names"]["fcitx5"])
        self.assertEqual("caramos", r.classify["sections"]["fcitx5*"])
        self.assertEqual("caramos", r.classify["sections"]["caramos-*"])
        self.assertEqual({"caramos-ota": "update-center", "nvidia-driver-*": "driver-check"}, r.classify["tools"])
        for name in ("copyq", "xclip", "fastfetch", "systemd-zram-generator", "xcape", "hw-probe"):
            self.assertIn(name, r.classify["caramos_update_added"])
        self.assertGreaterEqual(len(r.explain["entries"]), 150)
        sections = {s for tab in SECTIONS.values() for s in tab}
        self.assertTrue(set(r.classify["sections"].values()) <= sections)

    def test_bad_rules_file_is_an_error(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            for name in ("classify.json", "explain.json", "protected.json"):
                Path(tmp, name).write_bytes((DATA / name).read_bytes())
            Path(tmp, "explain.json").write_text('{"schema": 1, "entries": {"x": {"vi": "Chỉ một thứ tiếng."}}}')
            with self.assertRaises(classify.RulesError):
                load_rules(Path(tmp), LockContext(KERNEL, KERNEL, ()), "vi")
            Path(tmp, "explain.json").unlink()
            with self.assertRaises(classify.RulesError):
                load_rules(Path(tmp), LockContext(KERNEL, KERNEL, ()), "vi")

    def test_copy_rules_in_shipped_texts(self) -> None:
        # Spec 7.6: no technical words and no "·" in what the user reads; one plain sentence each.
        r = rules()
        texts = [(f"names/{key}/{lang}", value[lang]) for key, value in r.classify["names"].items() for lang in ("vi", "en")]
        for key, value in r.explain["entries"].items():
            texts += [(f"explain/{key}/{field}", value[field]) for field in ("vi", "en", "use_vi", "use_en") if field in value]
        for name, value in vars(classify).items():  # the kernel's name and sentences
            if name.startswith("KERNEL_") and isinstance(value, dict):
                texts += [(f"classify.{name}/{lang}", value[lang]) for lang in ("vi", "en")]
        self.assertGreater(len(texts), 300)
        for where, text in texts:
            with self.subTest(where):
                self.assertTrue(text.strip(), "empty")
                self.assertNotIn("·", text)
                self.assertIsNone(self.FORBIDDEN.search(text), text)
        for key, value in r.explain["entries"].items():
            for lang in ("vi", "en"):
                with self.subTest(f"{key}/{lang}"):
                    sentence = value[lang]
                    self.assertTrue(sentence.endswith("."), sentence)
                    self.assertEqual(1, len(re.findall(r"[.!?](?:\s|$)", sentence)), sentence)


class RoundTripTests(unittest.TestCase):
    def test_entry_dict_round_trip(self) -> None:
        full = Entry(id="deb:nginx", name="nginx", icon="nginx", kind=Kind.SERVICE, tab=Tab.YOURS, section="background",
                     origin=Origin.OTHER_REPO, user_installed=True, installed_on="2026-12-05", repo_label="nginx.org",
                     explanation="Máy chủ web.", usage="Mở http://localhost.", categories=("Network",),
                     packages=("nginx", "nginx-common"), flatpak_id="", flatpak_installation="", appimage="",
                     catalog_id="", launchers=("nginx.desktop",), units=("nginx.service",), autostart=("a.desktop",),
                     disk_bytes=1_603_584, ram_bytes=12_582_912, version="1.24.0",
                     update=UpdateInfo("1.24.0", "1.26.0", 600_000, "apt", ("nginx-common",)), lock="", tool="",
                     warning="")
        for entry in (full, dataclasses.replace(full, update=None, user_installed=None, ram_bytes=None)):
            data = entry_to_dict(entry)
            self.assertEqual(data, json.loads(json.dumps(data)))  # plain JSON types only
            self.assertEqual(entry, entry_from_dict(json.loads(json.dumps(data))))
        data = entry_to_dict(full)
        self.assertEqual(("service", "yours", "other-repo"), (data["kind"], data["tab"], data["origin"]))
        self.assertEqual(["nginx", "nginx-common"], data["packages"])
        self.assertEqual({"current": "1.24.0", "new": "1.26.0", "download_bytes": 600_000, "source": "apt",
                          "packages": ["nginx-common"]}, data["update"])
        # An update an older App Center wrote has no packages.
        del data["update"]["packages"]
        self.assertEqual((), entry_from_dict(data).update.packages)
        self.assertEqual("update-added", Origin.UPDATE_ADDED.value)
        self.assertEqual("caramos-repo", Origin.CARAMOS_REPO.value)


def fixture_sources(edition: str, root: Path) -> tuple[Sources, LockContext, str, dict[str, Package]]:
    """Sources read from a fixture folder through the real parsers, as the scan child reads them on that machine.
    root: an empty folder that stands in for / (unit files are created there for units.read_units)."""

    folder = FIX / edition
    text = {path.name: path.read_text(encoding="utf-8") for path in folder.iterdir() if path.is_file()}
    facts = dict(line.split(": ", 1) for line in text["facts.txt"].splitlines() if ": " in line)
    desktop, lang = facts["XDG_CURRENT_DESKTOP"], ("vi" if "vi_VN" in facts["locale"] else "en")
    names = desktop_files.desktop_names({"XDG_CURRENT_DESKTOP": desktop})
    packages = pkgdb.parse_packages(text["dpkg-query.txt"])
    owners = pkgdb.parse_owners(text["owners.txt"])
    program_files: dict[str, list[str]] = {}
    for line in text["program-files.txt"].splitlines():
        name, _, path = line.partition("\t")
        program_files.setdefault(name, []).append(path)

    applications = folder / "launchers"

    def real_path(path: str) -> str:
        relative = Path(path).relative_to(applications).as_posix()
        return "/home/user/" + relative[len("home/"):] if relative.startswith("home/") else "/" + relative

    dirs = [applications / d for d in ("home/.local/share/applications", "home/.local/share/flatpak/exports/share/applications",
                                       "var/lib/flatpak/exports/share/applications", "usr/local/share/applications",
                                       "usr/share/applications")]
    with mock.patch.object(desktop_files, "_tryexec_found", return_value=True):  # the programs are on that machine
        launchers = [dataclasses.replace(item, path=real_path(item.path))
                     for item in desktop_files.scan_launchers(dirs, names, lang)]
    autostart = [dataclasses.replace(item, system_path=f"/etc/xdg/autostart/{item.file_name}" if item.system_path else "",
                                     user_path=f"/home/user/.config/autostart/{item.file_name}" if item.user_path else "")
                 for item in desktop_files.scan_autostart(folder / "autostart", folder / "autostart-user", names, lang)]

    for path in owners:  # the unit files dpkg knows, also under /usr/lib for /lib, as on a merged-/usr system
        if path.endswith((".service", ".timer")):
            for spelling in {path, "/usr" + path if path.startswith("/lib/") else path}:
                (root / spelling.lstrip("/")).parent.mkdir(parents=True, exist_ok=True)
                (root / spelling.lstrip("/")).touch()

    def run(args: list[str]) -> str:
        user = "--user" in args
        name = "systemctl-user-show.txt" if user else "systemctl-show.txt"
        if "list-unit-files" in args:
            name = "unit-files-user.txt" if user else "unit-files.txt"
        return text[name]

    found_units = []
    for scope in ("system", "user"):
        for item in units.read_units(scope, run, root):
            fragment = item.fragment
            if fragment.startswith(str(root)):
                fragment = fragment[len(str(root)):]
            found_units.append(dataclasses.replace(item, fragment=fragment))

    flatpaks = (flatpak_info.parse_list(text["flatpak-apps.txt"], "app")
                + flatpak_info.parse_list(text["flatpak-runtimes.txt"], "runtime"))
    debs = {p.name for p in packages.values()}
    app_ids = {ref.app_id for ref in flatpaks if ref.kind == "app"}
    catalog_installed = {app.id for app in CATALOG.apps.values()
                         if detect.is_installed(app, app_ids, debs, "full", applications / "usr/share/applications")}
    srcs = Sources(
        packages=packages, automatic=pkgdb.parse_extended_states(text["extended_states"]),
        baseline=pkgdb.read_baseline(folder / "initial-status.txt"), apt_events=pkgdb.parse_apt_history(text["history.log"]),
        owners=owners, program_files=program_files,
        apt_origins={p.name: "caramos-repo" if "caramos" in p.version else "distro" for p in packages.values()},
        apt_summaries={}, launchers=launchers, autostart=autostart, units=found_units, flatpaks=flatpaks,
        flatpak_events=flatpak_info.parse_history(text["flatpak-history.txt"], datetime(2026, 12, 5, 18, 0)),
        catalog_installed=catalog_installed,
        zalo_state={"repository": "VN-Linux-Family/zalo-for-linux", "tag": "v26.10.11",
                    "asset": "Zalo-26.10.11+ZaDark-26.10-0123abc-x86_64.AppImage", "sha256": "0" * 64, "flavour": "full"},
        zalo_state_mtime=datetime(2026, 12, 5, 15, 2).timestamp(), web_launchers={}, app_center_records=[],
        file_sizes={ZALO: 262_144_000})
    shipped = protected.load_protected(DATA / "protected.json")
    context = protected.lock_context(packages, shipped, facts["uname -r"])   # the scan's, as the helper's
    return srcs, context, lang, packages


class FixtureTests(unittest.TestCase):
    def check_edition(self, edition: str, files_entry: str) -> list[Entry]:
        with tempfile.TemporaryDirectory() as tmp:
            srcs, context, lang, packages = fixture_sources(edition, Path(tmp))
        found = build_entries(srcs, CATALOG, load_rules(DATA, context, lang))
        by_id = {e.id: e for e in found}
        self.assertEqual(len(found), len(by_id))
        firefox = next(e for e in found if "firefox" in e.packages)
        yours = {"catalog:zalo-full": "windows", "catalog:onlyoffice": "windows", firefox.id: "windows",
                 files_entry: "windows", "deb:nginx": "background", "deb:git": "commands"}
        system = {"deb:caramos-ota": "caramos", "deb:fcitx5": "caramos", "deb:cups": "services",
                  "deb:network-manager": "services", f"kernel:{context.running_kernel}": "drivers",
                  "deb:gtk+3.0": "libraries"}
        for tab, expected in ((Tab.YOURS, yours), (Tab.SYSTEM, system)):
            for entry_id, section in expected.items():
                with self.subTest(edition=edition, entry=entry_id):
                    self.assertEqual((tab, section), (by_id[entry_id].tab, by_id[entry_id].section))
        self.assertIn("libgtk-3-0t64", by_id["deb:gtk+3.0"].packages)
        meta = by_id["deb:mint-meta"]   # named by its source, so both editions read the same plain name
        self.assertEqual(("Base software set" if lang == "en" else "Bộ phần mềm gốc"), meta.name)
        self.assertTrue(any(p.startswith("mint-meta-") for p in meta.packages))
        self.assertEqual(("nginx", "nginx-common"), by_id["deb:nginx"].packages)
        self.assertIn("nginx.service", by_id["deb:nginx"].units)
        self.assertEqual(Origin.PREINSTALLED, firefox.origin)
        self.assertEqual("26.10.11", by_id["catalog:zalo-full"].version)
        self.assertEqual("update-center", by_id["deb:caramos-ota"].tool)
        self.assertEqual("kernel", by_id[f"kernel:{context.running_kernel}"].lock)
        self.assertEqual("core", by_id["deb:accountsservice"].lock)   # R64: accounts-daemon.service is locked
        # Lock list fixes: the entry that holds one of the warned packages asks before its service is stopped, and the
        # kernel metapackages and wpa_supplicant (Wi-Fi) are locked.
        for package, kind in (("ufw", "firewall"), ("cups", "printing"), ("bluez", "bluetooth"),
                              ("modemmanager", "modem"), ("avahi-daemon", "discovery")):
            with self.subTest(edition=edition, warned=package):
                holder = next(e for e in found if package in e.packages)
                self.assertEqual(kind, holder.warning)
        self.assertEqual("printing", by_id["deb:cups"].warning)
        self.assertEqual("", by_id["deb:bluez"].lock)   # bluetooth.service is also dbus-org.bluez.service: no lock
        locked = {p: e.lock for e in found for p in e.packages}
        self.assertEqual("kernel-updates", locked["linux-generic-hwe-24.04"])
        self.assertEqual("core", next(e.lock for e in found if "wpasupplicant" in e.packages))
        network_icon = by_id["deb:network-manager-applet"]  # spec 7.4: the network icon runs with the session
        self.assertEqual(("session", "autostart"), (network_icon.section, network_icon.lock))
        for e in found:
            with self.subTest(edition=edition, entry=e.id):
                self.assertIn(e.section, SECTIONS[e.tab])
                self.assertTrue(e.name)
        owned = [p for e in found for p in e.packages]
        self.assertEqual(sorted(packages), sorted(owned))  # every package is in exactly one entry
        self.assertGreater(sum(e.section == "libraries" for e in found), 500)
        return found

    def test_integration_cinnamon_fixture(self) -> None:
        found = self.check_edition("cinnamon", "deb:nemo")
        by_id = {e.id: e for e in found}
        self.assertEqual("Cập nhật CaramOS", by_id["deb:caramos-ota"].name)
        self.assertEqual("session", by_id["deb:nemo"].lock)
        terminal = by_id["deb:gnome-terminal"]  # its launcher says OnlyShowIn=GNOME, and Cinnamon lists it anyway
        self.assertEqual((Tab.YOURS, "windows", "Terminal"), (terminal.tab, terminal.section, terminal.name))
        self.assertIn("TerminalEmulator", terminal.categories)  # categories come from launchers in the menu
        ssh = by_id["deb:openssh"]  # the test machine's setup installed openssh-server
        self.assertEqual((Tab.YOURS, "background", "Kết nối SSH"), (ssh.tab, ssh.section, ssh.name))

    def test_the_terminal_of_caramos_2_is_everyday_and_explained(self) -> None:
        """velocitty stands where gnome-terminal stood in Mint 27."""

        data = Path(__file__).parents[1] / "usr/share/caramos-app-center"
        everyday = json.loads((data / "classify.json").read_text(encoding="utf-8"))["everyday_apps"]
        self.assertLessEqual({"gnome-terminal", "velocitty"}, set(everyday))
        self.assertIn('"velocitty": {', (data / "explain.json").read_text(encoding="utf-8"))

    def test_integration_xfce_fixture(self) -> None:
        found = self.check_edition("xfce", "deb:thunar")
        by_id = {e.id: e for e in found}
        self.assertEqual("CaramOS updates", by_id["deb:caramos-ota"].name)
        self.assertEqual((Tab.YOURS, "windows"), (by_id["deb:nemo"].tab, by_id["deb:nemo"].section))  # Files on Xfce too
        self.assertEqual("session", by_id["deb:nemo"].lock)   # Cinnamon's session: the helper locks it on Xfce too
        terminal = by_id["deb:xfce4-terminal"]  # an Xfce program, but an everyday one
        self.assertEqual((Tab.YOURS, "windows"), (terminal.tab, terminal.section))
        plugin = by_id["deb:xfce4-caramos-plugin"]  # the CaramOS buttons on the Xfce panel
        self.assertEqual((Tab.SYSTEM, "caramos", "caramos", "CaramOS panel buttons"),
                         (plugin.tab, plugin.section, plugin.lock, plugin.name))


if __name__ == "__main__":
    unittest.main()
