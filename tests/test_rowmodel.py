"""Row buttons, filters, sentences and the removal dialog, without GTK. Tests run without a .mo file, so they
assert the English msgids."""

from __future__ import annotations

import unittest
from dataclasses import replace
from datetime import datetime
from pathlib import Path

from caramos_app_center import protected, rowmodel
from caramos_app_center.model import Entry, Kind, Origin, Tab, UpdateInfo
from caramos_app_center.pkgdb import Package
from caramos_app_center.protected import RemovalPlan
from caramos_app_center.units import Unit

MB = 1024**2
NOW = datetime(2026, 12, 5, 15, 0)


def entry(id: str = "deb:thing", name: str = "Thing", **kw) -> Entry:
    values = dict(kind=Kind.APP, tab=Tab.YOURS, section="windows", origin=Origin.DISTRO, packages=(id[4:],))
    values.update(kw)
    return Entry(id=id, name=name, **values)


def unit(name: str, active: str = "inactive", file_state: str = "disabled", result: str = "success") -> Unit:
    return Unit(name, "system", "", "loaded", active, "dead", file_state, "", result, None)


NEW_WARNINGS = {
    "printing": "This computer could no longer print.",
    "bluetooth": "This computer could no longer use Bluetooth.",
    "modem": "USB 3G/4G sticks would stop working on this computer.",
    "discovery": "This computer would no longer find printers and other computers on the network by itself.",
    "memory": "A computer with little memory could freeze when many apps are open.",
    "keyring": "Apps would no longer remember saved passwords and logins.",
    "screen-lock": "This computer would no longer lock the screen when you step away.",
}


def plan(requested=("nginx",), removed=("nginx", "nginx-common"), orphans=(), locked=(), error="") -> RemovalPlan:
    return RemovalPlan(tuple(requested), tuple(removed), tuple(orphans), tuple(locked), error)


NEW = UpdateInfo("1.0", "2.0", 1000, "apt")


class ButtonTest(unittest.TestCase):
    def test_buttons_normal_with_update(self) -> None:
        buttons, status = rowmodel.row_buttons(entry(update=NEW), busy=False)
        self.assertEqual(["update", "reinstall", "remove"], [b.action for b in buttons])
        self.assertEqual(["Update", "Reinstall", "Remove"], [b.label for b in buttons])
        self.assertEqual(["tinted", "tinted", "tinted"], [b.style for b in buttons])
        self.assertTrue(all(b.sensitive and b.tooltip == "" for b in buttons))
        self.assertEqual("", status)

    def test_no_update_button_without_a_new_version(self) -> None:
        buttons, _ = rowmodel.row_buttons(entry(), busy=False)
        self.assertEqual(["reinstall", "remove"], [b.action for b in buttons])

    def test_buttons_locked(self) -> None:
        # Spec 7.4: a locked entry has neither Reinstall nor Remove, only "Needed by the system" (the mock-up's Tệp
        # row). An entry locked by its unit (ruling R64: accountsservice, by accounts-daemon.service) is no different.
        buttons, status = rowmodel.row_buttons(entry("deb:nemo", "Files", lock="core"), busy=False)
        self.assertEqual([], [b.action for b in buttons])
        self.assertEqual("Needed by the system", status)
        accounts = entry("deb:accountsservice", "User accounts", kind=Kind.SERVICE, section="services",
                         tab=Tab.SYSTEM, units=("accounts-daemon.service",), lock="core")
        self.assertEqual(set(), rowmodel.possible_actions(accounts, home="/home/an"))

    def test_locked_entry_with_update_keeps_update(self) -> None:
        buttons, status = rowmodel.row_buttons(entry(lock="core", update=NEW), busy=False)
        self.assertEqual(["update"], [b.action for b in buttons])
        self.assertEqual("Needed by the system", status)

    def test_buttons_tool(self) -> None:
        buttons, status = rowmodel.row_buttons(
            entry("deb:caramos-ota", "CaramOS Update", tool="update-center", lock="caramos"), busy=False)
        self.assertEqual([("open-tool", "Open the Update Center")], [(b.action, b.label) for b in buttons])
        self.assertEqual("", status)
        driver, _ = rowmodel.row_buttons(entry(kind=Kind.DRIVER, tool="driver-check", lock="driver"), busy=False)
        self.assertEqual("Open Driver Check", driver[0].label)

    def test_tool_button_stays_usable_while_busy(self) -> None:
        buttons, _ = rowmodel.row_buttons(entry(tool="update-center"), busy=True)
        self.assertTrue(buttons[0].sensitive)

    def test_buttons_library_none(self) -> None:
        lib = entry("deb:libgtk-3-0", "libgtk", kind=Kind.LIBRARY, tab=Tab.SYSTEM, section="libraries")
        self.assertEqual(([], ""), rowmodel.row_buttons(lib, busy=False))
        self.assertEqual(set(), rowmodel.possible_actions(lib))

    def test_old_kernel_can_only_be_removed(self) -> None:
        kernel = entry("kernel:6.8.0-1", "Linux 6.8", kind=Kind.KERNEL, tab=Tab.SYSTEM, section="drivers")
        buttons, _ = rowmodel.row_buttons(kernel, busy=False)
        self.assertEqual(["remove"], [b.action for b in buttons])

    def test_kernel_and_driver_never_get_update(self) -> None:
        kernel = entry("kernel:6.8.0-1", "Linux 6.8", kind=Kind.KERNEL, tab=Tab.SYSTEM, section="drivers", update=NEW)
        driver = entry("deb:nvidia", "NVIDIA", kind=Kind.DRIVER, tab=Tab.SYSTEM, section="drivers", update=NEW)
        self.assertEqual(["remove"], [b.action for b in rowmodel.row_buttons(kernel, busy=False)[0]])
        self.assertEqual([], [b.action for b in rowmodel.row_buttons(driver, busy=False, running=None)[0] if b.action == "update"])
        self.assertNotIn("update", rowmodel.possible_actions(driver))
        tool = entry(kind=Kind.DRIVER, tool="driver-check", update=NEW)
        self.assertEqual(["open-tool"], [b.action for b in rowmodel.row_buttons(tool, busy=False)[0]])

    def test_busy_disables_with_tooltip(self) -> None:
        buttons, _ = rowmodel.row_buttons(entry(update=NEW), busy=True)
        self.assertEqual(3, len(buttons))
        for button in buttons:
            self.assertFalse(button.sensitive)
            self.assertEqual("Wait until the current job is done", button.tooltip)

    def test_running_entry_shows_progress(self) -> None:
        self.assertEqual(([], "Updating… 45%"), rowmodel.row_buttons(entry(update=NEW), busy=True, running=("update", 45)))
        self.assertEqual("Reinstalling…", rowmodel.row_buttons(entry(), busy=True, running=("reinstall", None))[1])
        self.assertEqual("Removing… 0%", rowmodel.row_buttons(entry(), busy=True, running=("remove", 0))[1])

    def test_appimage_outside_catalog_has_no_reinstall(self) -> None:
        image = entry("appimage:/home/a/Tool.AppImage", "Tool", origin=Origin.APPIMAGE, packages=(),
                      appimage="/home/a/Tool.AppImage")
        self.assertEqual({"remove"}, rowmodel.possible_actions(image, home="/home/a"))
        catalog = entry("catalog:zalo-full", "Zalo", origin=Origin.CATALOG, packages=(), appimage="/x", catalog_id="zalo-full")
        self.assertEqual({"reinstall", "remove"}, rowmodel.possible_actions(catalog, home="/home/a"))

    def test_a_web_app_has_no_reinstall(self) -> None:
        # Round 2: TheColor.com offered Reinstall; its launcher is all there is.
        web = entry("catalog:thecolor", "TheColor.com", origin=Origin.CATALOG, packages=(), catalog_id="thecolor",
                    kind=Kind.WEB, launchers=("caramos-web-thecolor.desktop",))
        self.assertTrue(rowmodel.is_web_app(web))
        self.assertEqual({"open", "remove"}, rowmodel.possible_actions(web, home="/home/a"))
        recipe = entry("catalog:zed", "Zed", origin=Origin.CATALOG, packages=(), catalog_id="zed",
                       launchers=("dev.zed.Zed.desktop",))
        self.assertIn("reinstall", rowmodel.possible_actions(recipe, home="/home/a"))

    def test_an_appimage_the_catalog_does_not_own_is_removed_only_from_the_home_folder(self) -> None:
        # Ruling R61: useractions.remove_user_appimage removes only an AppImage inside the home folder, and no helper
        # verb removes one elsewhere, so no Remove button for it; its Details still show the file.
        def image(path: str) -> Entry:
            return entry(f"appimage:{path}", "Tool", origin=Origin.APPIMAGE, packages=(), appimage=path)

        self.assertEqual({"remove"}, rowmodel.possible_actions(image("/home/a/Apps/Tool.AppImage"), home="/home/a"))
        self.assertEqual({"remove"}, rowmodel.possible_actions(image("/home/a/Tool.AppImage"), home="/home/a/"))
        for path in ("/opt/Tool.AppImage", "/home/ab/Tool.AppImage", "/home/a/../b/Tool.AppImage",
                     "Apps/Tool.AppImage"):
            self.assertEqual(set(), rowmodel.possible_actions(image(path), home="/home/a"), path)
        self.assertEqual(set(), rowmodel.possible_actions(image("/home/a/Tool.AppImage"), home="/"))
        self.assertEqual(set(), rowmodel.possible_actions(image("/home/a/Tool.AppImage")))   # no home folder given
        outside = image("/opt/Tool.AppImage")
        self.assertEqual(([], ""), rowmodel.row_buttons(outside, busy=False, home="/home/a"))
        self.assertIn("AppImage file: /opt/Tool.AppImage", rowmodel.details_lines(outside, {}))
        # The catalog's own AppImage (Zalo's recipe removes it), wherever it is.
        zalo = entry("catalog:zalo-full", "Zalo", origin=Origin.CATALOG, packages=(), catalog_id="zalo-full",
                     appimage="/usr/local/bin/Zalo.AppImage")
        self.assertEqual({"reinstall", "remove"}, rowmodel.possible_actions(zalo, home="/home/a"))

    def test_the_detail_pages_open_button_is_the_main_one(self) -> None:
        buttons, _ = rowmodel.row_buttons(entry(launchers=("thing.desktop",)), busy=False, detail=True)
        self.assertEqual(["open", "reinstall", "remove"], [b.action for b in buttons])
        self.assertEqual(["suggested-action", "tinted", "tinted"], [b.style for b in buttons])

    def test_open_belongs_to_the_detail_page(self) -> None:
        app = entry(launchers=("thing.desktop",))
        self.assertIn("open", rowmodel.possible_actions(app))
        self.assertNotIn("open", [b.action for b in rowmodel.row_buttons(app, busy=False)[0]])
        detail, _ = rowmodel.row_buttons(app, busy=False, detail=True)
        self.assertEqual(["open", "reinstall", "remove"], [b.action for b in detail])
        self.assertEqual("suggested-action", detail[0].style)
        self.assertEqual("Open", detail[0].label)

    def test_tool_desktop_id(self) -> None:
        self.assertEqual("caramos-update-center.desktop", rowmodel.tool_desktop_id("update-center"))
        self.assertEqual("caramos-driver-check.desktop", rowmodel.tool_desktop_id("driver-check"))
        self.assertEqual("", rowmodel.tool_desktop_id("nothing"))


class ListTest(unittest.TestCase):
    def setUp(self) -> None:
        self.firefox = entry("deb:firefox", "Firefox", explanation="Trình duyệt web", packages=("firefox",),
                             user_installed=False, origin=Origin.PREINSTALLED, categories=("WebBrowser",))
        self.nginx = entry("deb:nginx", "nginx", explanation="Máy chủ web", packages=("nginx", "nginx-common"),
                           kind=Kind.SERVICE, section="background", units=("nginx.service",), disk_bytes=3 * MB)
        self.copyq = entry("deb:copyq", "CopyQ", origin=Origin.UPDATE_ADDED, tab=Tab.SYSTEM, section="session",
                           autostart=("copyq.desktop",))
        self.mystery = entry("deb:mystery", "Mystery", origin=Origin.UNKNOWN)
        self.all = [self.firefox, self.nginx, self.copyq, self.mystery]

    def ids(self, **kw) -> list[str]:
        args = dict(tab=Tab.YOURS, filter_key="all", query="", autostart_on=set(), running=set(), hidden=set())
        args.update(kw)
        return [e.id for e in rowmodel.filter_entries(self.all, **args)]

    def test_filters_and_query_fold(self) -> None:
        self.assertEqual(["deb:firefox"], self.ids(query="trinh duyet"))
        self.assertEqual(["deb:nginx"], self.ids(query="nginx-common"))
        self.assertEqual(["deb:nginx"], self.ids(query="  MAY CHU "))
        self.assertEqual(["deb:copyq"], self.ids(tab=Tab.SYSTEM))
        self.assertEqual(["deb:firefox", "deb:nginx", "deb:mystery"], self.ids())

    def test_preinstalled_filter_includes_update_added_and_not_unknown(self) -> None:
        both = dict(tab=Tab.YOURS)
        self.assertEqual(["deb:firefox"], self.ids(filter_key="preinstalled", **both))
        self.assertEqual(["deb:copyq"], self.ids(filter_key="preinstalled", tab=Tab.SYSTEM))
        self.assertEqual(["deb:nginx"], self.ids(filter_key="user-installed"))
        self.assertNotIn("deb:mystery", self.ids(filter_key="user-installed"))
        self.assertNotIn("deb:mystery", self.ids(filter_key="preinstalled"))

    def test_updates_autostart_running_and_hidden(self) -> None:
        self.nginx = self.all[1] = entry("deb:nginx", "nginx", update=NEW)
        self.assertEqual(["deb:nginx"], self.ids(filter_key="updates"))
        self.assertEqual(["deb:firefox"], self.ids(filter_key="autostart", autostart_on={"deb:firefox"}))
        self.assertEqual(["deb:mystery"], self.ids(filter_key="running", running={"deb:mystery"}))
        self.assertEqual(["deb:firefox", "deb:mystery"], self.ids(hidden={"deb:nginx"}))

    def test_running_now_leaves_out_the_system_s_services_and_session_parts(self) -> None:
        # Round 2: "Trình đăng nhập" (lightdm, Xorg in its service) and Cinnamon's helpers were on Running now.
        login = entry("deb:lightdm", "Login manager", kind=Kind.SERVICE, tab=Tab.SYSTEM, section="services")
        helper = entry("deb:csd", "Cinnamon settings", kind=Kind.SESSION, tab=Tab.SYSTEM, section="session")
        desktop = entry("deb:cinnamon", "Cinnamon", kind=Kind.SETTINGS, tab=Tab.SYSTEM, section="settings")
        nginx = entry("deb:nginx", "nginx", kind=Kind.SERVICE, tab=Tab.YOURS, section="background")
        found = rowmodel.filter_entries([login, helper, desktop, nginx, self.firefox], tab=Tab.YOURS,
                                        filter_key="running", query="", autostart_on=set(), hidden=set(),
                                        running={"deb:lightdm", "deb:csd", "deb:cinnamon", "deb:nginx", "deb:firefox"})
        self.assertEqual({"deb:cinnamon", "deb:nginx", "deb:firefox"}, {e.id for e in found})

    def test_quiet_services_hidden(self) -> None:
        def service(id: str, units: tuple[str, ...]) -> Entry:
            return entry(id, id, kind=Kind.SERVICE, tab=Tab.SYSTEM, section="services", units=units)
        idle, broken, enabled = service("deb:a", ("a.service",)), service("deb:b", ("b.service",)), service("deb:c", ("c.service",))
        mixed, unknown = service("deb:d", ("d1.service", "d2.service")), service("deb:e", ("e.service",))
        units = [unit("a.service"), unit("b.service", active="failed"), unit("c.service", file_state="enabled"),
                 unit("d1.service"), unit("d2.service", active="active")]
        quiet = rowmodel.quiet_service_ids([idle, broken, enabled, mixed, unknown, self.firefox, self.nginx], units)
        self.assertEqual({"deb:a"}, quiet)

    def test_sorts_and_hints(self) -> None:
        small = entry("deb:small", "Small", disk_bytes=MB, ram_bytes=None)
        big = entry("deb:big", "big", disk_bytes=210 * MB, ram_bytes=420 * MB)
        mid = entry("deb:mid", "Mid", disk_bytes=50 * MB, ram_bytes=10 * MB)
        items = [small, big, mid]
        self.assertEqual(["deb:big", "deb:mid", "deb:small"], [e.id for e in rowmodel.sort_entries(items, "name")])
        self.assertEqual(["deb:big", "deb:mid", "deb:small"], [e.id for e in rowmodel.sort_entries(items, "disk")])
        self.assertEqual(["deb:big", "deb:mid", "deb:small"], [e.id for e in rowmodel.sort_entries(items, "ram")])
        self.assertEqual("210 MB", rowmodel.sort_hint(big, "disk"))
        self.assertEqual("420 MB RAM", rowmodel.sort_hint(big, "ram"))
        self.assertEqual("", rowmodel.sort_hint(big, "name"))
        self.assertEqual("", rowmodel.sort_hint(small, "ram"))
        self.assertEqual("under 1 MB", rowmodel.sort_hint(entry(disk_bytes=10), "disk"))

    def test_name_sort_ignores_case_and_accents(self) -> None:
        names = [entry(f"deb:{n}", n) for n in ("zalo", "Ảnh", "banh")]
        self.assertEqual(["Ảnh", "banh", "zalo"], [e.name for e in rowmodel.sort_entries(names, "name")])

    def test_section_titles(self) -> None:
        self.assertEqual("Apps", rowmodel.section_title("windows"))
        self.assertEqual("Libraries and shared parts", rowmodel.section_title("libraries"))
        self.assertEqual("Websites", rowmodel.section_title("web"))
        self.assertEqual("odd", rowmodel.section_title("odd"))

    def test_row_sentence_adds_the_running_state(self) -> None:
        states = {"nginx.service": "active"}
        self.assertEqual("Máy chủ web. Running.", rowmodel.row_sentence(self.nginx, states))
        self.assertEqual("Máy chủ web. Failed.", rowmodel.row_sentence(self.nginx, {"nginx.service": "failed"}))
        self.assertEqual("Máy chủ web", rowmodel.row_sentence(self.nginx, {"nginx.service": "inactive"}))
        self.assertEqual("Trình duyệt web", rowmodel.row_sentence(self.firefox, {}))
        self.assertEqual("Running.", rowmodel.row_sentence(entry(units=("x.service",)), {"x.service": "active"}))

    def test_kind_sentences(self) -> None:
        self.assertTrue(rowmodel.kind_sentence(self.nginx).startswith("This service runs in the background"))
        self.assertIn("Terminal", rowmodel.kind_sentence(entry(kind=Kind.COMMAND)))
        self.assertTrue(rowmodel.kind_sentence(entry(kind=Kind.SESSION)))
        self.assertEqual("", rowmodel.kind_sentence(self.firefox))


class SentenceTest(unittest.TestCase):
    def test_unit_status(self) -> None:
        self.assertEqual(("Running", "success"), rowmodel.unit_status("active"))
        self.assertEqual(("Running", "success"), rowmodel.unit_status("reloading"))
        self.assertEqual(("Stopped", "dim-label"), rowmodel.unit_status("inactive"))
        self.assertEqual(("Stopped", "dim-label"), rowmodel.unit_status(""))
        self.assertEqual(("Failed", "error"), rowmodel.unit_status("failed"))

    def test_failure_and_lock_sentences(self) -> None:
        self.assertIn("memory", rowmodel.failure_sentence("oom-kill"))
        for result in ("exit-code", "signal", "core-dump", "timeout", "start-limit-hit", "watchdog", "resources"):
            self.assertNotEqual("See the logs for the reason.", rowmodel.failure_sentence(result), result)
        self.assertEqual("See the logs for the reason.", rowmodel.failure_sentence("success"))
        self.assertEqual("See the logs for the reason.", rowmodel.failure_sentence(""))
        for reason in sorted(protected.REASONS):
            self.assertTrue(rowmodel.lock_sentence(reason), reason)
        self.assertTrue(rowmodel.lock_sentence("something-new"))

    def test_service_warning_for_firewall_and_veyon(self) -> None:
        ufw = entry("deb:ufw", "Firewall", warning="firewall")
        veyon = entry("deb:veyon", "Veyon", warning="veyon")
        self.assertEqual("This computer would have no firewall.", rowmodel.service_warning(ufw, "stop"))
        self.assertEqual("This computer would have no firewall.", rowmodel.service_warning(ufw, "disable"))
        self.assertEqual("", rowmodel.service_warning(ufw, "start"))
        self.assertEqual("The teacher's computer would no longer see this computer.",
                         rowmodel.service_warning(veyon, "stop"))
        self.assertEqual("", rowmodel.service_warning(entry(), "stop"))

    def test_service_warning_for_the_other_kinds(self) -> None:
        # Printing, Bluetooth, modems, discovery and (final review F9) earlyoom, gnome-keyring and light-locker.
        self.assertEqual({"firewall", "veyon", *NEW_WARNINGS}, protected.WARNINGS)
        for kind, sentence in NEW_WARNINGS.items():
            warned = entry(f"deb:{kind}", kind, warning=kind)
            self.assertEqual(sentence, rowmodel.service_warning(warned, "stop"), kind)
            self.assertEqual(sentence, rowmodel.service_warning(warned, "disable"), kind)
            self.assertEqual("", rowmodel.service_warning(warned, "start"), kind)

    def test_the_kernel_updates_lock_has_a_sentence(self) -> None:
        self.assertEqual("The computer gets new Linux kernels through it.", rowmodel.lock_sentence("kernel-updates"))


class FactsTest(unittest.TestCase):
    def facts(self, e: Entry, last_update=None) -> dict[str, str]:
        return dict(rowmodel.detail_facts(e, last_update=last_update, now=NOW))

    def test_facts_sources(self) -> None:
        distro = entry(installed_on="2026-12-04", user_installed=True)
        self.assertEqual("You installed it from the Ubuntu software archive on 4/12/2026.", self.facts(distro)["Source"])
        self.assertEqual("On this computer.", self.facts(entry(origin=Origin.UNKNOWN))["Source"])
        self.assertEqual("Added by a CaramOS update.",
                         self.facts(entry(origin=Origin.UPDATE_ADDED, installed_on="2026-11-01"))["Source"])
        self.assertEqual("Comes with CaramOS.",
                         self.facts(entry(origin=Origin.PREINSTALLED, installed_on="2026-11-01"))["Source"])

    def test_every_source_has_a_dated_and_an_undated_sentence(self) -> None:
        for origin in (Origin.CATALOG, Origin.FLATHUB, Origin.DISTRO, Origin.CARAMOS_REPO, Origin.OTHER_REPO,
                       Origin.APPIMAGE, Origin.WEBSITE):
            dated = self.facts(entry(origin=origin, installed_on="2026-01-09", repo_label="Docker"))["Source"]
            undated = self.facts(entry(origin=origin, repo_label="Docker"))["Source"]
            self.assertIn("9/1/2026", dated, origin)
            self.assertNotIn("2026", undated, origin)
            self.assertTrue(undated.endswith("."), origin)
        self.assertIn("Docker", self.facts(entry(origin=Origin.OTHER_REPO, repo_label="Docker"))["Source"])

    def test_bad_date_is_dropped(self) -> None:
        self.assertNotIn("20", self.facts(entry(installed_on="junk"))["Source"])

    def test_version_size_ram_and_last_update(self) -> None:
        e = entry(version="1:133.0+linuxmint1-1", disk_bytes=3 * MB, ram_bytes=12 * MB)
        facts = self.facts(e)
        self.assertEqual("133.0", facts["Version"])
        self.assertEqual("About 3 MB.", facts["Disk space"])
        self.assertEqual("Using about 12 MB RAM.", facts["RAM"])
        self.assertEqual("Not updated yet.", facts["Last updated"])
        self.assertEqual("Yesterday", self.facts(e, datetime(2026, 12, 4, 8, 0))["Last updated"])
        bare = self.facts(entry())
        self.assertNotIn("Version", bare)
        self.assertNotIn("RAM", bare)
        self.assertNotIn("Disk space", bare)

    def test_flatpak_size_fact_mentions_shared_parts(self) -> None:
        flat = entry("flatpak:org.kde.krita", "Krita", origin=Origin.FLATHUB, packages=(), flatpak_id="org.kde.krita",
                     disk_bytes=210 * MB)
        self.assertEqual("About 210 MB. Shared parts used by several apps are counted separately.",
                         self.facts(flat)["Disk space"])
        self.assertNotIn("Shared parts", self.facts(entry(disk_bytes=MB))["Disk space"])


def lib(name: str, section: str) -> Package:
    return Package(name, name, "1", "amd64", 1, False, "optional", section, "")


class RemovalRequestTest(unittest.TestCase):
    def test_shared_libraries_stay_out_of_the_request(self) -> None:
        packages = {"cups": lib("cups", "net"), "cups-bsd": lib("cups-bsd", "utils"),
                    "cups-core": lib("cups-core", "admin"), "libcups2t64": lib("libcups2t64", "libs"),
                    "libcupsimage2t64": lib("libcupsimage2t64", "universe/libs"),
                    "libold": lib("libold", "oldlibs"), "libmulti": lib("libmulti", "multiverse/oldlibs")}
        self.assertEqual(["cups", "cups-bsd", "cups-core"],
                         rowmodel.removal_request(list(packages), packages))

    def test_an_all_library_entry_asks_for_all_of_them(self) -> None:
        packages = {"liba": lib("liba", "libs"), "libb": lib("libb", "universe/oldlibs")}
        self.assertEqual(["liba", "libb"], rowmodel.removal_request(("liba", "libb"), packages))

    def test_a_package_missing_from_the_database_stays(self) -> None:
        packages = {"libx": lib("libx", "libs")}
        self.assertEqual(["ghost"], rowmodel.removal_request(("ghost", "libx"), packages))

    def test_entry_removal_plan_sends_apt_the_request_without_libraries(self) -> None:
        packages = {"cups": lib("cups", "net"), "libcups2t64": lib("libcups2t64", "libs")}
        seen: list[list[str]] = []

        def run(args: list[str]) -> str:
            self.assertEqual(protected.APT_SIM, args[:len(protected.APT_SIM)])
            seen.append(args[len(protected.APT_SIM):])
            return "Reading package lists...\nRemv cups [1]\n" if seen[-1] != ["autoremove"] else \
                "Reading package lists...\n"

        found = rowmodel.entry_removal_plan(
            entry("deb:cups", "Printing", packages=("cups", "libcups2t64")), "", fake=False,
            rules_file=Path(__file__).resolve().parent.parent / "usr/share/caramos-app-center/protected.json",
            running_kernel="6.14.0-37-generic", read_packages=lambda: packages, run=run)
        self.assertEqual(("cups",), found.requested)
        self.assertEqual("", found.error)
        self.assertIn(["remove", "--", "cups"], seen)
        self.assertNotIn("libcups2t64", " ".join(" ".join(a) for a in seen))


    def test_a_catalog_removal_warns_only_about_what_it_removes(self) -> None:
        # The catalog's own removal (a recipe) leaves the orphans, so their warnings go too (final review F8).
        packages = {"printer-app": lib("printer-app", "net"), "cups": lib("cups", "net"),
                    "avahi-daemon": lib("avahi-daemon", "net")}

        def run(args: list[str]) -> str:
            tail = args[len(protected.APT_SIM):]
            if tail == ["autoremove"]:
                return "Reading package lists...\n"
            orphans = "Remv avahi-daemon [1]\n" if "--autoremove" in tail else ""
            return "Reading package lists...\nRemv printer-app [1]\nRemv cups [1]\n" + orphans

        def plan_for(method: str) -> RemovalPlan:
            return rowmodel.entry_removal_plan(
                entry("deb:printer-app", "Printer app", packages=("printer-app",)), method, fake=False,
                rules_file=Path(__file__).resolve().parent.parent / "usr/share/caramos-app-center/protected.json",
                running_kernel="6.14.0-37-generic", read_packages=lambda: packages, run=run)

        self.assertEqual(("discovery", "printing"), plan_for("").warnings)
        recipe = plan_for("recipe")
        self.assertEqual(((), ("printing",)), (recipe.orphans, recipe.warnings))


class RealRunnerShapeTest(unittest.TestCase):
    def test_entry_removal_plan_with_the_real_runner_shape_ends_in_needed(self) -> None:
        # apt exits 100: dependency lines on stdout, `E:` on stderr; the plain run and autoremove are told apart.
        import subprocess
        from unittest import mock

        def fake_subprocess(args, **kwargs):
            if "autoremove" in args and "remove" not in args:
                return subprocess.CompletedProcess(args, 0, "Reading package lists...\n", "")
            return subprocess.CompletedProcess(
                args, 100, "Reading package lists...\nThe following packages have unmet dependencies:\n"
                " libgtk-3-0t64 : Depends: libcups2t64 but it is not going to be installed\n",
                "E: Error, pkgProblemResolver::Resolve generated breaks, this may be caused by held packages.\n")

        with mock.patch.object(protected.subprocess, "run", side_effect=fake_subprocess):
            found = rowmodel.entry_removal_plan(
                entry("deb:cups", "Printing", packages=("cups",)), "", fake=False,
                rules_file=Path(__file__).resolve().parent.parent / "usr/share/caramos-app-center/protected.json",
                running_kernel="6.14.0-37-generic", read_packages=lambda: {"cups": lib("cups", "net")})
        self.assertEqual(("needed", ("libgtk-3-0t64 : Depends: libcups2t64 but it is not going to be installed",)),
                         (found.error, found.blockers))


class DialogTest(unittest.TestCase):
    def setUp(self) -> None:
        self.nginx = entry("deb:nginx", "nginx", kind=Kind.SERVICE, section="background", ram_bytes=12 * MB,
                           packages=("nginx", "nginx-common"), units=("nginx.service",))

    def dialog(self, e=None, p=None, entries=(), **kw):
        """The dialog over these entries (the removed one among them), with the owners the window passes."""

        e = e or self.nginx
        everything = list(entries) or [e]
        return rowmodel.removal_dialog(e, p or plan(), everything, rowmodel.package_owners(e, everything), **kw)

    def test_removal_dialog_normal(self) -> None:
        dialog = self.dialog()
        self.assertTrue(dialog.allowed)
        self.assertEqual("Remove nginx?", dialog.heading)
        body = "\n".join(dialog.body)
        self.assertIn("nginx is running and will stop", body)
        self.assertIn("Also removed: 1 part that only nginx uses.", dialog.body)
        self.assertNotIn("nginx-common", body)
        self.assertIn("The app's settings for the whole computer", body)
        self.assertNotIn("/etc", body)   # technical words only under Details (DESIGN.md)
        self.assertIn("nginx, nginx-common", dialog.details)

    def test_running_comes_from_unit_states_when_given(self) -> None:
        stopped = self.dialog(unit_states={"nginx.service": "inactive"})
        self.assertNotIn("running", "\n".join(stopped.body))
        running = self.dialog(unit_states={"nginx.service": "active"})
        self.assertIn("is running and will stop", "\n".join(running.body))

    def test_extras_use_friendly_names_and_split_orphans_from_dependents(self) -> None:
        tool = entry("deb:nginx-tool", "Nginx Tool", packages=("nginx-tool",))
        foo = entry("deb:libfoo1", "Foo", kind=Kind.LIBRARY, packages=("libfoo1",))
        p = plan(removed=("nginx", "nginx-common", "nginx-tool"), orphans=("libfoo1",))
        dialog = self.dialog(p=p, entries=[self.nginx, tool, foo])
        self.assertIn("Also removed: Nginx Tool, which cannot work without nginx.", dialog.body)
        # The orphan and the entry's own other package are counted, not named (final review F4).
        self.assertIn("Also removed: 2 parts that only nginx uses.", dialog.body)
        body = "\n".join(dialog.body)
        for name in ("nginx-tool", "nginx-common", "libfoo1", "Foo"):
            self.assertNotIn(name, body)
        self.assertEqual("Packages: libfoo1, nginx, nginx-common, nginx-tool", dialog.details)

    def test_the_parts_only_the_entry_uses_are_a_count(self) -> None:
        # Final review F4: package names only in Details (spec 7.6, 7.7), however many there are.
        many = tuple(f"office-{n}" for n in range(9))
        suite = entry("deb:office", "Office", packages=("office",) + many)
        dialog = self.dialog(suite, plan(("office",), ("office",) + many))
        self.assertIn("Also removed: 9 parts that only Office uses.", dialog.body)
        self.assertNotIn("office-", "\n".join(dialog.body))
        self.assertIn("office-8", dialog.details)
        cups = entry("deb:cups", "Printing", packages=("cups", "cups-bsd"))
        self.assertIn("Also removed: 1 part that only Printing uses.",
                      self.dialog(cups, plan(("cups", "cups-bsd"), ("cups", "cups-bsd"))).body)
        orphan = self.dialog(cups, plan(("cups", "cups-bsd"), ("cups", "cups-bsd"), orphans=("libcupsfilters2",)))
        self.assertIn("Also removed: 2 parts that only Printing uses.", orphan.body)

    def test_long_lists_are_cut(self) -> None:
        apps = [entry(f"deb:app{n}", f"App {n}", packages=(f"app{n}",)) for n in range(6)]
        lib = entry("deb:libthing", "Thing library", kind=Kind.LIBRARY, packages=("libthing",))
        p = plan(("libthing",), ("libthing", *(a.packages[0] for a in apps)))
        body = "\n".join(self.dialog(lib, p, [lib, *apps]).body)
        self.assertIn("Also removed: App 0, App 1, App 2, App 3 and 2 more, which cannot work without Thing library.",
                      body)
        self.assertNotIn("App 5", body)

    def test_a_partial_entry_is_part_of_it_and_a_whole_one_keeps_its_name(self) -> None:
        # Final review F3: removing Printing takes bluez-cups, one of Bluetooth's packages, and Bluetooth stays.
        printing = entry("deb:cups", "Printing", packages=("cups", "cups-daemon"), warning="printing")
        bluetooth = entry("deb:bluez", "Bluetooth", packages=("bluetooth", "bluez", "bluez-cups", "bluez-obexd"))
        scanner = entry("deb:printer-tool", "Printer tool", packages=("printer-tool", "printer-tool-data"))
        entries = [printing, bluetooth, scanner]
        partial = self.dialog(printing, plan(("cups", "cups-daemon"), ("bluez-cups", "cups", "cups-daemon")), entries)
        self.assertIn("Also removed: part of Bluetooth, which cannot work without Printing.", partial.body)
        self.assertNotIn("Also removed: Bluetooth", "\n".join(partial.body))
        whole = self.dialog(printing, plan(("cups", "cups-daemon"),
                                           ("cups", "cups-daemon", "printer-tool", "printer-tool-data")), entries)
        self.assertIn("Also removed: Printer tool, which cannot work without Printing.", whole.body)
        both = self.dialog(printing, plan(("cups",), ("bluez-cups", "cups", "cups-daemon", "printer-tool",
                                                      "printer-tool-data")), entries)
        self.assertIn("Also removed: part of Bluetooth, Printer tool, which cannot work without Printing.", both.body)

    def test_dependents_of_no_entry_are_counted(self) -> None:
        printing = entry("deb:cups", "Printing", packages=("cups",))
        bluetooth = entry("deb:bluez", "Bluetooth", packages=("bluez", "bluez-cups"))
        two = self.dialog(printing, plan(("cups",), ("cups", "libfoo1", "libbar2")), [printing])
        self.assertIn("Also removed: 2 other parts, which cannot work without Printing.", two.body)
        one = self.dialog(printing, plan(("cups",), ("bluez-cups", "cups", "libfoo1")), [printing, bluetooth])
        self.assertIn("Also removed: part of Bluetooth, 1 other part, which cannot work without Printing.", one.body)
        self.assertIn("libfoo1", one.details)

    def test_nothing_extra_means_no_extra_line(self) -> None:
        solo = entry("deb:git", "git", packages=("git",))
        body = "\n".join(self.dialog(solo, plan(("git",), ("git",))).body)
        self.assertNotIn("Also removed", body)

    def test_removal_dialog_update_added_note(self) -> None:
        copyq = entry("deb:copyq", "CopyQ", origin=Origin.UPDATE_ADDED, packages=("copyq",))
        body = self.dialog(copyq, plan(("copyq",), ("copyq",))).body
        self.assertIn("CopyQ was added by a CaramOS update. A later update may install it again.", body)

    def test_removal_dialog_last_browser(self) -> None:
        firefox = entry("deb:firefox", "Firefox", packages=("firefox",), categories=("Network", "WebBrowser"))
        chrome = entry("deb:chrome", "Chrome", packages=("chrome",), categories=("WebBrowser",))
        p = plan(("firefox",), ("firefox",))
        alone = self.dialog(firefox, p, [firefox, self.nginx]).body
        self.assertIn("This computer would have no web browser left.", alone)
        both = self.dialog(firefox, p, [firefox, chrome]).body
        self.assertNotIn("This computer would have no web browser left.", both)
        also_going = self.dialog(firefox, plan(("firefox",), ("firefox", "chrome")), [firefox, chrome]).body
        self.assertIn("This computer would have no web browser left.", also_going)

    def test_removal_dialog_last_office_suite(self) -> None:
        writer = entry("deb:libreoffice", "LibreOffice", packages=("libreoffice",), categories=("WordProcessor",))
        body = self.dialog(writer, plan(("libreoffice",), ("libreoffice",)), [writer]).body
        self.assertIn("This computer would have no office suite left.", body)

    def test_removal_dialog_locked_refusal(self) -> None:
        mail = entry("deb:thunderbird", "Thunderbird", packages=("thunderbird",))
        cinnamon = entry("deb:cinnamon", "Cinnamon", packages=("cinnamon",), lock="session")
        p = plan(("thunderbird",), ("thunderbird", "cinnamon"), locked=(("cinnamon", "session"),))
        dialog = self.dialog(mail, p, [mail, cinnamon])
        self.assertFalse(dialog.allowed)
        self.assertEqual("Thunderbird cannot be removed", dialog.heading)
        self.assertEqual(["Removing Thunderbird would also remove Cinnamon, which CaramOS needs to run. "
                          "The App Center removes nothing, and the computer stays as it is."], dialog.body)
        self.assertIn("cinnamon", dialog.details)
        self.assertIn(rowmodel.lock_sentence("session"), dialog.details)

    def test_the_locked_refusal_names_a_partial_entry_as_part_of_it(self) -> None:
        # Final review F3: the refusal's list follows the same rule.
        app = entry("deb:sound-app", "Sound app", packages=("sound-app",))
        sound = entry("deb:pipewire", "Sound", packages=("pipewire", "pipewire-pulse", "pipewire-bin"), lock="session")
        p = plan(("sound-app",), ("sound-app", "pipewire-pulse"), locked=(("pipewire-pulse", "session"),
                                                                          ("libspa-0.2-modules", "session")))
        dialog = self.dialog(app, p, [app, sound])
        self.assertEqual(["Removing Sound app would also remove part of Sound, 1 other part, which CaramOS needs to "
                          "run. The App Center removes nothing, and the computer stays as it is."], dialog.body)
        self.assertIn("pipewire-pulse: ", dialog.details)
        self.assertIn("libspa-0.2-modules: ", dialog.details)

    def test_removal_dialog_simulation_failed(self) -> None:
        for error in ("simulation-failed", "changed", "locked"):
            dialog = self.dialog(p=plan(removed=(), error=error))
            self.assertFalse(dialog.allowed, error)
            self.assertEqual(["The App Center cannot tell yet what removing nginx would take with it, so it removes "
                              "nothing. Try again later."], dialog.body)

    def test_removal_dialog_needed(self) -> None:
        blockers = ("libgtk-3-0t64 : Depends: libcups2t64 (>= 2.3~b6) but it is not going to be installed",
                    "yelp : Depends: libwebkit2gtk-4.1-0 (>= 2.5.3) but it is not going to be installed")
        dialog = self.dialog(p=RemovalPlan(("nginx",), (), (), (), "needed", blockers))
        self.assertFalse(dialog.allowed)
        self.assertEqual("nginx cannot be removed", dialog.heading)
        self.assertEqual(["Other parts of the computer need nginx, so the App Center removes nothing. "
                          "The computer stays as it is."], dialog.body)
        self.assertEqual("\n".join(blockers), dialog.details)

    def test_firewall_entry_warns_in_the_dialog(self) -> None:
        ufw = entry("deb:ufw", "Firewall", packages=("ufw",), warning="firewall")
        self.assertIn("This computer would have no firewall.", self.dialog(ufw, plan(("ufw",), ("ufw",))).body)

    def test_the_other_warnings_show_in_the_dialog_too(self) -> None:
        for kind, sentence in NEW_WARNINGS.items():
            warned = entry(f"deb:{kind}", kind, packages=(kind,), warning=kind)
            self.assertIn(sentence, self.dialog(warned, plan((kind,), (kind,))).body, kind)

    def test_what_goes_along_warns_too_and_each_sentence_once(self) -> None:
        # Final review F8: removing an entry that takes cups along (plan.warnings) warns about printing, though the
        # entry itself has no warning; the entry's own warning and the plan's say each sentence once.
        app = entry("deb:printer-app", "Printer app", packages=("printer-app",))
        takes_cups = replace(plan(("printer-app",), ("cups", "printer-app")), warnings=("printing",))
        body = self.dialog(app, takes_cups).body
        self.assertIn("This computer could no longer print.", body)
        cups = entry("deb:cups", "Printing", packages=("cups",), warning="printing")
        both = replace(plan(("cups",), ("cups", "bluez-cups")), warnings=("printing", "bluetooth", "printing"))
        body = self.dialog(cups, both).body
        self.assertEqual(1, body.count("This computer could no longer print."))
        self.assertIn("This computer could no longer use Bluetooth.", body)

    def test_flatpak_and_appimage_details(self) -> None:
        flat = entry("flatpak:org.kde.krita", "Krita", packages=(), flatpak_id="org.kde.krita")
        dialog = self.dialog(flat, plan((), ()))
        self.assertIn("org.kde.krita", dialog.details)
        self.assertIn("home folder", "\n".join(dialog.body))
        self.assertNotIn("/etc", "\n".join(dialog.body))

    def test_an_appimage_dialog_names_the_launchers_it_deletes(self) -> None:
        # Review Minor 11: removing an AppImage of the home folder deletes its launchers in ~/.local/share/applications
        # too (useractions.remove_user_appimage), so its dialog names them; the window passes the ones that are there.
        image = entry("appimage:/home/an/Apps/Foo.AppImage", "Foo", packages=(), origin=Origin.APPIMAGE,
                      appimage="/home/an/Apps/Foo.AppImage", launchers=("foo.desktop", "foo-tool.desktop"))
        mine = "/home/an/.local/share/applications/foo.desktop"
        other = "/home/an/.local/share/applications/foo-tool.desktop"
        self.assertEqual(f"AppImage file: /home/an/Apps/Foo.AppImage\nMenu launcher: {mine}",
                         self.dialog(image, plan((), ()), launchers=(mine,)).details)
        self.assertEqual(f"AppImage file: /home/an/Apps/Foo.AppImage\nMenu launchers: {mine}, {other}",
                         self.dialog(image, plan((), ()), launchers=(mine, other)).details)
        self.assertEqual("AppImage file: /home/an/Apps/Foo.AppImage", self.dialog(image, plan((), ())).details)


if __name__ == "__main__":
    unittest.main()


def _view(apps=(), system=(), excluded=(), caramos=False, age=1.0):
    from caramos_app_center import updates

    return updates.UpdatesView(list(apps), list(system), 5_000_000, list(excluded), caramos, "2026-12-05T09:12:00+07:00",
                               age)


FIREFOX = entry("deb:firefox", "Firefox", packages=("firefox", "firefox-locale-vi"))
FIREFOX_ROW = (FIREFOX, UpdateInfo("146.0", "147.0", 71_000_000, "apt", ("firefox", "firefox-locale-vi")))
ZALO = entry("catalog:zalo-full", "Zalo", packages=(), appimage="/opt/zalo/Zalo.AppImage")
ZALO_ROW = (ZALO, UpdateInfo("26.10.11", "26.11.20", 0, "zalo"))
KRITA_SYSTEM = entry("flatpak:org.kde.krita", "Krita", packages=(), flatpak_id="org.kde.krita",
                     flatpak_installation="system")
KRITA_SYSTEM_ROW = (KRITA_SYSTEM, UpdateInfo("5.2", "5.3", 0, "flatpak"))
GIMP_USER = entry("flatpak:org.gimp.GIMP", "GIMP", packages=(), flatpak_id="org.gimp.GIMP",
                  flatpak_installation="user")
GIMP_USER_ROW = (GIMP_USER, UpdateInfo("2.10", "3.0", 0, "flatpak"))
NGINX_ROW_ENTRY = entry("deb:nginx", "nginx", packages=("nginx", "nginx-common"))
NGINX_ROW_INFO = UpdateInfo("1.24", "1.26", 0, "apt", ("nginx", "nginx-common"))
SYSTEM_PARTS = [("libc6", "2.39-1", "2.39-2"), ("libcurl4t64", "8.5-1", "8.5-2")]


class UpdatesStepsTest(unittest.TestCase):
    def test_updates_steps_one_batch_with_apt_flatpak_zalo(self) -> None:
        view = _view([FIREFOX_ROW, ZALO_ROW, KRITA_SYSTEM_ROW], SYSTEM_PARTS)
        self.assertEqual([("batch", ["pkg-upgrade=firefox", "pkg-upgrade=firefox-locale-vi",
                                     "recipe-reinstall=zalo-full", "flathub-update=org.kde.krita",
                                     "pkg-upgrade=libc6", "pkg-upgrade=libcurl4t64"])],
                         rowmodel.updates_steps(view))

    def test_updates_steps_skip_excluded_and_update_center(self) -> None:
        # The kernel, the driver and the Update Center's packages are in no row and not in the system part: the
        # grouping (updates.apt_updates) leaves them out, so the batch never carries a package the helper refuses.
        from caramos_app_center import updates
        from caramos_app_center.aptview import AptView
        from caramos_app_center.protected import load_protected

        rules = load_protected(Path(__file__).parents[1] / "usr/share/caramos-app-center/protected.json")
        views = {name: AptView("1.0-1", "2.0-1", "distro", 1000, name == "held-pkg", "")
                 for name in ("firefox", "linux-image-6.8.0-99-generic", "nvidia-driver-580", "held-pkg", "libc6",
                              "caramos-ota")}
        apt = updates.apt_updates(views, rules)
        self.assertTrue(apt.excluded and apt.update_center)
        grouped = updates.group_updates([FIREFOX], apt, {}, None, checked_at="t", apt_lists_age_hours=1.0)
        (_verb, items), = rowmodel.updates_steps(grouped)
        self.assertEqual(["pkg-upgrade=firefox", "pkg-upgrade=libc6"], items)

    def test_skip_leaves_out_what_the_helper_already_refused(self) -> None:
        view = _view([FIREFOX_ROW], SYSTEM_PARTS)
        (_verb, items), = rowmodel.updates_steps(view, skip={"firefox", "libc6"})
        self.assertEqual(["pkg-upgrade=firefox-locale-vi", "pkg-upgrade=libcurl4t64"], items)

    def test_no_step_at_all_when_nothing_is_left(self) -> None:
        self.assertEqual([], rowmodel.updates_steps(None))
        self.assertEqual([], rowmodel.updates_steps(_view()))
        self.assertEqual([], rowmodel.updates_steps(_view(caramos=True)))   # the CaramOS row has no helper step
        self.assertEqual([], rowmodel.updates_steps(_view([FIREFOX_ROW]), skip={"firefox", "firefox-locale-vi"}))

    def test_only_limits_the_step_to_one_entry_without_the_system_part(self) -> None:
        view = _view([FIREFOX_ROW, ZALO_ROW, KRITA_SYSTEM_ROW], SYSTEM_PARTS)
        self.assertEqual([("batch", ["recipe-reinstall=zalo-full"])], rowmodel.updates_steps(view, only=ZALO))
        self.assertEqual([("batch", ["flathub-update=org.kde.krita"])], rowmodel.updates_steps(view, only=KRITA_SYSTEM))
        self.assertEqual([("batch", ["pkg-upgrade=firefox", "pkg-upgrade=firefox-locale-vi"])],
                         rowmodel.updates_steps(view, only=FIREFOX))
        self.assertEqual([], rowmodel.updates_steps(view, only=entry("deb:gone", "Gone")))

    def test_user_flatpaks_are_not_the_helpers(self) -> None:
        view = _view([FIREFOX_ROW, GIMP_USER_ROW, KRITA_SYSTEM_ROW])
        (_verb, items), = rowmodel.updates_steps(view)
        self.assertNotIn("flathub-update=org.gimp.GIMP", items)
        self.assertEqual([], rowmodel.updates_steps(view, only=GIMP_USER))
        self.assertEqual(["org.gimp.GIMP"], rowmodel.user_flatpak_ids(view))
        self.assertEqual(["org.gimp.GIMP"], rowmodel.user_flatpak_ids(view, only=GIMP_USER))
        self.assertEqual([], rowmodel.user_flatpak_ids(view, only=KRITA_SYSTEM))
        self.assertEqual([], rowmodel.user_flatpak_ids(None))

    def test_a_package_two_rows_share_is_sent_once(self) -> None:
        other = entry("deb:firefox-esr", "Firefox ESR", packages=("firefox",))
        view = _view([FIREFOX_ROW, (other, UpdateInfo("1", "2", 0, "apt", ("firefox",)))])
        (_verb, items), = rowmodel.updates_steps(view)
        self.assertEqual(1, items.count("pkg-upgrade=firefox"))

    def test_entry_steps_and_updates_steps_send_the_same_packages(self) -> None:
        # Ruling R65(a): the Installed list, the entry page and the Updates page share entry_upgrade_packages.
        from caramos_app_center import updates

        view = _view([FIREFOX_ROW, ZALO_ROW, KRITA_SYSTEM_ROW, (NGINX_ROW_ENTRY, NGINX_ROW_INFO)], SYSTEM_PARTS)
        apt = updates.upgrade_packages(view)
        for row_entry, info in view.apps:
            with self.subTest(entry=row_entry.name):
                shown = replace(row_entry, update=info)
                wanted = rowmodel.entry_steps(shown, "update", apt_updates=apt, plan=None)
                (_verb, items), = rowmodel.updates_steps(view, only=row_entry)
                converted = [f"{verb}={value}" for verb, values in wanted for value in values]
                self.assertEqual(converted, items)

    def test_every_value_is_one_the_helper_accepts(self) -> None:
        from caramos_app_center import helper_actions

        self.assertEqual(helper_actions.MAX_PACKAGES, rowmodel.MAX_BATCH)
        for name in ("libc6", "libstdc++6", "libc6:i386", "x", "-bad", "Bad Name", "a;b", "", "name:", "n:ARCH"):
            self.assertEqual(helper_actions.is_package_name(name), rowmodel._is_package_name(name), name)
        odd = entry("deb:odd", "Odd", packages=("good", "bad name", "-dash"))
        view = _view([(odd, UpdateInfo("1", "2", 0, "apt", ("good", "bad name", "-dash"))),
                      (entry("flatpak:x", "X", packages=(), flatpak_id="not a flathub id",
                             flatpak_installation="system"), UpdateInfo("1", "2", 0, "flatpak"))],
                     [("bad;part", "1", "2"), ("fine", "1", "2")])
        steps = rowmodel.updates_steps(view)
        (_verb, items), = steps
        self.assertEqual(["pkg-upgrade=good", "pkg-upgrade=fine"], items)
        helper_actions.batch_groups(helper_actions.batch_items(items))   # raises UsageError on a refused value

    def test_a_list_longer_than_a_batch_takes_is_cut(self) -> None:
        many = [(f"pkg{n}", "1", "2") for n in range(rowmodel.MAX_BATCH + 5)]
        steps = rowmodel.updates_steps(_view(system=many))
        self.assertEqual([rowmodel.MAX_BATCH, 5], [len(items) for _verb, items in steps])
        self.assertTrue(all(verb == "batch" for verb, _items in steps))

    def test_system_steps_send_only_listed_parts(self) -> None:
        view = _view(system=SYSTEM_PARTS)
        self.assertEqual([("batch", ["pkg-upgrade=libc6"])], rowmodel.system_steps(view, ["libc6", "bash", "libc6"]))
        self.assertEqual([], rowmodel.system_steps(view, ["bash"]))
        self.assertEqual([], rowmodel.system_steps(view, ["libc6"], skip={"libc6"}))
        self.assertEqual([], rowmodel.system_steps(None, ["libc6"]))


class UpdatesModeAfterTest(unittest.TestCase):
    """Which scan follows a job (R1): "network" after a job that worked and that put a Flatpak app in place, so the
    answer kept from the last Flatpak check does not keep showing its row."""

    def mode(self, steps, *, ok=True, removal=False, catalog=()) -> str:
        return rowmodel.updates_mode_after(steps, ok=ok, removal=removal, flatpak_catalog_ids=catalog)

    def test_a_system_flatpak_update_or_reinstall_alone(self) -> None:
        for action, verb in (("update", "flathub-update"), ("reinstall", "flathub-reinstall")):
            with self.subTest(action):
                steps = rowmodel.entry_steps(replace(KRITA_SYSTEM, update=KRITA_SYSTEM_ROW[1]), action,
                                             apt_updates={}, plan=None)
                self.assertEqual([(verb, ["org.kde.krita"])], steps)
                self.assertEqual("network", self.mode(steps))

    def test_update_all_batches_with_a_flathub_item(self) -> None:
        steps = rowmodel.updates_steps(_view([FIREFOX_ROW, KRITA_SYSTEM_ROW], SYSTEM_PARTS))
        self.assertEqual("batch", steps[0][0])
        self.assertEqual("network", self.mode(steps))

    def test_a_batch_of_packages_and_zalo_only_stays_local(self) -> None:
        steps = rowmodel.updates_steps(_view([FIREFOX_ROW, ZALO_ROW], SYSTEM_PARTS))
        self.assertEqual("local", self.mode(steps))
        self.assertEqual("local", self.mode([("pkg-upgrade", ["firefox"])]))

    def test_this_accounts_own_flatpak(self) -> None:
        steps = [("flatpak-user", ["org.gimp.GIMP"])]   # the second part of the Updates page's job
        self.assertEqual("network", self.mode(steps))
        self.assertEqual("user-flatpak", rowmodel.entry_steps(GIMP_USER, "update", apt_updates={}, plan=None))
        self.assertEqual("network", self.mode([("user-flatpak", ["org.gimp.GIMP"])]))

    def test_a_catalog_app_that_installs_from_flathub(self) -> None:
        self.assertEqual("network", self.mode([("install", ["onlyoffice"])], catalog={"onlyoffice"}))
        self.assertEqual("local", self.mode([("install", ["zalo-full"])], catalog={"onlyoffice"}))
        self.assertEqual("network", self.mode([("batch", ["pkg-install=git", "install=onlyoffice"])],
                                              catalog={"onlyoffice"}))
        self.assertEqual("network", self.mode([("batch", ["pkg-install=git", "flathub-install=org.x.App"])]))

    def test_a_removal_a_failure_and_a_cancel_stay_local(self) -> None:
        remove = rowmodel.entry_steps(KRITA_SYSTEM, "remove", apt_updates={}, plan=None)
        self.assertEqual([("flathub-remove", ["org.kde.krita"])], remove)
        self.assertEqual("local", self.mode(remove))
        self.assertEqual("local", self.mode([("user-flatpak", ["org.gimp.GIMP"])], removal=True))
        self.assertEqual("local", self.mode([("flathub-update", ["org.kde.krita"])], ok=False))


class OneRowPerCatalogAppTest(unittest.TestCase):
    """A catalog app's one entry (owner 14/12) acts on the copy it holds: a twin's copy as any Flatpak or package, the
    catalog's own way as the catalog removes it, and both copies when the app is installed twice."""

    def test_the_method_is_the_catalogs_only_for_its_own_way(self) -> None:
        from caramos_app_center.catalog import load_catalog

        catalog = load_catalog(Path(__file__).parents[1] / "usr/share/caramos-app-center/catalog.json",
                               recipe_dir=None)
        vlc, chrome = catalog.app("vlc"), catalog.app("google-chrome")
        self.assertEqual("", rowmodel.catalog_method(entry("catalog:vlc", catalog_id="vlc",
                                                           catalog_sources=("flathub",)), vlc))
        self.assertEqual("apt", rowmodel.catalog_method(entry("catalog:vlc", catalog_id="vlc",
                                                              catalog_sources=("ubuntu", "flathub")), vlc))
        self.assertEqual("recipe", rowmodel.catalog_method(entry("catalog:google-chrome", catalog_id="google-chrome",
                                                                 catalog_sources=("vendor-deb",)), chrome))
        self.assertEqual("recipe", rowmodel.catalog_method(entry("catalog:google-chrome",
                                                                 catalog_id="google-chrome"), chrome))
        self.assertEqual("", rowmodel.catalog_method(entry(), None))

    def test_a_flathub_twin_is_removed_and_updated_as_a_flatpak(self) -> None:
        vlc = entry("catalog:vlc", "VLC", packages=(), flatpak_id="org.videolan.VLC", flatpak_installation="system",
                    catalog_id="vlc", catalog_sources=("flathub",), update=UpdateInfo("3.0.23", "3.0.24", 0, "flatpak"))
        self.assertEqual([("flathub-remove", ["org.videolan.VLC"])],
                         rowmodel.entry_steps(vlc, "remove", apt_updates={}, plan=None, method=""))
        self.assertEqual([("flathub-update", ["org.videolan.VLC"])],
                         rowmodel.entry_steps(vlc, "update", apt_updates={}, plan=None, method=""))

    def test_two_copies_both_go(self) -> None:
        vlc = entry("catalog:vlc", "VLC", packages=("vlc",), flatpak_id="org.videolan.VLC",
                    catalog_id="vlc", catalog_sources=("ubuntu", "flathub"))
        removal = RemovalPlan(("vlc",), ("vlc",), (), (), "")
        self.assertEqual([("flathub-remove", ["org.videolan.VLC"]), ("pkg-remove", ["vlc"])],
                         rowmodel.entry_steps(vlc, "remove", apt_updates={}, plan=removal, method="apt"))
        self.assertEqual([], rowmodel.entry_steps(vlc, "remove", apt_updates={}, plan=None, method="apt"))
        gimp = entry("catalog:gimp", "GIMP", packages=("gimp",), flatpak_id="org.gimp.GIMP", catalog_id="gimp",
                     catalog_sources=("flathub", "ubuntu"))
        self.assertEqual([("remove", ["gimp"]), ("pkg-remove", ["gimp"])],
                         rowmodel.entry_steps(gimp, "remove", apt_updates={},
                                              plan=RemovalPlan(("gimp",), ("gimp",), (), (), ""), method="flatpak"))
        chrome = entry("catalog:google-chrome", "Chrome", packages=("google-chrome-stable",),
                       flatpak_id="com.google.Chrome", catalog_id="google-chrome",
                       catalog_sources=("vendor-deb", "flathub"))
        self.assertEqual([("remove", ["google-chrome"]), ("flathub-remove", ["com.google.Chrome"])],
                         rowmodel.entry_steps(chrome, "remove", apt_updates={}, plan=None, method="recipe"))
