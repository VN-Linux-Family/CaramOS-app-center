"""Báo cáo app (owner 2026-12-12), in the window: the dialog (ui/report.py), "Báo cáo app" on every app page, "Báo lỗi
cho nhóm CaramOS" on failures, and the reports with their answers in "Ask for an app" (ui/requests.py)."""

from __future__ import annotations

import os
import tempfile
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import display_lock  # noqa: F401 - one test run at a time on this X server (display_lock.py)
from caramos_app_center import account, app_logs, app_reports
from caramos_app_center.account import Account, AccountError
from caramos_app_center.app_reports import Draft, ReportStatus, ReportStore, Subject
from caramos_app_center.app_requests import Checked, RequestError, Store
from caramos_app_center.catalog import flathub_app
from test_entry_detail import respond
from test_search_view import CATALOG, KRITA, NEEDS_DISPLAY, GtkCase, settle, site_app, wait_for

ID1 = "a" * 32
ID2 = "b" * 32
LAN = "lan@example.com"
ZALO = Subject(app_id="zalo", app_name="Zalo", source="deb", log_keys=("zalo",), desktop_ids=("zalo.desktop",))
ANY_APP = next(iter(CATALOG.apps.values()))


def make(subject, kind, *, action="", error="", lines=None):
    """make_draft with fixed versions, so the tests do not read this computer's."""

    with patch.object(app_reports, "_app_center_version", lambda: "1.4.0"), \
            patch.object(app_reports.applist, "caramos_version", lambda: "1.5.4.7"), \
            patch.object(app_reports, "free_disk_mb", lambda home="": 51200):
        return app_reports.make_draft(subject, kind, action=action, error=error, lines=lines,
                                      environ={"XDG_CURRENT_DESKTOP": "X-Cinnamon", "LANG": "vi_VN.UTF-8",
                                               "HOME": "/home/lan", "USER": "lan"})


def member(token="tok-1") -> Account:
    import time

    return Account(token=token, email=LAN, name="Lan", verified=True, saved=time.time(), refresh="ref-1",
                   expires=time.time() + 900)


class Temp(GtkCase):
    def setUp(self) -> None:
        super().setUp()
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.home = Path(folder.name)
        env = patch.dict(os.environ, {"XDG_CONFIG_HOME": str(self.home / "config"),
                                      "XDG_CACHE_HOME": str(self.home / "cache"), "HOME": str(self.home)})
        env.start()
        self.addCleanup(env.stop)
        settings = self.Gtk.Settings.get_default()
        animations = settings.get_property("gtk-enable-animations")
        settings.set_property("gtk-enable-animations", False)
        self.addCleanup(settings.set_property, "gtk-enable-animations", animations)

    def window(self, child=None):
        window = self.Gtk.Window()
        if child is not None:
            window.set_child(child)
        self.addCleanup(window.destroy)
        return window

    def dialog_labels(self, dialog) -> list[str]:
        """What the dialog shows: its rows' titles and subtitles and its labels, the expander opened."""

        for expander in self.widgets(dialog.get_extra_child(), self.Adw.ExpanderRow):
            expander.set_expanded(True)
        # get_text, what a person reads: with libadwaita 1.9 get_label of a row is the text with its markup.
        texts = [label.get_text() for label in self.widgets(dialog.get_extra_child(), self.Gtk.Label)]
        for row in self.widgets(dialog.get_extra_child(), self.Adw.PreferencesRow):
            texts += [row.get_title()] + ([row.get_subtitle()] if hasattr(row, "get_subtitle") and row.get_subtitle()
                                          else [])
        return texts


@NEEDS_DISPLAY
class ReportDialogTests(Temp):
    def open(self, **failure):
        from caramos_app_center.ui.report import ReportDialog

        self.sent = []
        dialog = ReportDialog(ZALO, on_send=lambda *args: self.sent.append(args), make=make, **failure)
        dialog.present(self.window())
        return dialog

    def test_a_failure_opens_with_its_kind_and_shows_all_that_will_be_sent(self) -> None:
        dialog = self.open(kind="install", action="update", error="dpkg failed for lan",
                           lines=["Unpacking zalo (26.11.20) ...", "E: /home/lan/zalo.deb: 192.168.1.4 refused"])
        self.assertEqual("Report Zalo", dialog.get_heading())
        self.assertTrue(dialog.checks["install"].get_active())
        self.assertTrue(dialog.get_response_enabled("send"))
        texts = self.dialog_labels(dialog)
        for shown in ("Zalo (zalo)", "deb", "Does not install, or an update or removal fails", "1.4.0",
                      "1.5.4.7 Cinnamon", "vi", "50.0 GB", "dpkg failed for <user>", "Send the log",
                      "Unpacking zalo (26.11.20) ...\nE: ~/zalo.deb: <ip> refused"):
            self.assertIn(shown, texts)
        self.assertFalse(any("/home/lan" in text or "192.168" in text for text in texts), texts)
        dialog.note.set_text("Cài mãi không được")
        respond(dialog, "send")
        (draft, note, with_log), = self.sent
        self.assertEqual(("install", "update", "Cài mãi không được", True), (draft.kind, draft.action, note, with_log))
        self.assertEqual("Unpacking zalo (26.11.20) ...\nE: ~/zalo.deb: <ip> refused", draft.log)

    def test_the_log_can_be_left_out(self) -> None:
        dialog = self.open(kind="install", lines=["one line"])
        switch = self.widgets(dialog.get_extra_child(), self.Adw.SwitchRow)[0]
        switch.set_active(False)
        respond(dialog, "send")
        self.assertFalse(self.sent[0][2])

    def test_from_a_page_nothing_goes_before_a_kind_and_send(self) -> None:
        app_logs.record(("zalo",), "install", ["kept run"], ok=False, when=1797044645.0)
        dialog = self.open()
        self.assertFalse(dialog.get_response_enabled("send"))
        self.assertEqual(["Does not install, or an update or removal fails",
                          "Installed but does not open or runs badly",
                          "Wrong information (description, licence, install source, pictures)",
                          "Looks like malware or a scam", "Breaks copyright, or content that does not belong",
                          "Something else"],
                         [row.get_title() for row in self.widgets(dialog.get_extra_child(), self.Adw.ActionRow)][:6])
        dialog.checks["install"].set_active(True)     # the app's latest run comes with it
        self.assertEqual("kept run", dialog.draft.log)
        self.assertTrue(any("last run for this app" in text for text in self.dialog_labels(dialog)))
        dialog.checks["malware"].set_active(True)     # no log for the other kinds
        self.assertEqual(("malware", ""), (dialog.draft.kind, dialog.draft.log))
        self.assertNotIn("Send the log", self.dialog_labels(dialog))
        respond(dialog, "cancel")
        self.assertEqual([], self.sent)

    def test_a_broken_app_brings_what_it_printed_when_opened(self) -> None:
        with app_logs.launch_output("zalo.desktop") as fd:
            os.write(fd, b"zalo: error while loading shared libraries: libgconf-2.so.4\n")
        dialog = self.open()
        dialog.checks["broken"].set_active(True)
        self.assertEqual(("open", "zalo: error while loading shared libraries: libgconf-2.so.4"),
                         (dialog.draft.action, dialog.draft.log))
        self.assertTrue(any("when the App Center last opened it" in text for text in self.dialog_labels(dialog)))
        # Closed, as the person would: a dialog left open keeps the key focus from the tests after this one.
        respond(dialog, "cancel")
        self.assertEqual([], self.sent)

    def test_a_failure_dialog_offers_ask_for_help_too(self) -> None:
        from caramos_app_center.ui.report import ReportDialog

        helped = []
        dialog = ReportDialog(ZALO, on_send=lambda *args: None, make=make, kind="install", lines=[],
                              on_help=lambda: helped.append(True))
        dialog.present(self.window())
        self.assertTrue(dialog.has_response("help"))
        respond(dialog, "help")
        self.assertEqual([True], helped)


@NEEDS_DISPLAY
class ReporterTests(Temp):
    def reporter(self, account_state=None, send=None):
        from caramos_app_center.ui.report import Reporter

        self.toasts, self.done, self.calls = [], [], []

        def fake_send(draft, note, *, device, token="", with_log=True):
            self.calls.append((draft.kind, note, device, token, with_log))
            return ReportStatus(id=ID1, kind=draft.kind, app_id=draft.app_id, app_name=draft.app_name,
                                action=draft.action, created=5.0)

        return Reporter(account_state=account_state, on_toast=self.toasts.append, on_sent=self.done.append,
                        send=send or fake_send, make=make, device=lambda: "d" * 32)

    def test_sends_keeps_and_says_so(self) -> None:
        reporter = self.reporter()
        dialog = reporter.open(self.window(), ZALO, kind="install", lines=["x"])
        respond(dialog, "send")
        wait_for(lambda: self.done)
        self.assertEqual([("install", "", "d" * 32, "", True)], self.calls)
        self.assertEqual([ID1], [r.id for r in ReportStore.load().reports])
        self.assertEqual(["Sent to the CaramOS team. The answer shows in Ask for an app."], self.toasts)

    def test_signed_in_it_goes_with_the_token(self) -> None:
        from caramos_app_center.ui.account import AccountState

        account.save(member())
        reporter = self.reporter(AccountState(http=lambda *a, **k: self.fail("the token is good")))
        dialog = reporter.open(self.window(), ZALO)
        self.assertIn("Kept in your VNLF account too: your other computers signed in to it show the answer.",
                      self.labels(dialog.get_extra_child()))
        dialog.checks["wrong_info"].set_active(True)
        respond(dialog, "send")
        wait_for(lambda: self.done)
        self.assertEqual([("wrong_info", "", "d" * 32, "tok-1", False)], self.calls)

    def test_a_refusal_says_why_and_keeps_nothing(self) -> None:
        def refuse(*args, **kwargs):
            raise RequestError("rate-limited")

        reporter = self.reporter(send=refuse)
        respond(reporter.open(self.window(), ZALO, kind="other"), "send")
        wait_for(lambda: self.toasts)
        self.assertEqual(["You sent many reports today. Try again tomorrow."], self.toasts)
        self.assertEqual([], ReportStore.load().reports)


@NEEDS_DISPLAY
class ReportsInRequestsTests(Temp):
    """The reports and their answers show where the requests do, the central place for help."""

    def view(self, mine=None, account_state=None):
        from caramos_app_center.ui.requests import RequestsView

        self.seen, self.asked = [], []

        def reports_mine(device, *, token="", account=""):
            self.asked.append((token, account))
            return (mine or (lambda: []))()

        view = RequestsView(on_install=lambda link: None, on_seen=self.seen.append, store=Store.load(),
                            send=lambda name, note, token="": None, check=lambda ids, **signed: Checked(),
                            account_state=account_state,
                            reports_mine=reports_mine)
        self.window(view)
        return view

    def test_the_reports_list_with_status_and_reply(self) -> None:
        ReportStore(ReportStore.load().path, [
            ReportStatus(id=ID1, kind="install", app_id="zalo", app_name="Zalo", action="install", created=1797044645.0),
            ReportStatus(id=ID2, kind="malware", app_id="fake", app_name="Fake Zalo", created=1797000000.0)]).save()
        answered = [ReportStatus(id=ID1, kind="install", app_id="zalo", app_name="Zalo", action="install",
                                 status="fixed", reply="Đã sửa trong App Center 1.4.1, bạn cài lại nhé.",
                                 created=1797044645.0),
                    ReportStatus(id=ID2, kind="malware", app_id="fake", app_name="Fake Zalo", status="looking",
                                 created=1797000000.0)]
        view = self.view(mine=lambda: answered)
        view.refresh(seen=False)
        wait_for(lambda: not view.checking_reports)
        labels = self.labels(view)
        self.assertIn("Your reports", labels)
        for shown in ("Zalo", "Fake Zalo", "Fixed", "Being looked at"):
            self.assertIn(shown, labels)
        self.assertTrue(any("Đã sửa trong App Center 1.4.1" in text for text in labels), labels)
        self.assertTrue(any(text.startswith("Does not install") for text in labels), labels)
        self.assertEqual(2, self.seen[-1])            # not on the screen: the sidebar counts the news
        view.refresh()
        wait_for(lambda: not view.checking_reports)
        self.assertEqual(0, self.seen[-1])
        self.assertEqual([], ReportStore.load().unseen())

    def test_signed_in_the_account_s_reports_come_and_go(self) -> None:
        from caramos_app_center.ui.account import AccountState

        state = AccountState(http=lambda *a, **k: self.fail("the token is good"))
        other = [ReportStatus(id=ID2, kind="wrong_info", app_id="wps", app_name="WPS Office", status="fixed",
                              reply="Đã sửa mô tả", created=5.0)]
        view = self.view(mine=lambda: [replace(r, account=LAN) for r in other], account_state=state)
        self.assertNotIn("Your reports", self.labels(view))
        state.set(member())
        wait_for(lambda: "WPS Office" in self.labels(view))
        self.assertIn(("tok-1", LAN), self.asked)
        self.assertTrue(any("from another computer\nCaramOS team: Đã sửa mô tả" in text for text in self.labels(view)),
                        self.labels(view))
        state.set(None)
        self.assertNotIn("WPS Office", self.labels(view))


@NEEDS_DISPLAY
class ReportOnPagesTests(Temp):
    """Báo cáo app on every app page: the catalog's, Flathub's, the apps site's and the Ubuntu archive's, Installed."""

    def test_catalog_pages(self) -> None:
        # The catalog's app page (Find apps, and the page an install link opens there).
        from caramos_app_center.ui.detail import detail_content

        reported = []
        app = ANY_APP
        page = detail_content(app, None, on_report=lambda: reported.append(app.id))
        self.click(page, "Report this app")
        self.assertEqual([app.id], reported)

    def test_site_pages_report_through_their_action(self) -> None:
        from caramos_app_center.apps_api import SiteAppDetail
        from caramos_app_center.ui.site_detail import SiteDetailPage

        actions = []
        for site in (KRITA, site_app("gparted", "GParted", apt_package="gparted", desktop_id="gparted.desktop")):
            page = SiteDetailPage(SiteAppDetail(site, ()), installed=False, on_action=actions.append)
            self.window(page)
            self.click(page, "Report this app")
        self.assertEqual(["report", "report"], actions)

    def test_the_window_turns_each_page_into_its_subject(self) -> None:
        from caramos_app_center.ui import window

        opened = []
        stub = SimpleNamespace(report_app=lambda subject, **failure: opened.append((subject, failure)))
        window.MainWindow._site_app_action(stub, KRITA, "report")
        gimp = flathub_app("org.gimp.GIMP", name="GIMP", summary="", size_mb=1)
        window.MainWindow._store_action(stub, gimp, "report")
        self.assertEqual([("org.kde.krita", "flatpak"), ("org.gimp.GIMP", "flatpak")],
                         [(s.app_id, s.source) for s, _failure in opened])


@NEEDS_DISPLAY
class FailureHooksTests(Temp):
    """Báo lỗi cho nhóm CaramOS on the failures of the picker and of Find apps; the logs the App Center keeps."""

    def stub(self, **extra):
        from caramos_app_center.ui import window

        self.reported, self.helped = [], []
        values = dict(last_logs={"zalo": ["Unpacking zalo", "dpkg: error"]}, last_reasons={}, last_codes={}, catalog=CATALOG,
                      catalog_launcher=lambda app: "",
                      report_app=lambda subject, **failure: self.reported.append((subject, failure)),
                      _ask_for_help=lambda action, results, **kwargs: self.helped.append(action))
        values.update(extra)
        stub = SimpleNamespace(**values)
        stub._report_failure = lambda app, action, results: window.MainWindow._report_failure(stub, app, action,
                                                                                             results)
        return stub

    def zalo(self):
        return replace(ANY_APP, id="zalo", name="Zalo", method="deb")

    def test_a_failed_install_toast_reports(self) -> None:
        from caramos_app_center import problem
        from caramos_app_center.ui import window

        stub = self.stub()
        for helped in (True, False):
            with self.subTest(helped=helped), patch.object(problem, "help_available", lambda: helped):
                self.reported.clear()
                toast = window.MainWindow._result_toast(stub, self.zalo(), "install", {"zalo": (False, "dpkg failed")})
                self.assertEqual("Report", toast.get_button_label())
                toast.emit("button-clicked")
                (subject, failure), = self.reported
                self.assertEqual(("zalo", "deb"), (subject.app_id, subject.source))
                self.assertEqual(("install", "install", "dpkg failed", ["Unpacking zalo", "dpkg: error"]),
                                 (failure["kind"], failure["action"], failure["error"], failure["lines"]))
                self.assertEqual(helped, failure["on_help"] is not None)
        ok = window.MainWindow._result_toast(stub, self.zalo(), "install", {"zalo": (True, "")})
        self.assertIsNone(ok.get_button_label())

    def test_the_done_page_reports_each_app_that_failed(self) -> None:
        from caramos_app_center.ui import window

        stub = self.stub()
        apps = [self.zalo(), replace(ANY_APP, id="wps", name="WPS Office")]
        listbox = window.MainWindow._failed_list(stub, apps, {"zalo": (False, "x"), "wps": (False, "y")})
        self.window(listbox)
        self.assertEqual(2, self.buttons(listbox).count("Report"))
        self.click(listbox, "Report")
        self.assertEqual([("zalo", "install", "x")],
                         [(s.app_id, f["action"], f["error"]) for s, f in self.reported])

    def test_the_app_center_keeps_what_an_app_printed_when_it_opened_it(self) -> None:
        from caramos_app_center.ui import window

        launched = []

        class Info:
            def launch_uris_as_manager_with_fds(self, uris, context, flags, setup, setup_data, pid, pid_data, stdin,
                                                stdout, stderr):
                launched.append((stdin, stdout == stderr))
                os.write(stdout, b"zalo: cannot open display\n")
                return True

        toasts = []
        stub = SimpleNamespace(toasts=SimpleNamespace(add_toast=lambda toast: toasts.append(toast.get_title())))
        with patch.object(window, "_desktop_app", lambda desktop_id: Info()):
            window.MainWindow._launch(stub, "zalo.desktop")
        self.assertEqual([(-1, True)], launched)
        self.assertEqual(["zalo: cannot open display"], app_logs.launch_tail(("zalo.desktop",)))
        self.assertEqual([], toasts)
