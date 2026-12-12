"""The member's account on the apps site: sign in, the kept token, suggesting an app, backups (account.py), and its
window parts (ui/account.py, Help others find in ui/requests.py)."""

from __future__ import annotations

import io
import json
import os
import stat
import tempfile
import time
import unittest
import urllib.error
from dataclasses import replace
from pathlib import Path
from unittest.mock import patch

from caramos_app_center import account, applist
from caramos_app_center.account import Account, AccountError, Backup
from caramos_app_center.app_requests import OpenRequest
from test_search_view import NEEDS_DISPLAY, GtkCase, site_app, wait_for

API = "https://apps-api.vietnamlinuxfamily.net/api"
ID1 = "a" * 32
ID2 = "b" * 32
USER = {"id": "u1", "email": "lan@example.com", "display_name": "Lan  Anh", "role": "user", "email_verified": True}


class FakeSite:
    """The apps site: answers by (method, path), and what was asked."""

    def __init__(self, answers=None, error: AccountError | None = None) -> None:
        self.answers = answers or {}
        self.error = error
        self.calls: list[tuple[str, str, dict | None, str]] = []

    def __call__(self, method: str, url: str, body: dict | None = None, token: str = "") -> object:
        self.calls.append((method, url.removeprefix(API), body, token))
        if self.error is not None:
            raise self.error
        answer = self.answers.get((method, url.removeprefix(API).split("?")[0]))
        if isinstance(answer, Exception):
            raise answer
        return answer


def signed_in(name="Lan Anh", verified=True, saved=None) -> Account:
    return Account(token="tok-1", email="lan@example.com", name=name, verified=verified,
                   saved=time.time() if saved is None else saved)


class TempHome(unittest.TestCase):
    def setUp(self) -> None:
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        env = patch.dict(os.environ, {"XDG_CONFIG_HOME": folder.name}, clear=False)
        env.start()
        self.addCleanup(env.stop)
        os.environ.pop("CARAMOS_APP_CENTER_REQUESTS_API", None)
        self.path = Path(folder.name) / "caramos-app-center" / "account.json"


class SignInTests(TempHome):
    def test_signs_in_with_the_email_and_password_and_keeps_only_the_token(self) -> None:
        site = FakeSite({("POST", "/auth/login"): {"token": "tok-1", "user": USER}})
        member = account.sign_in(" lan@example.com ", "mật khẩu", http=site, now=100.0)
        self.assertEqual([("POST", "/auth/login", {"email": "lan@example.com", "password": "mật khẩu"}, "")],
                         site.calls)
        self.assertEqual(Account("tok-1", "lan@example.com", "Lan Anh", True, 100.0), member)
        account.save(replace(member, saved=time.time()))
        self.assertEqual(account.account_file(), self.path)
        self.assertEqual(0o600, stat.S_IMODE(self.path.stat().st_mode))
        self.assertNotIn("mật khẩu", self.path.read_text(encoding="utf-8"))
        self.assertEqual("tok-1", account.load().token)
        account.forget()
        self.assertIsNone(account.load())

    def test_nothing_is_sent_without_an_email_and_a_password(self) -> None:
        site = FakeSite()
        for email, password in (("", "x"), ("lan", "x"), ("lan@example.com", "")):
            with self.assertRaises(AccountError):
                account.sign_in(email, password, http=site)
        self.assertEqual([], site.calls)

    def test_old_tokens_and_broken_files_are_not_signed_in(self) -> None:
        account.save(signed_in(saved=time.time() - 8 * 24 * 60 * 60))
        self.assertIsNone(account.load())
        self.path.write_text("{broken", encoding="utf-8")
        self.assertIsNone(account.load())
        self.path.write_text(json.dumps({"format": 1, "token": "", "email": "x@y.z", "name": ""}), encoding="utf-8")
        self.assertIsNone(account.load())

    def test_the_token_is_traded_once_a_day(self) -> None:
        site = FakeSite({("POST", "/auth/refresh"): {"token": "tok-2", "user": {**USER, "email_verified": False}}})
        member = signed_in(saved=1000.0)
        self.assertIs(member, account.refreshed(member, http=site, now=1000.0 + 60))
        self.assertEqual([], site.calls)
        fresh = account.refreshed(member, http=site, now=1000.0 + account.REFRESH_EVERY + 1)
        self.assertEqual([("POST", "/auth/refresh", {}, "tok-1")], site.calls)
        self.assertEqual(("tok-2", False), (fresh.token, fresh.verified))

    def test_errors_have_kinds(self) -> None:
        cases = [(401, "", "", "wrong"), (401, "", "tok", "expired"), (403, "email_unverified", "tok", "unverified"),
                 (403, "", "tok", "refused"), (429, "too_soon", "tok", "rate-limited"), (404, "", "tok", "not-found"),
                 (500, "", "tok", "refused")]
        for status, code, token, kind in cases:
            error = urllib.error.HTTPError("u", status, "x", {}, io.BytesIO(json.dumps({"code": code}).encode()))
            with patch("urllib.request.urlopen", side_effect=error), self.assertRaises(AccountError) as caught:
                account._http("POST", "https://example.org/x", {}, token)
            self.assertEqual(kind, caught.exception.kind, (status, code, token))
        with patch("urllib.request.urlopen", side_effect=urllib.error.URLError("down")), \
                self.assertRaises(AccountError) as caught:
            account._http("GET", "https://example.org/x")
        self.assertEqual("network", caught.exception.kind)

    def test_the_token_goes_in_the_authorization_header(self) -> None:
        seen = []

        class Answer(io.BytesIO):
            def __enter__(self):
                return self

            def __exit__(self, *args):
                return False

        def urlopen(request, timeout):
            seen.append((request.get_method(), request.get_header("Authorization"), request.data))
            return Answer(b'{"ok": true}')

        with patch("urllib.request.urlopen", urlopen):
            self.assertEqual({"ok": True}, account._http("DELETE", "https://example.org/x", None, "tok-1"))
        self.assertEqual([("DELETE", "Bearer tok-1", None)], seen)


class SiteTests(TempHome):
    def test_suggest_sends_the_apps_slug_for_the_request(self) -> None:
        site = FakeSite({("POST", f"/installers/requests/{ID1}/suggest"): {"software": {"slug": "canva"}}})
        account.suggest(signed_in(), ID1, "libreoffice", http=site)
        self.assertEqual([("POST", f"/installers/requests/{ID1}/suggest", {"app_id": "libreoffice"}, "tok-1")],
                         site.calls)
        for request_id, slug in (("../x", "libreoffice"), (ID1, "Libre Office"), (ID1, "../x")):
            with self.assertRaises(AccountError):
                account.suggest(signed_in(), request_id, slug, http=site)
        self.assertEqual(1, len(site.calls))

    def test_backups_list_read_save_and_delete(self) -> None:
        content = {"format": "caramos-apps", "version": 1, "exported": "2026-12-12T09:00:00", "caramos": "1.5.4.7",
                   "edition": "cinnamon", "catalog": ["chitup-office"], "flathub": ["org.gimp.GIMP"], "apt": []}
        row = {"id": ID1, "label": "May  ke toan", "edition": "cinnamon", "caramos": "1.5.4.7", "app_count": 2,
               "created_at": "2026-12-12 02:34:35"}
        site = FakeSite({("GET", "/backups"): {"backups": [row, {"id": "bad"}, "x"]},
                         ("GET", f"/backups/{ID1}"): {"backup": {**row, "content": content}},
                         ("POST", "/backups"): {"backup": row},
                         ("DELETE", f"/backups/{ID1}"): {"ok": True}})
        member = signed_in()
        expected = Backup(ID1, "May ke toan", 2, "cinnamon", "1.5.4.7", "2026-12-12 02:34:35")
        self.assertEqual([expected], account.backups(member, http=site))
        text = account.backup_text(member, ID1, http=site)
        self.assertEqual(["chitup-office"], applist.parse_list(text).catalog)
        self.assertEqual(expected, account.save_backup(member, " May  ke toan ", content, http=site))
        self.assertEqual(("POST", "/backups", {"label": "May ke toan", "content": content}, "tok-1"), site.calls[2])
        account.delete_backup(member, ID1, http=site)
        self.assertEqual(("DELETE", f"/backups/{ID1}", None, "tok-1"), site.calls[3])
        with self.assertRaises(AccountError):
            account.backup_text(member, "../x", http=site)


@NEEDS_DISPLAY
class AccountUiTests(GtkCase, TempHome):
    def setUp(self) -> None:
        GtkCase.setUp(self)
        TempHome.setUp(self)

    def state(self, site: FakeSite, member: Account | None = None):
        from caramos_app_center.ui.account import AccountState

        if member is not None:
            account.save(member)
        state = AccountState(http=site)
        self.changes = []
        state.connect(self.changes.append)
        return state

    def test_run_trades_an_old_token_quietly_and_signs_out_when_the_site_says_so(self) -> None:
        site = FakeSite({("POST", "/auth/refresh"): {"token": "tok-2", "user": USER}})
        state = self.state(site, signed_in(saved=time.time() - account.REFRESH_EVERY - 5))
        results = []
        state.run(lambda member: member.token, lambda value, error: results.append((value, error)))
        wait_for(lambda: results)
        self.assertEqual([("tok-2", None)], results)
        self.assertEqual("tok-2", account.load().token)
        self.assertEqual([], self.changes)   # only the token changed

        site.error = AccountError("expired")
        state.account = replace(state.account, saved=0.0)
        state.run(lambda member: member.token, lambda value, error: results.append((value, error)))
        wait_for(lambda: len(results) == 2)
        self.assertEqual("expired", results[1][1].kind)
        self.assertEqual([None], self.changes)
        self.assertIsNone(account.load())

    def test_sign_in_dialog_signs_in_or_says_why_not(self) -> None:
        from caramos_app_center.ui.account import SignInDialog

        state = self.state(FakeSite())
        answers = [AccountError("wrong"), signed_in()]
        tried = []

        def sign_in(email, password, http):
            tried.append((email, password))
            answer = answers.pop(0)
            if isinstance(answer, Exception):
                raise answer
            return answer

        done = []
        dialog = SignInDialog(state, on_signed_in=done.append, sign_in=sign_in)
        self.assertFalse(dialog.button.get_sensitive())
        dialog.email.set_text("lan@example.com")
        dialog.password.set_text("sai")
        dialog.button.emit("clicked")
        wait_for(lambda: dialog.error.get_visible())
        self.assertEqual("The email or the password is not right.", dialog.error.get_label())
        self.assertEqual("", dialog.password.get_text())
        dialog.password.set_text("đúng")
        dialog.button.emit("clicked")
        wait_for(lambda: done)
        self.assertEqual([("lan@example.com", "sai"), ("lan@example.com", "đúng")], tried)
        self.assertEqual("tok-1", state.account.token)
        self.assertEqual("tok-1", account.load().token)
        for row in (dialog.email, dialog.password):   # Telex would put tone marks in them
            self.assertEqual("gtk-im-context-simple", row.get_delegate().get_property("im-module"))
        self.assertIn("Create an account", self.buttons(dialog.get_child()))
        self.assertIn("Forgot the password?", self.buttons(dialog.get_child()))

    def test_the_sidebar_button_shows_who_is_signed_in_and_signs_out(self) -> None:
        from caramos_app_center.ui.account import AccountButton

        state = self.state(FakeSite())
        button = AccountButton(state)
        window = self.Gtk.Window(child=button)
        self.addCleanup(window.destroy)
        self.assertEqual("Sign in", button.title.get_label())
        state.set(signed_in(verified=False))
        self.assertEqual(("Lan Anh", "lan@example.com"), (button.title.get_label(), button.subtitle.get_label()))
        box = button._account_box(state.account)
        self.assertIn("Send the confirmation email again", self.buttons(box))
        self.click(box, "Sign out")
        self.assertIsNone(state.account)
        self.assertEqual("Sign in", button.title.get_label())
        self.assertIsNone(account.load())


@NEEDS_DISPLAY
class HelpOthersFindTests(GtkCase, TempHome):
    def setUp(self) -> None:
        GtkCase.setUp(self)
        TempHome.setUp(self)

    def view(self, site: FakeSite, member: Account | None, search=None):
        from caramos_app_center.app_requests import Store
        from caramos_app_center.ui.account import AccountState
        from caramos_app_center.ui.requests import RequestsView

        if member is not None:
            account.save(member)
        self.state = AccountState(http=site)
        self.toasts = []
        canva = OpenRequest(id=ID2, name="Canva", ask_count=2, notes=("slide cho lớp",))
        view = RequestsView(on_install=lambda link: None, on_seen=lambda n: None,
                            store=Store(self.path.with_name("app-requests.json")),
                            statuses=lambda ids: {}, open_requests=lambda skip=(): [canva],
                            account_state=self.state, search_apps=search or (lambda query: []),
                            on_toast=self.toasts.append)
        window = self.Gtk.Window(child=view)
        self.addCleanup(window.destroy)
        view.refresh()
        wait_for(lambda: view.others is not None)
        return view

    def test_signed_out_there_is_a_sign_in_button_and_suggest_asks_to_sign_in(self) -> None:
        view = self.view(FakeSite(), None)
        self.assertIn("Sign in", self.buttons(view))
        self.assertTrue(any("Sign in with your apps site account, then press Suggest." in t for t in self.labels(view)))
        asked = []
        with patch("caramos_app_center.ui.requests.ask_sign_in",
                   lambda parent, state, reason="", then=None: asked.append((reason, then))):
            self.click(view, "Suggest")
        self.assertEqual(1, len(asked))
        self.assertIn("Canva", asked[0][0])
        self.state.set(signed_in())
        self.assertNotIn("Sign in", self.buttons(view))

    def test_signed_in_suggest_picks_an_app_of_the_site_and_sends_it(self) -> None:
        from caramos_app_center.ui.requests import SuggestDialog

        app = site_app("libreoffice", "LibreOffice Impress")
        site = FakeSite({("POST", f"/installers/requests/{ID2}/suggest"): {"software": {"slug": "canva"}}})
        searched = []
        view = self.view(site, signed_in(verified=False), search=lambda q: searched.append(q) or [app])
        shown = []
        with patch.object(SuggestDialog, "present", lambda dialog, parent: shown.append(dialog)):
            self.click(view, "Suggest")
        dialog = shown[0]
        self.assertTrue(any("What they use it for: slide cho lớp" == t for t in self.labels(dialog.get_child())))
        # Lotus holds the word being typed as the preedit: the box's text has it only once committed.
        dialog.entry.get_delegate().emit("preedit-changed", "impress")
        wait_for(lambda: dialog.results.get_visible())
        self.assertEqual(["impress"], searched)
        row = dialog.results.get_row_at_index(0)
        dialog.results.emit("row-activated", row)
        wait_for(lambda: self.toasts)
        self.assertEqual([("POST", f"/installers/requests/{ID2}/suggest", {"app_id": "libreoffice"}, "tok-1")],
                         site.calls)
        self.assertEqual(["Suggested LibreOffice Impress for Canva. Thank you!"], self.toasts)
        self.assertTrue(self.state.account.verified)

    def test_an_unconfirmed_email_is_said_with_a_way_to_resend(self) -> None:
        from caramos_app_center.ui.requests import SuggestDialog

        app = site_app("libreoffice", "LibreOffice")
        site = FakeSite({("POST", f"/installers/requests/{ID2}/suggest"): AccountError("unverified"),
                         ("POST", "/auth/resend-verification"): {"message": "Verification email sent"}})
        view = self.view(site, signed_in(verified=False), search=lambda q: [app])
        shown = []
        with patch.object(SuggestDialog, "present", lambda dialog, parent: shown.append(dialog)):
            self.click(view, "Suggest")
        dialog = shown[0]
        dialog.entry.set_text("libre")
        wait_for(lambda: dialog.results.get_visible())
        dialog.results.emit("row-activated", dialog.results.get_row_at_index(0))
        wait_for(lambda: dialog.resend.get_visible())
        self.assertEqual("Confirm your email first: open the link the apps site sent you.", dialog.status.get_label())
        dialog.resend.emit("clicked")
        wait_for(lambda: dialog.status.get_label().startswith("Sent."))
        self.assertEqual(("POST", "/auth/resend-verification", {"locale": "vi"}, "tok-1"), site.calls[-1])



@NEEDS_DISPLAY
class BackUpToAccountTests(GtkCase, TempHome):
    """Back up apps, In your account (owner 2026-12-12): the app list kept in the member's account."""

    ROW = {"id": ID1, "label": "may-ke-toan", "edition": "xfce", "caramos": "1.5.4.7", "app_count": 3,
           "created_at": "2026-12-12 02:34:35"}

    def setUp(self) -> None:
        GtkCase.setUp(self)
        TempHome.setUp(self)

    def view(self, site: FakeSite, member: Account | None):
        from caramos_app_center.ui.account import AccountState
        from caramos_app_center.ui.listspage import ListsView

        if member is not None:
            account.save(member)
        self.state = AccountState(http=site)
        self.backed_up, self.installed = [], []
        view = ListsView(account_state=self.state, on_back_up=lambda done: self.backed_up.append(done),
                         on_install=self.installed.append)
        window = self.Gtk.Window(child=view)
        self.addCleanup(window.destroy)
        view.refresh()
        return view

    def test_signed_out_the_part_says_what_it_does_and_signs_in(self) -> None:
        site = FakeSite()
        view = self.view(site, None)
        self.assertIn("Sign in", self.buttons(view))
        self.assertTrue(any(t.startswith("Sign in with your account on the VNLF apps site to keep the backup there")
                            for t in self.labels(view)))
        self.assertEqual([], site.calls)
        site.answers[("GET", "/backups")] = {"backups": [self.ROW]}
        self.state.set(signed_in())
        wait_for(lambda: view.backups is not None)
        self.assertNotIn("Sign in", self.buttons(view))
        self.assertIn("may-ke-toan", self.labels(view))

    def test_the_backups_of_the_account_install_and_delete(self) -> None:
        content = {"format": "caramos-apps", "version": 1, "exported": "2026-12-12T09:00:00", "caramos": "1.5.4.7",
                   "edition": "xfce", "catalog": ["chitup-office"], "flathub": [], "apt": ["gparted"]}
        site = FakeSite({("GET", "/backups"): {"backups": [self.ROW]},
                         ("GET", f"/backups/{ID1}"): {"backup": {**self.ROW, "content": content}},
                         ("DELETE", f"/backups/{ID1}"): {"ok": True}})
        view = self.view(site, signed_in())
        wait_for(lambda: view.backups is not None)
        labels = self.labels(view)
        self.assertTrue(any(t.startswith("3 apps · ") and t.endswith(" · CaramOS 1.5.4.7 Xfce") for t in labels),
                        labels)
        self.assertTrue(any("lan@example.com, newest first" in t for t in labels))
        self.click(view, "Install…")
        wait_for(lambda: self.installed)
        self.assertEqual(["chitup-office"], applist.parse_list(self.installed[0]).catalog)
        view._really_delete(view.backups[0])
        wait_for(lambda: ("DELETE", f"/backups/{ID1}", None, "tok-1") in site.calls)
        wait_for(lambda: site.calls[-1] == ("GET", "/backups", None, "tok-1") and not view.loading)

    def test_back_up_runs_the_windows_backup_then_asks_the_list_again(self) -> None:
        site = FakeSite({("GET", "/backups"): {"backups": []}})
        view = self.view(site, signed_in())
        wait_for(lambda: view.backups is not None)
        self.assertTrue(any(t == "No backup in the account lan@example.com yet." for t in self.labels(view)))
        self.click(view, "Back up")
        self.assertEqual(1, len(self.backed_up))
        self.assertIn("Backing up…", self.buttons(view))
        asked = len(site.calls)
        self.backed_up[0]()
        wait_for(lambda: len(site.calls) > asked and not view.loading)
        self.assertIn("Back up", self.buttons(view))

    def test_the_window_saves_the_scan_as_the_backup(self) -> None:
        from caramos_app_center.ui.account import AccountState
        from caramos_app_center.ui.applist_actions import AppListActions

        content = {"format": "caramos-apps", "version": 1, "catalog": ["chitup-office"], "flathub": [], "apt": []}
        site = FakeSite({("POST", "/backups"): {"backup": self.ROW}})
        account.save(signed_in())
        state = AccountState(http=site)
        toasts, done = [], []

        class Inventory:
            inventory = type("Scan", (), {"entries": ()})()
            loading = False

        window = type("Window", (), {"inventory": Inventory(),
                                     "toasts": type("T", (), {"add_toast": lambda self, t: toasts.append(
                                         t.get_title())})()})()
        actions = AppListActions(window)
        with patch("caramos_app_center.applist_flow.export_document",
                   lambda entries, now, environ: (json.dumps(content), 1)), \
                patch("caramos_app_center.account.computer_name", lambda: "may-ke-toan"):
            actions.export_to_account(state, lambda: done.append(True))
            wait_for(lambda: done)
        self.assertEqual(("POST", "/backups", {"label": "may-ke-toan", "content": content, "app_count": 1}, "tok-1"),
                         site.calls[-1])
        self.assertEqual(["Backed up 1 app to your account."], toasts)

        # Nothing installed by the person: nothing is sent.
        site.calls.clear()
        empty = {**content, "catalog": []}
        with patch("caramos_app_center.applist_flow.export_document",
                   lambda entries, now, environ: (json.dumps(empty), 0)):
            actions.export_to_account(state, lambda: done.append(True))
            wait_for(lambda: len(toasts) == 2)
        self.assertEqual([], site.calls)
        self.assertTrue(toasts[1].startswith("Nothing to back up yet"))
        self.assertEqual(2, len(done))   # the page's button is not left at Backing up…



class AutoBackupTests(TempHome):
    """Back up automatically (owner 2026-12-12): auto_backup.py."""

    def test_the_switch_is_for_one_account_and_survives_a_new_token(self) -> None:
        from caramos_app_center import auto_backup

        self.assertFalse(auto_backup.is_on(auto_backup.load(), signed_in()))
        auto_backup.switched(True, signed_in())
        settings = auto_backup.load()
        self.assertTrue(auto_backup.is_on(settings, replace(signed_in(), token="tok-2")))
        self.assertFalse(auto_backup.is_on(settings, replace(signed_in(), email="khac@example.com")))
        self.assertFalse(auto_backup.is_on(settings, None))
        self.assertEqual(0o600, stat.S_IMODE(auto_backup.settings_file().stat().st_mode))
        auto_backup.saved(settings, "abc")
        self.assertEqual("abc", auto_backup.load().digest)
        auto_backup.switched(False, signed_in())
        self.assertEqual(auto_backup.Settings(False, "lan@example.com", ""), auto_backup.load())

    def test_the_device_is_a_hash_of_the_machine_id_and_the_digest_ignores_order_and_time(self) -> None:
        from caramos_app_center import auto_backup

        device = auto_backup.device_id(lambda: "d41d8cd98f00b204e9800998ecf8427e\n")
        self.assertRegex(device, "^[0-9a-f]{32}$")
        self.assertNotIn("d41d8cd98f00b204e9800998ecf8427e", device)
        self.assertEqual("", auto_backup.device_id(lambda: ""))
        self.assertEqual("", auto_backup.device_id(lambda: (_ for _ in ()).throw(OSError("no file"))))
        one = {"catalog": ["zalo", "ventoy"], "apt": ["gparted"], "exported": "2026-12-12T10:00", "caramos": "1.5.4"}
        two = {"catalog": ["ventoy", "zalo"], "flathub": [], "apt": ["gparted"], "exported": "2026-12-13T08:00"}
        self.assertEqual(auto_backup.digest(one), auto_backup.digest(two))
        self.assertNotEqual(auto_backup.digest(one), auto_backup.digest({**two, "apt": []}))
        self.assertFalse(auto_backup.has_apps({"catalog": [], "flathub": [], "apt": []}))

    def test_an_automatic_backup_sends_the_device(self) -> None:
        site = FakeSite({("POST", "/backups"): {"backup": {"id": ID1, "label": "may", "app_count": 1, "auto": True,
                                                           "created_at": "2026-12-12 03:00:00"}}})
        content = {"format": "caramos-apps", "version": 1, "catalog": ["ventoy"]}
        backup = account.save_backup(signed_in(), "may", content, app_count=1, device="d" * 32, http=site)
        self.assertTrue(backup.auto)
        self.assertEqual({"label": "may", "content": content, "app_count": 1, "auto": True, "device": "d" * 32},
                         site.calls[-1][2])


@NEEDS_DISPLAY
class AutoBackUpRunTests(GtkCase, TempHome):
    """The window's side: AppListActions.auto_back_up after a scan, and the switch on Back up apps."""

    CONTENT = {"format": "caramos-apps", "version": 1, "catalog": ["ventoy"], "flathub": [], "apt": []}

    def setUp(self) -> None:
        GtkCase.setUp(self)
        TempHome.setUp(self)

    def actions(self, site: FakeSite):
        from caramos_app_center.ui.account import AccountState
        from caramos_app_center.ui.applist_actions import AppListActions

        account.save(signed_in())
        self.state = AccountState(http=site)

        class Inventory:
            inventory = type("Scan", (), {"entries": ()})()
            loading = False

        window = type("Window", (), {"inventory": Inventory()})()
        return AppListActions(window)

    def run_once(self, actions, content) -> list:
        saved = []
        with patch("caramos_app_center.applist_flow.export_document",
                   lambda entries, now, environ: (json.dumps(content), 1)), \
                patch("caramos_app_center.auto_backup.device_id", lambda: "d" * 32), \
                patch("caramos_app_center.account.computer_name", lambda: "may"):
            actions.auto_back_up(self.state, on_saved=lambda: saved.append(True))
            wait_for(lambda: not actions.auto_running)
        return saved

    def test_it_saves_once_per_change_and_only_with_the_switch_on(self) -> None:
        from caramos_app_center import auto_backup

        row = {"id": ID1, "label": "may", "app_count": 1, "auto": True, "created_at": "2026-12-12 03:00:00"}
        site = FakeSite({("POST", "/backups"): {"backup": row}})
        actions = self.actions(site)
        self.assertEqual([], self.run_once(actions, self.CONTENT))   # the switch is off
        self.assertEqual([], site.calls)
        auto_backup.switched(True, signed_in())
        self.assertEqual([True], self.run_once(actions, self.CONTENT))
        self.assertEqual(("POST", "/backups"), site.calls[-1][:2])
        self.assertEqual((True, "d" * 32), (site.calls[-1][2]["auto"], site.calls[-1][2]["device"]))
        self.assertEqual([], self.run_once(actions, {**self.CONTENT, "exported": "later"}))   # the same apps
        self.assertEqual(1, len(site.calls))
        self.assertEqual([True], self.run_once(actions, {**self.CONTENT, "apt": ["gparted"]}))
        self.assertEqual(2, len(site.calls))
        self.assertEqual([], self.run_once(actions, {**self.CONTENT, "catalog": []}))   # nothing installed: kept
        self.assertEqual(2, len(site.calls))

    def test_a_failure_is_quiet_and_tried_again_next_time(self) -> None:
        from caramos_app_center import auto_backup

        site = FakeSite({("POST", "/backups"): AccountError("network")})
        actions = self.actions(site)
        auto_backup.switched(True, signed_in())
        self.assertEqual([], self.run_once(actions, self.CONTENT))
        self.assertEqual("", auto_backup.load().digest)
        site.answers[("POST", "/backups")] = {"backup": {"id": ID1, "label": "may", "app_count": 1, "auto": True,
                                                         "created_at": "2026-12-12 03:00:00"}}
        self.assertEqual([True], self.run_once(actions, self.CONTENT))

    def test_the_switch_on_back_up_apps(self) -> None:
        from caramos_app_center import auto_backup
        from caramos_app_center.ui.account import AccountState
        from caramos_app_center.ui.listspage import ListsView

        account.save(signed_in())
        auto = {**{"id": ID2, "label": "may", "edition": "xfce", "caramos": "1.5.4.7", "app_count": 2,
                   "created_at": "2026-12-12 03:00:00"}, "auto": True}
        site = FakeSite({("GET", "/backups"): {"backups": [auto]}})
        state = AccountState(http=site)
        turned = []
        view = ListsView(account_state=state, on_back_up=lambda done: None, on_install=lambda text: None,
                         on_auto=turned.append)
        window = self.Gtk.Window(child=view)
        self.addCleanup(window.destroy)
        view.refresh()
        wait_for(lambda: view.backups is not None)
        self.assertFalse(view.auto_row.get_active())
        self.assertTrue(any(t.startswith("Automatic · 2 apps · ") for t in self.labels(view)), self.labels(view))
        view.auto_row.set_active(True)
        self.assertEqual([True], turned)
        auto_backup.switched(True, signed_in())
        view._draw()
        self.assertTrue(view.auto_row.get_active())


if __name__ == "__main__":
    unittest.main()
