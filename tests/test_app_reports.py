"""Báo cáo app (owner 2026-12-12): app_reports.py and app_logs.py; the dialog and the list in the "Ask for an app"
section are in test_report_dialog.py."""

from __future__ import annotations

import json
import os
import tempfile
import time
import unittest
import urllib.error
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from caramos_app_center import app_logs, app_reports, app_requests
from caramos_app_center.app_reports import Draft, ReportStatus, ReportStore, Subject
from caramos_app_center.app_requests import RequestError
from caramos_app_center.catalog import apt_app, flathub_app
from test_search_view import NEEDS_GTK

ID1 = "a" * 32
ID2 = "b" * 32
ID3 = "c" * 32
DEVICE = "d" * 32
LAN = "lan@example.com"
CREATED_AT, CREATED = "2026-12-12 03:04:05", 1797044645.0
ZALO = Subject(app_id="zalo", app_name="Zalo", source="deb", log_keys=("zalo",), desktop_ids=("zalo.desktop",))


def draft(**extra) -> Draft:
    values = dict(kind="install", app_id="zalo", app_name="Zalo", source="deb", action="install", app_center="1.4.0",
                  caramos="1.5.4.7", edition="cinnamon", language="vi", free_disk_mb=51200, error="dpkg failed",
                  log="Unpacking zalo (26.11.20) ...\ndpkg: error processing archive ~/zalo.deb")
    values.update(extra)
    return Draft(**values)


class FakeSite:
    def __init__(self, answer=None, error: Exception | None = None) -> None:
        self.answer = answer
        self.error = error
        self.calls: list[tuple[str, dict | None, str]] = []

    def __call__(self, url: str, body: dict | None, token: str = "") -> object:
        self.calls.append((url, body, token))
        if self.error is not None:
            raise self.error
        return self.answer(url, body) if callable(self.answer) else self.answer


class TempHome(unittest.TestCase):
    def setUp(self) -> None:
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.home = Path(folder.name)
        env = patch.dict(os.environ, {"XDG_CONFIG_HOME": str(self.home / "config"),
                                      "XDG_CACHE_HOME": str(self.home / "cache")}, clear=False)
        env.start()
        self.addCleanup(env.stop)
        os.environ.pop(app_requests.API_OVERRIDE, None)
        self.path = self.home / "config" / "caramos-app-center" / "app-reports.json"
        self.logs = self.home / "cache" / "caramos-app-center" / "app-logs"


class ScrubTests(unittest.TestCase):
    """What leaves the computer: the log lines as the installers print them, without who or where."""

    def scrub(self, text: str) -> str:
        return app_reports.scrub(text, home="/home/lan", user="lan", host="caram-pc")

    def test_home_user_and_computer_names(self) -> None:
        self.assertEqual("dpkg: error processing archive ~/.cache/caramos-app-center/zalo_26.11.20_amd64.deb (--install):",
                         self.scrub("dpkg: error processing archive /home/lan/.cache/caramos-app-center/"
                                    "zalo_26.11.20_amd64.deb (--install):"))
        self.assertEqual("<user>@<host>:~$ sudo apt install ./zalo.deb", self.scrub("lan@caram-pc:~$ sudo apt install ./zalo.deb"))
        self.assertEqual("Hostname: <host>, user <user> (uid 1000)", self.scrub("Hostname: caram-pc, user lan (uid 1000)"))
        self.assertEqual("E: cannot open ~/Tài liệu/x", self.scrub("E: cannot open /home/other.user/Tài liệu/x"))
        # Words that only hold the name stay: WLAN, vlan, landing.
        self.assertEqual("WLAN up, vlan0, landing page", self.scrub("WLAN up, vlan0, landing page"))

    def test_addresses(self) -> None:
        self.assertEqual("  Could not connect to <ip>:3142 (<ip>). - connect (113: No route to host)",
                         self.scrub("  Could not connect to 192.168.1.10:3142 (192.168.1.10). - connect (113: No route to host)"))
        self.assertEqual("Resolving dl.zalo.me (dl.zalo.me)... <ip>, <ip>",
                         self.scrub("Resolving dl.zalo.me (dl.zalo.me)... 104.21.3.4, 2606:4700:3030::6815:304"))
        self.assertEqual("inet6 <ip>/64 scope link", self.scrub("inet6 fe80::3e52:82ff:feaa:bbcc%wlp2s0/64 scope link"))
        self.assertEqual("link/ether <mac> brd <mac>", self.scrub("link/ether 3c:52:82:aa:bb:cc brd ff:ff:ff:ff:ff:ff"))
        self.assertEqual("cupsd listening on 127.0.0.1:631 and ::1", self.scrub("cupsd listening on 127.0.0.1:631 and ::1"))

    def test_versions_times_and_wine_lines_stay(self) -> None:
        for line in ("Unpacking libfoo (1.2.3.4-1ubuntu2) over (1.2.3.3-1ubuntu1) ...",
                     "Setting up linux-image-6.8.0.47 (6.8.0-47.47) ...",
                     "2026-12-12 10:20:30 status installed zalo:amd64 26.11.20",
                     "0024:err:module:import_dll Library MSVCP140.dll (needed by L\"C:\\\\LINE\\\\LINE.exe\") not found",
                     "Get:1 http://archive.ubuntu.com/ubuntu noble/main amd64 libfoo amd64 1.2.3 [25.3 kB]",
                     "Installing 1/3 org.gnome.Platform//46 at 12:34:56.789",
                     "error: Failed to install org.gimp.GIMP: Error deploying: std::bad_alloc"):
            with self.subTest(line=line):
                self.assertEqual(line, self.scrub(line))

    def test_emails_passwords_and_tokens(self) -> None:
        cases = {
            "Contact: dung.le+test@gmail.com": "Contact: <email>",
            "curl -H 'Authorization: Bearer eyJhbGciOiJFUzI1NiJ9.eyJzdWIiOiJ1MSJ9.c2lnbmF0dXJlLXNpZw'":
                "curl -H 'Authorization: Bearer <hidden>'",
            "deb https://user:hunter2@mirror.example.com/ubuntu noble main":
                "deb https://<hidden>@mirror.example.com/ubuntu noble main",
            "export DB_PASSWORD=hunter2": "export DB_PASSWORD=<hidden>",
            '{"access_token": "abc.def-123", "refresh_token":"xyz789", "expires_in": 900}':
                '{"access_token": "<hidden>", "refresh_token":"<hidden>", "expires_in": 900}',
            "GET https://api.example.com/v1/file?token=s3cr3tvalue&lang=vi":
                "GET https://api.example.com/v1/file?token=<hidden>&lang=vi",
            "openconnect --user=lan --passwd-on-stdin vpn.example.com password: hunter2":
                "openconnect --user=<user> --passwd-on-stdin vpn.example.com password: <hidden>",
            "wine setup.exe --password Hunter2!": "wine setup.exe --password <hidden>",
            "X-Api-Key: 0123456789abcdef": "X-Api-Key: <hidden>",
        }
        for raw, clean in cases.items():
            with self.subTest(raw=raw):
                self.assertEqual(clean, self.scrub(raw))

    def test_without_names_it_still_takes_addresses_out(self) -> None:
        self.assertEqual("~/x <ip>", app_reports.scrub("/home/someone/x 10.0.0.5"))
        self.assertEqual("root ran it on localhost", app_reports.scrub("root ran it on localhost", user="root",
                                                                           host="localhost"))


class AppLogsTests(TempHome):
    """The App Center keeps the log of each install, update and removal it runs, per app: the last few runs, each cut
    to its end, in the cache folder, for this person only."""

    def test_the_last_runs_of_an_app_newest_first(self) -> None:
        for n in range(5):
            app_logs.record(("zalo",), "update" if n else "install", [f"run {n}"], ok=n != 4, when=100.0 + n)
        runs = app_logs.runs("zalo")
        self.assertEqual([("update", False, 104.0, ["run 4"]), ("update", True, 103.0, ["run 3"]),
                          ("update", True, 102.0, ["run 2"])],
                         [(r.action, r.ok, r.when, r.lines) for r in runs])
        self.assertEqual(app_logs.KEEP_RUNS, len(runs))
        self.assertEqual(0o600, (self.logs / "zalo.json").stat().st_mode & 0o777)
        self.assertEqual(0o700, self.logs.stat().st_mode & 0o777)

    def test_a_run_keeps_its_end(self) -> None:
        app_logs.record(("zalo",), "install", [f"line {n} " + "x" * 90 for n in range(5000)], ok=False, when=1.0)
        lines = app_logs.latest(("zalo",)).lines
        self.assertLessEqual(sum(len(line.encode()) + 1 for line in lines), app_logs.RUN_BYTES)
        self.assertTrue(lines[-1].startswith("line 4999 "))

    def test_the_newest_run_of_any_of_the_app_s_names(self) -> None:
        app_logs.record(("org.gimp.GIMP",), "install", ["old"], ok=True, when=10.0)
        app_logs.record(("gimp",), "update", ["new"], ok=False, when=20.0)
        self.assertEqual(["new"], app_logs.latest(("org.gimp.GIMP", "gimp")).lines)
        self.assertIsNone(app_logs.latest(("vlc",)))
        self.assertIsNone(app_logs.latest(("../../etc/passwd",)))
        app_logs.record(("../../etc/passwd",), "install", ["x"], ok=True, when=1.0)
        self.assertEqual([], [p.name for p in (self.home / "etc").glob("*")] if (self.home / "etc").exists() else [])
        self.assertTrue(all(p.parent == self.logs for p in self.logs.iterdir()))

    def test_a_broken_file_is_no_run(self) -> None:
        self.logs.mkdir(parents=True)
        (self.logs / "zalo.json").write_text("{nope")
        self.assertIsNone(app_logs.latest(("zalo",)))
        app_logs.record(("zalo",), "install", ["ok"], ok=True, when=1.0)
        self.assertEqual(["ok"], app_logs.latest(("zalo",)).lines)

    def test_what_an_app_printed_when_the_app_center_opened_it(self) -> None:
        self.assertEqual([], app_logs.launch_tail(("zalo.desktop",)))
        with app_logs.launch_output("zalo.desktop") as fd:
            os.write(fd, b"starting\n" + b"x" * 100 + b"\nGtk-WARNING: cannot open display\n")
        self.assertEqual(["starting", "x" * 100, "Gtk-WARNING: cannot open display"],
                         app_logs.launch_tail(("other.desktop", "zalo.desktop")))
        self.assertEqual(0o600, app_logs.launch_file("zalo.desktop").stat().st_mode & 0o777)
        # A new launch starts the file again; only the end is read.
        with app_logs.launch_output("zalo.desktop") as fd:
            os.write(fd, b"y" * (app_logs.RUN_BYTES * 2) + b"\nlast line\n")
        tail = app_logs.launch_tail(("zalo.desktop",))
        self.assertEqual("last line", tail[-1])
        self.assertLessEqual(sum(len(line) + 1 for line in tail), app_logs.RUN_BYTES)

    def test_big_launch_files_are_cut(self) -> None:
        with app_logs.launch_output("chatty.desktop") as fd:
            os.write(fd, b"z" * 2048)
        app_logs.trim_launch_files(limit=1024)
        self.assertEqual(0, app_logs.launch_file("chatty.desktop").stat().st_size)


class QuickExitTests(unittest.TestCase):
    """Owner check 13/12: an app that the App Center opened and that stops with an error at once (WordGrinder's window
    build) gets a notice with Report; a launcher that hands over and exits 0 does not."""

    def test_an_error_within_seconds_is_a_failure(self) -> None:
        signal = lambda number: number   # a wait status of a process stopped by a signal is the signal's number
        self.assertEqual("exited with code 1", app_logs.quick_failure(1 << 8, 2.0))
        self.assertEqual("stopped by signal 11", app_logs.quick_failure(signal(11), 0.5))
        self.assertEqual("", app_logs.quick_failure(0, 0.1))            # handed over to a running copy, or a script
        self.assertEqual("", app_logs.quick_failure(1 << 8, 60.0))      # used for a minute, then failed: not "at once"
        self.assertEqual("", app_logs.quick_failure(28 << 8, 6.0, "google-chrome.desktop"))   # its terms were closed
        self.assertEqual("exited with code 28", app_logs.quick_failure(28 << 8, 6.0, "gimp.desktop"))
        self.assertEqual("exited with code 1", app_logs.quick_failure(1 << 8, 6.0, "google-chrome.desktop"))
        self.assertEqual("", app_logs.quick_failure(15, 3.0))           # closed by the person (SIGTERM at logout)


class SubjectTests(unittest.TestCase):
    def test_from_an_app_of_the_catalog_flathub_and_ubuntu(self) -> None:
        from caramos_app_center.catalog import load_catalog

        gimp = flathub_app("org.gimp.GIMP", name="GIMP", summary="", size_mb=1)
        self.assertEqual(Subject(app_id="org.gimp.GIMP", app_name="GIMP", source="flatpak",
                                 log_keys=("org.gimp.GIMP",), desktop_ids=("org.gimp.GIMP.desktop",)),
                         app_reports.subject_of_app(gimp))
        gparted = app_reports.subject_of_app(apt_app("gparted", name="GParted", summary=""))
        self.assertEqual(("gparted", "apt", ("gparted",)), (gparted.app_id, gparted.source, gparted.log_keys))
        # A recipe app says its kind, not "recipe" (VM check 13/12: the report form showed "Installed with: recipe").
        data = Path(__file__).resolve().parent.parent / "usr/share/caramos-app-center"
        catalog = load_catalog(data / "catalog.json", data / "recipes")
        self.assertEqual("vendor-archive", app_reports.subject_of_app(catalog.app("heidisql")).source)
        self.assertEqual("vendor-deb", app_reports.subject_of_app(catalog.app("hoppscotch")).source)

    def test_from_an_app_of_the_site(self) -> None:
        site = SimpleNamespace(slug="zalo-linux", name="Zalo", flatpak_id="", apt_package="", desktop_id="",
                               app_center_id="zalo-full")
        self.assertEqual(Subject(app_id="zalo-full", app_name="Zalo", source="app-center", log_keys=("zalo-full",),
                                 desktop_ids=()), app_reports.subject_of_site(site))
        krita = SimpleNamespace(slug="krita", name="Krita", flatpak_id="org.kde.krita", apt_package="", desktop_id="",
                                app_center_id="")
        self.assertEqual(("org.kde.krita", "flatpak", ("org.kde.krita",), ("org.kde.krita.desktop",)),
                         (lambda s: (s.app_id, s.source, s.log_keys, s.desktop_ids))(app_reports.subject_of_site(krita)))
        vim = SimpleNamespace(slug="", name="Vim", flatpak_id="", apt_package="vim-gtk3", desktop_id="gvim.desktop",
                              app_center_id="")
        self.assertEqual(("vim-gtk3", "apt", ("gvim.desktop",)),
                         (lambda s: (s.app_id, s.source, s.desktop_ids))(app_reports.subject_of_site(vim)))
        web = SimpleNamespace(slug="figma", name="Figma", flatpak_id="", apt_package="", desktop_id="", app_center_id="")
        self.assertEqual(("figma", "site"), (lambda s: (s.app_id, s.source))(app_reports.subject_of_site(web)))

    def test_from_an_installed_entry(self) -> None:
        entry = SimpleNamespace(id="deb:nginx", name="nginx", catalog_id="", flatpak_id="", packages=("nginx", "nginx-common"),
                                launchers=(), origin="distro")
        self.assertEqual(Subject(app_id="nginx", app_name="nginx", source="distro",
                                 log_keys=("nginx", "nginx-common", "deb:nginx"), desktop_ids=()),
                         app_reports.subject_of_entry(entry))
        zalo = SimpleNamespace(id="catalog:zalo", name="Zalo", catalog_id="zalo", flatpak_id="", packages=("zalo",),
                               launchers=("zalo.desktop",), origin="catalog")
        self.assertEqual(("zalo", ("zalo", "zalo", "catalog:zalo"), ("zalo.desktop",)),
                         (lambda s: (s.app_id, s.log_keys, s.desktop_ids))(app_reports.subject_of_entry(zalo)))


class DraftTests(TempHome):
    def make(self, kind, **extra):
        with patch.object(app_reports, "_app_center_version", lambda: "1.4.0"), \
                patch.object(app_reports.applist, "caramos_version", lambda: "1.5.4.7"), \
                patch.object(app_reports, "free_disk_mb", lambda home="": 51200), \
                patch.object(app_reports.socket, "gethostname", lambda: "caram-pc"):
            return app_reports.make_draft(ZALO, kind, environ={"XDG_CURRENT_DESKTOP": "X-Cinnamon",
                                                               "LANG": "vi_VN.UTF-8", "HOME": "/home/lan",
                                                               "USER": "lan"}, **extra)

    def test_an_install_problem_takes_the_app_s_latest_run(self) -> None:
        app_logs.record(("zalo",), "update", ["Get:1 https://lan:pw@repo.example/zalo", "E: /home/lan/x failed"],
                        ok=False, when=1797044645.0)
        made = self.make("install")
        self.assertEqual(Draft(kind="install", app_id="zalo", app_name="Zalo", source="deb", action="update",
                               app_center="1.4.0", caramos="1.5.4.7", edition="cinnamon", language="vi",
                               free_disk_mb=51200, error="",
                               log="Get:1 https://<hidden>@repo.example/zalo\nE: ~/x failed",
                               log_when=1797044645.0), made)

    def test_a_failure_gives_its_own_words_and_lines(self) -> None:
        made = self.make("install", action="remove", error="dpkg: lan@caram-pc failed",
                         lines=["Removing zalo", "error at 192.168.1.4"])
        self.assertEqual(("remove", "dpkg: <user>@<host> failed", "Removing zalo\nerror at <ip>"),
                         (made.action, made.error, made.log))

    def test_a_broken_app_takes_what_it_printed_when_the_app_center_opened_it(self) -> None:
        with app_logs.launch_output("zalo.desktop") as fd:
            os.write(fd, b"zalo: error while loading shared libraries: libgconf-2.so.4\n")
        made = self.make("broken")
        self.assertEqual(("open", "zalo: error while loading shared libraries: libgconf-2.so.4"),
                         (made.action, made.log))
        self.assertEqual("", self.make("broken", lines=[]).log)

    def test_other_kinds_send_no_log(self) -> None:
        app_logs.record(("zalo",), "install", ["something"], ok=False, when=1.0)
        for kind in ("wrong_info", "malware", "copyright", "other"):
            with self.subTest(kind=kind):
                made = self.make(kind)
                self.assertEqual(("", "", 0.0), (made.log, made.action, made.log_when))
        with self.assertRaises(ValueError):
            self.make("spam")

    def test_exactly_what_is_sent(self) -> None:
        body = app_reports.body(draft(), "  Cài mãi\nkhông được  ", DEVICE)
        self.assertEqual({"kind": "install", "device": DEVICE, "app_id": "zalo", "app_name": "Zalo", "source": "deb",
                          "action": "install", "app_center": "1.4.0", "caramos": "1.5.4.7", "edition": "cinnamon",
                          "language": "vi", "free_disk_mb": 51200, "error": "dpkg failed", "log": draft().log,
                          "note": "Cài mãi\nkhông được"}, body)
        self.assertEqual("", app_reports.body(draft(), "", DEVICE, with_log=False)["log"])
        self.assertIsNone(app_reports.body(draft(kind="malware", action=""), "", DEVICE)["action"])
        self.assertEqual(app_reports.NOTE_MAX, len(app_reports.body(draft(), "x" * 5000, DEVICE)["note"]))

    def test_ids_the_site_would_refuse_are_made_plain(self) -> None:
        self.assertEqual("apt-gparted", app_reports.clean_app_id("apt:gparted"))
        self.assertEqual("g++", app_reports.clean_app_id("g++"))
        self.assertEqual("app", app_reports.clean_app_id("../"))

    def test_the_device_is_a_hash_of_the_machine_id_made_for_reports(self) -> None:
        device = app_reports.device_id(lambda: "0123456789abcdef0123456789abcdef\n")
        self.assertRegex(device, r"^[0-9a-f]{32}$")
        self.assertNotIn("0123456789abcdef", device)
        from caramos_app_center import auto_backup

        self.assertNotEqual(auto_backup.device_id(lambda: "0123456789abcdef0123456789abcdef\n"), device)
        self.assertEqual("", app_reports.device_id(lambda: ""))

    def test_free_disk_in_mb(self) -> None:
        self.assertGreater(app_reports.free_disk_mb(str(self.home)), 0)
        self.assertIsNone(app_reports.free_disk_mb(str(self.home / "nope")))


class SendTests(TempHome):
    def test_sends_to_the_site_and_keeps_it(self) -> None:
        site = FakeSite({"report": {"id": ID1, "status": "new"}})
        sent = app_reports.send(draft(), "note", device=DEVICE, http=site, now=100.0)
        self.assertEqual("https://apps-api.vietnamlinuxfamily.net/api/app-reports", site.calls[0][0])
        self.assertEqual("", site.calls[0][2])
        self.assertEqual(ReportStatus(id=ID1, kind="install", app_id="zalo", app_name="Zalo", action="install",
                                      created=100.0), sent)
        app_reports.send(draft(), "", device=DEVICE, http=site, token="tok-1")
        self.assertEqual("tok-1", site.calls[1][2])
        self.assertNotIn("log", {k for k, v in app_reports.body(draft(), "", DEVICE, with_log=False).items() if v})

    def test_refusals_say_why(self) -> None:
        for answer in (None, {"report": {"id": "x"}}):
            with self.assertRaises(RequestError):
                app_reports.send(draft(), "", device=DEVICE, http=FakeSite(answer))
        with self.assertRaises(RequestError) as caught:
            app_reports.send(draft(), "", device="", http=FakeSite({}))
        self.assertEqual("refused", caught.exception.kind)

    def test_http_errors_have_kinds_and_the_token_goes_in_the_header(self) -> None:
        requests = []

        def fake(request, timeout):
            requests.append(request)
            raise urllib.error.HTTPError("u", 413, "", {}, None)

        with patch.object(app_requests.urllib.request, "urlopen", fake), self.assertRaises(RequestError) as caught:
            app_requests._http("https://x/api/app-reports", {"a": 1}, "tok-1")
        self.assertEqual("refused", caught.exception.kind)
        self.assertEqual("Bearer tok-1", requests[0].get_header("Authorization"))


class StoreTests(TempHome):
    def rows(self, *rows) -> dict:
        return {"reports": list(rows)}

    def row(self, id=ID1, status="new", reply="", here=True, app_name="Zalo", action="install", kind="install") -> dict:
        return {"id": id, "kind": kind, "app_id": "zalo", "app_name": app_name, "action": action, "status": status,
                "reply": reply, "replied_at": None, "created_at": CREATED_AT, "updated_at": CREATED_AT, "here": here}

    def zalo(self, **extra) -> ReportStatus:
        return ReportStatus(**{"id": ID1, "kind": "install", "app_id": "zalo", "app_name": "Zalo", "action": "install",
                               **extra})

    def test_saved_and_read_again(self) -> None:
        store = ReportStore.load()
        self.assertEqual(self.path, store.path)
        store.add(self.zalo(created=5.0))
        store.add(ReportStatus(id=ID2, kind="malware", app_id="x", app_name="X", action=""))
        store.save()
        self.assertEqual(store.reports, ReportStore.load().reports)

    def test_a_new_status_or_reply_is_news_once(self) -> None:
        store = ReportStore(self.path, [self.zalo()])
        site = FakeSite(self.rows(self.row(status="looking")))
        fresh = app_reports.refresh(store, device=DEVICE, http=site, now=50.0)
        self.assertEqual([("looking", False)], [(r.status, r.seen) for r in fresh])
        self.assertEqual(f"https://apps-api.vietnamlinuxfamily.net/api/app-reports/mine?device={DEVICE}",
                         site.calls[0][0])
        site.answer = self.rows(self.row(status="fixed", reply="Đã sửa, cài lại nhé"))
        fresh = app_reports.refresh(store, device=DEVICE, http=site, now=60.0)
        self.assertEqual([("fixed", "Đã sửa, cài lại nhé")], [(r.status, r.reply) for r in fresh])
        self.assertEqual([], app_reports.refresh(store, device=DEVICE, http=site, now=70.0))
        self.assertEqual(1, len(ReportStore.load().unseen()))
        self.assertTrue(store.mark_seen())
        self.assertEqual([], store.unseen())

    def test_the_account_s_reports_come_and_go_with_it(self) -> None:
        store = ReportStore(self.path, [self.zalo(created=CREATED + 60)])
        site = FakeSite(self.rows(self.row(), self.row(id=ID2, here=False, app_name="WPS Office", action="update",
                                                       status="fixed", reply="Xong")))
        fresh = app_reports.refresh(store, device=DEVICE, http=site, token="tok-1", account=LAN, now=5.0)
        self.assertEqual([(ID2, LAN, False)], [(r.id, r.account, r.seen) for r in fresh])
        self.assertEqual([(ID1, ""), (ID2, LAN)], [(r.id, r.account) for r in store.reports])
        self.assertEqual("tok-1", site.calls[0][2])
        self.assertTrue(store.keep_account(""))
        self.assertEqual([ID1], [r.id for r in store.reports])
        # Signed out, rows the site says are not this computer's are not taken.
        site.answer = self.rows(self.row(id=ID3, here=False))
        app_reports.refresh(store, device=DEVICE, http=site)
        self.assertEqual([ID1], [r.id for r in store.reports])

    def test_odd_rows_are_left_out(self) -> None:
        store = ReportStore(self.path)
        site = FakeSite(self.rows("x", {"id": "../x"}, self.row(status="gone"), self.row(id=ID2, kind="spam"),
                                  self.row(id=ID3, action="explode")))
        app_reports.refresh(store, device=DEVICE, http=site)
        self.assertEqual([], store.reports)
        with self.assertRaises(RequestError):
            app_reports.refresh(store, device=DEVICE, http=FakeSite({"reports": "x"}))

    def test_waiting_reports_are_checked_at_login_not_too_often(self) -> None:
        store = ReportStore(self.path)
        self.assertFalse(app_reports.due(store, now=10_000.0))
        store.reports = [self.zalo()]
        self.assertTrue(app_reports.due(store, now=10_000.0))
        store.checked = 10_000.0 - 60
        self.assertFalse(app_reports.due(store, now=10_000.0))
        store.reports = [self.zalo(status="fixed")]
        store.checked = 0.0
        self.assertFalse(app_reports.due(store, now=10_000.0))
        self.assertTrue(app_reports.due(store, now=10_000.0, signed_in=True))

    def test_notice_texts(self) -> None:
        fixed = self.zalo(status="fixed", reply="Đã sửa trong bản 1.4.1, bạn cài lại nhé.")
        self.assertEqual(("The CaramOS team answered your report on Zalo",
                          "Fixed: Đã sửa trong bản 1.4.1, bạn cài lại nhé."), app_reports.notice_text([fixed]))
        looking = self.zalo(status="looking")
        self.assertEqual(("The CaramOS team is looking at your report on Zalo", "Open the App Center to see it."),
                         app_reports.notice_text([looking]))
        self.assertEqual("2 of your reports have news", app_reports.notice_text([fixed, looking])[0])


class LoginTests(TempHome):
    def test_the_login_check_tells_about_report_news(self) -> None:
        ReportStore(self.path, [StoreTests.zalo(self)]).save()
        told = []

        def site(url, body, token=""):
            if "/app-reports/" in url:
                return {"reports": [StoreTests.row(self, status="fixed", reply="Xong")]}
            return {"requests": []}

        with patch.object(app_reports, "device_id", lambda: DEVICE):
            app_requests.at_login(http=site, notify=lambda *text: told.append(text))
        self.assertEqual([("The CaramOS team answered your report on Zalo", "Fixed: Xong")], told)
        self.assertEqual("fixed", ReportStore.load().reports[0].status)

    def test_the_check_starts_when_a_report_waits(self) -> None:
        ReportStore(self.path, [StoreTests.zalo(self)]).save()
        with patch("subprocess.Popen") as popen:
            app_requests.start_login_check()
        popen.assert_called_once()


@NEEDS_GTK   # ui/report.py imports libadwaita
class SourceWordsTests(unittest.TestCase):
    def test_how_an_app_is_installed_reads_as_words(self) -> None:
        from caramos_app_center.ui.report import source_words

        self.assertEqual("The developer's archive", source_words("vendor-archive"))
        self.assertEqual("Flathub", source_words("flatpak"))
        self.assertEqual("Ubuntu software archive", source_words("apt"))
        self.assertEqual("Ubuntu software archive", source_words("distro"))
        self.assertEqual("CaramOS App Center", source_words("app-center"))
        self.assertEqual("something-new", source_words("something-new"))   # a code the words do not know yet
