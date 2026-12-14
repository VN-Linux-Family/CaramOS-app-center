"""The member's account on the apps site: sign in, the kept token, suggesting an app, backups (account.py), and its
window parts (ui/account.py, Help others find in ui/requests.py)."""

from __future__ import annotations

import base64
import hashlib
import io
import json
import os
import stat
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import replace
from pathlib import Path
from unittest.mock import patch

import display_lock  # noqa: F401 - one test run at a time on this X server (display_lock.py)
from caramos_app_center import account, applist
from caramos_app_center.account import Account, AccountError, Backup
from caramos_app_center.app_requests import OpenRequest
from test_search_view import NEEDS_DISPLAY, GtkCase, site_app, wait_for

API = "https://apps-api.vietnamlinuxfamily.net/api"
ISSUER = "https://id.vietnamlinuxfamily.net"
ID1 = "a" * 32
ID2 = "b" * 32


def b64(data: dict) -> str:
    return base64.urlsafe_b64encode(json.dumps(data).encode()).decode().rstrip("=")


def id_token(**claims) -> str:
    """An id token as VNLF ID's token endpoint gives it (the App Center reads it over TLS, without the signature)."""

    body = {"iss": ISSUER, "aud": "caramos-app-center", "sub": "u1", "email": "lan@example.com",
            "email_verified": True, "name": "Lan  Anh", "preferred_username": "lan_anh", **claims}
    return f"{b64({'alg': 'ES256'})}.{b64(body)}.sig"


def tokens(access="tok-1", refresh="ref-1", **claims) -> dict:
    return {"access_token": access, "refresh_token": refresh, "id_token": id_token(**claims), "token_type": "Bearer",
            "expires_in": 900, "scope": account.SCOPE}


class FakeSite:
    """The apps site and VNLF ID: answers by (method, path), and what was asked."""

    def __init__(self, answers=None, error: AccountError | None = None) -> None:
        self.answers = answers or {}
        self.error = error
        self.calls: list[tuple[str, str, dict | None, str]] = []

    def __call__(self, method: str, url: str, body: dict | None = None, token: str = "", form: bool = False) -> object:
        path = url.removeprefix(API).removeprefix(ISSUER)
        self.calls.append((method, path, body, token))
        if self.error is not None:
            raise self.error
        answer = self.answers.get((method, path.split("?")[0]))
        if isinstance(answer, Exception):
            raise answer
        return answer


def signed_in(name="Lan Anh", verified=True, saved=None, expires=None) -> Account:
    now = time.time() if saved is None else saved
    return Account(token="tok-1", email="lan@example.com", name=name, verified=verified, saved=now,
                   refresh="ref-1", expires=now + 900 if expires is None else expires, username="lan_anh")


class TempHome(unittest.TestCase):
    def setUp(self) -> None:
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        env = patch.dict(os.environ, {"XDG_CONFIG_HOME": folder.name}, clear=False)
        env.start()
        self.addCleanup(env.stop)
        os.environ.pop("CARAMOS_APP_CENTER_REQUESTS_API", None)
        os.environ.pop(account.ISSUER_OVERRIDE, None)
        self.path = Path(folder.name) / "caramos-app-center" / "account.json"


class SignInTests(TempHome):
    def test_signs_in_with_vnlf_id_and_keeps_only_the_tokens(self) -> None:
        site = FakeSite({("POST", "/token"): tokens()})
        member = account.sign_in(" lan_anh ", "mật khẩu", http=site, now=100.0)
        self.assertEqual([("POST", "/token", {"grant_type": "password", "client_id": "caramos-app-center",
                                              "username": "lan_anh", "password": "mật khẩu",
                                              "scope": "openid email profile offline_access"}, "")], site.calls)
        self.assertEqual(Account("tok-1", "lan@example.com", "Lan Anh", True, 100.0, "ref-1", 1000.0, "lan_anh"), member)
        account.save(member)
        self.assertEqual(account.account_file(), self.path)
        self.assertEqual(0o600, stat.S_IMODE(self.path.stat().st_mode))
        self.assertNotIn("mật khẩu", self.path.read_text(encoding="utf-8"))
        self.assertEqual(("tok-1", "ref-1"), (account.load().token, account.load().refresh))
        account.forget()
        self.assertIsNone(account.load())

    def test_nothing_is_sent_without_a_name_and_a_password(self) -> None:
        site = FakeSite()
        for login, password in (("", "x"), ("lan anh", "x"), ("lan@example.com", ""), ("x" * 321, "x")):
            with self.assertRaises(AccountError):
                account.sign_in(login, password, http=site)
        self.assertEqual([], site.calls)

    def test_an_id_token_for_someone_else_is_refused(self) -> None:
        for claims in ({"iss": "https://evil.example"}, {"aud": "apps-site"}, {"email": None}):
            site = FakeSite({("POST", "/token"): tokens(**claims)})
            with self.assertRaises(AccountError) as caught:
                account.sign_in("lan_anh", "x", http=site)
            self.assertEqual("refused", caught.exception.kind, claims)

    def test_old_files_and_broken_files_are_not_signed_in(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.path.write_text(json.dumps({"format": 1, "token": "t", "email": "x@y.z", "name": "", "saved": time.time()}),
                             encoding="utf-8")
        self.assertIsNone(account.load())      # the apps site's own tokens (before VNLF ID)
        self.path.write_text("{broken", encoding="utf-8")
        self.assertIsNone(account.load())
        account.save(replace(signed_in(), refresh=""))
        self.assertIsNone(account.load())

    def test_the_access_token_is_renewed_a_minute_before_it_runs_out(self) -> None:
        site = FakeSite({("POST", "/token"): tokens("tok-2", "ref-2", email_verified=False)})
        member = signed_in(saved=1000.0)
        self.assertIs(member, account.refreshed(member, http=site, now=1000.0 + 800))
        self.assertEqual([], site.calls)
        fresh = account.refreshed(member, http=site, now=1000.0 + 850)
        self.assertEqual([("POST", "/token", {"grant_type": "refresh_token", "client_id": "caramos-app-center",
                                              "refresh_token": "ref-1"}, "")], site.calls)
        self.assertEqual(("tok-2", "ref-2", False), (fresh.token, fresh.refresh, fresh.verified))
        self.assertIsNot(fresh, account.refreshed(fresh, http=site, now=1000.0 + 860, force=True))

    def test_a_refresh_token_vnlf_id_no_longer_takes_signs_out(self) -> None:
        site = FakeSite(error=AccountError("wrong"))
        with self.assertRaises(AccountError) as caught:
            account.refreshed(signed_in(saved=0.0), http=site, now=10_000.0)
        self.assertEqual("expired", caught.exception.kind)

    def test_signed_in_now_renews_and_keeps_the_tokens_for_a_process_without_the_window(self) -> None:
        site = FakeSite({("POST", "/token"): tokens("tok-2", "ref-2")})
        self.assertIsNone(account.signed_in_now(http=site))
        account.save(signed_in())
        self.assertEqual("tok-1", account.signed_in_now(http=site).token)     # still good: as it is
        self.assertEqual([], site.calls)
        account.save(signed_in(expires=time.time() + 10))
        self.assertEqual("tok-2", account.signed_in_now(http=site).token)
        self.assertEqual(("tok-2", "ref-2"), (account.load().token, account.load().refresh))
        self.assertEqual(["ref-1"], [c[2]["refresh_token"] for c in site.calls])
        self.assertEqual(0o600, stat.S_IMODE(os.stat(self.path.with_name(".account.lock")).st_mode))

    def test_errors_have_kinds(self) -> None:
        cases = [(401, {"error": "x"}, "", False, "wrong"), (401, {}, "tok", False, "expired"),
                 (401, {"code": "email_taken"}, "tok", False, "refused"),
                 (403, {"code": "email_unverified"}, "tok", False, "unverified"),
                 (403, {}, "tok", False, "refused"), (429, {"code": "too_soon"}, "tok", False, "rate-limited"),
                 (404, {}, "tok", False, "not-found"), (500, {}, "tok", False, "refused"),
                 (400, {"error": "invalid_grant"}, "", True, "wrong"),
                 (400, {"error": "interaction_required"}, "", True, "browser"),
                 (429, {"error": "too_many_attempts"}, "", True, "rate-limited"),
                 (503, {"error": "temporarily_unavailable"}, "", True, "unavailable"),
                 (400, {"error": "invalid_scope"}, "", True, "refused")]
        for status, body, token, form, kind in cases:
            error = urllib.error.HTTPError("u", status, "x", {}, io.BytesIO(json.dumps(body).encode()))
            with patch("urllib.request.urlopen", side_effect=error), self.assertRaises(AccountError) as caught:
                account._http("POST", "https://example.org/x", {}, token, form=form)
            self.assertEqual(kind, caught.exception.kind, (status, body, token, form))
        with patch("urllib.request.urlopen", side_effect=urllib.error.URLError("down")), \
                self.assertRaises(AccountError) as caught:
            account._http("GET", "https://example.org/x")
        self.assertEqual("network", caught.exception.kind)

    def test_the_token_goes_in_the_authorization_header_and_forms_are_encoded(self) -> None:
        seen = []

        class Answer(io.BytesIO):
            def __enter__(self):
                return self

            def __exit__(self, *args):
                return False

        def urlopen(request, timeout):
            seen.append((request.get_method(), request.get_header("Authorization"), request.get_header("Content-type"),
                         request.data))
            return Answer(b'{"ok": true}')

        with patch("urllib.request.urlopen", urlopen):
            self.assertEqual({"ok": True}, account._http("DELETE", "https://example.org/x", None, "tok-1"))
            account._http("POST", "https://example.org/token", {"a": "b c", "d": "đ"}, form=True)
        self.assertEqual(("DELETE", "Bearer tok-1", None, None), seen[0])
        self.assertEqual(("POST", None, "application/x-www-form-urlencoded", b"a=b+c&d=%C4%91"), seen[1])

    def test_the_issuer_can_point_at_a_test_vnlf_id(self) -> None:
        with patch.dict(os.environ, {account.ISSUER_OVERRIDE: "http://127.0.0.1:8788/"}):
            self.assertEqual("http://127.0.0.1:8788", account.issuer())
            self.assertEqual("http://127.0.0.1:8788/register", account.vnlf_url("/register"))
        with patch.dict(os.environ, {account.ISSUER_OVERRIDE: "file:///etc"}):
            self.assertEqual(ISSUER, account.issuer())

    def test_sign_out_gives_the_refresh_token_back(self) -> None:
        site = FakeSite({("POST", "/revoke"): {}})
        account.save(signed_in())
        account.sign_out(signed_in(), http=site)
        self.assertEqual([("POST", "/revoke", {"token": "ref-1", "token_type_hint": "refresh_token",
                                               "client_id": "caramos-app-center"}, "")], site.calls)
        self.assertIsNone(account.load())
        account.save(signed_in())
        account.sign_out(signed_in(), http=FakeSite(error=AccountError("network")))   # offline: still signed out here
        self.assertIsNone(account.load())

    def test_resend_uses_vnlf_id_and_says_when_one_just_went(self) -> None:
        site = FakeSite({("POST", "/api/resend-verify"): {"email_verified": False, "sent": True}})
        self.assertFalse(account.resend_email(signed_in(verified=False), http=site, locale="en"))
        self.assertEqual([("POST", "/api/resend-verify?lang=en", None, "tok-1")], site.calls)
        site.answers[("POST", "/api/resend-verify")] = {"email_verified": False, "sent": False}
        with self.assertRaises(AccountError) as caught:
            account.resend_email(signed_in(verified=False), http=site)
        self.assertEqual("rate-limited", caught.exception.kind)
        site.answers[("POST", "/api/resend-verify")] = {"email_verified": True, "sent": False}
        self.assertTrue(account.resend_email(signed_in(verified=False), http=site))


class BrowserSignInTests(TempHome):
    """Google and Discord: the browser signs in at VNLF ID and comes back to 127.0.0.1 (RFC 8252, PKCE)."""

    def browser(self, answer=None, *, state=None, iss=ISSUER):
        opened = []

        def open_url(url: str) -> None:
            opened.append(url)
            query = urllib.parse.parse_qs(urllib.parse.urlsplit(url).query)
            back = {"state": query["state"][0], "iss": iss, **({"code": "code-1"} if answer is None else answer)}
            if state is not None:
                back["state"] = state
            target = f"{query['redirect_uri'][0]}?{urllib.parse.urlencode(back)}"

            def visit():
                try:
                    with urllib.request.urlopen(target, timeout=5) as page:
                        opened.append(page.read().decode())
                except urllib.error.HTTPError as exc:
                    opened.append(exc.read().decode())

            threading.Thread(target=visit, daemon=True).start()

        return opened, open_url

    def test_google_signs_in_through_the_browser_with_pkce(self) -> None:
        site = FakeSite({("POST", "/token"): tokens()})
        opened, open_url = self.browser()
        member = account.browser_sign_in("google", locale="en", open_url=open_url, http=site, now=50.0)
        self.assertEqual("tok-1", member.token)
        url = urllib.parse.urlsplit(opened[0])
        query = dict(urllib.parse.parse_qsl(url.query))
        self.assertEqual(f"{ISSUER}/authorize", f"{url.scheme}://{url.netloc}{url.path}")
        self.assertEqual(("code", "caramos-app-center", "google", "en", "S256", account.SCOPE),
                         (query["response_type"], query["client_id"], query["provider"], query["ui_locales"],
                          query["code_challenge_method"], query["scope"]))
        self.assertRegex(query["redirect_uri"], r"^http://127\.0\.0\.1:\d+/callback$")
        (method, path, body, _token), = site.calls
        self.assertEqual(("POST", "/token", "authorization_code", "code-1", query["redirect_uri"]),
                         (method, path, body["grant_type"], body["code"], body["redirect_uri"]))
        digest = hashlib.sha256(body["code_verifier"].encode()).digest()
        self.assertEqual(query["code_challenge"], base64.urlsafe_b64encode(digest).decode().rstrip("="))
        wait_until(lambda: len(opened) == 2)
        self.assertIn("App Center", opened[1])

    def test_a_wrong_state_or_issuer_or_an_error_signs_nobody_in(self) -> None:
        for answer, state, iss, kind in ((None, "someone-else", ISSUER, "refused"),
                                         (None, None, "https://evil.example", "refused"),
                                         ({"error": "access_denied"}, None, ISSUER, "cancelled")):
            site = FakeSite({("POST", "/token"): tokens()})
            opened, open_url = self.browser(answer, state=state, iss=iss)
            with self.assertRaises(AccountError) as caught:
                account.browser_sign_in(None, open_url=open_url, http=site)
            self.assertEqual(kind, caught.exception.kind)
            self.assertEqual([], site.calls)

    def test_cancel_stops_waiting(self) -> None:
        cancel = threading.Event()
        cancel.set()
        with self.assertRaises(AccountError) as caught:
            account.browser_sign_in(None, open_url=lambda url: None, http=FakeSite(), cancel=cancel)
        self.assertEqual("cancelled", caught.exception.kind)


def wait_until(check, seconds=5.0) -> None:
    end = time.time() + seconds
    while not check() and time.time() < end:
        time.sleep(0.02)


class SiteTests(TempHome):
    def test_suggest_sends_the_apps_slug_for_the_request(self) -> None:
        site = FakeSite({("POST", f"/installers/requests/{ID1}/suggest"): {"software": {"slug": "canva"}}})
        account.suggest(signed_in(), ID1, "libreoffice", http=site)
        self.assertEqual([("POST", f"/installers/requests/{ID1}/suggest", {"app_id": "libreoffice"}, "tok-1")],
                         site.calls)
        # Most of the site's app pages are named like Flathub ids (round 2, 13/12).
        account.suggest(signed_in(), ID1, "com.rustdesk.RustDesk", http=site)
        self.assertEqual({"app_id": "com.rustdesk.RustDesk"}, site.calls[-1][2])
        for request_id, slug in (("../x", "libreoffice"), (ID1, "Libre Office"), (ID1, "../x"), (ID1, "a/b")):
            with self.assertRaises(AccountError):
                account.suggest(signed_in(), request_id, slug, http=site)
        self.assertEqual(2, len(site.calls))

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
        # The list says which computer saved each backup (owner check 13/12): a 32-hex hash, anything else is none.
        site.answers[("GET", "/backups")] = {"backups": [{**row, "device": "d" * 32}, {**row, "id": ID2,
                                                                                       "device": "../x"}]}
        self.assertEqual(["d" * 32, ""], [b.device for b in account.backups(member, http=site)])
        site.calls.clear()
        account.save_backup(member, "may", content, device="d" * 32, http=site)
        self.assertEqual({"label": "may", "content": content, "device": "d" * 32}, site.calls[-1][2])
        account.delete_backup(member, ID1, http=site)
        self.assertEqual(("DELETE", f"/backups/{ID1}", None, "tok-1"), site.calls[-1])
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

    def test_run_renews_the_tokens_quietly_once_and_signs_out_when_vnlf_id_says_so(self) -> None:
        site = FakeSite({("POST", "/token"): tokens("tok-2", "ref-2")})
        state = self.state(site, signed_in(expires=time.time() + 10))
        results = []
        for _ in range(2):      # both at once: one renewal, the second uses its tokens (the old refresh token is spent)
            state.run(lambda member: member.token, lambda value, error: results.append((value, error)))
        wait_for(lambda: len(results) == 2)
        self.assertEqual([("tok-2", None), ("tok-2", None)], results)
        self.assertEqual(1, len([c for c in site.calls if c[1] == "/token"]))
        self.assertEqual(("tok-2", "ref-2"), (account.load().token, account.load().refresh))
        self.assertEqual([], self.changes)   # only the tokens changed

        site.error = AccountError("expired")
        state.account = replace(state.account, expires=0.0)
        state.run(lambda member: member.token, lambda value, error: results.append((value, error)))
        wait_for(lambda: len(results) == 3)
        self.assertEqual("expired", results[2][1].kind)
        self.assertEqual([None], self.changes)
        self.assertIsNone(account.load())

    def test_tokens_the_login_check_renewed_are_used_not_renewed_again(self) -> None:
        # The window read ref-1; the login check of "Ask for an app" (its own process) traded it for ref-2 meanwhile.
        # VNLF ID takes each refresh token once: the window must take ref-2 from the file, never send ref-1 again.
        site = FakeSite({("POST", "/token"): tokens("tok-2", "ref-2")})
        state = self.state(site, signed_in(expires=time.time() + 10))
        account.signed_in_now(http=site)
        results = []
        state.run(lambda member: member.token, lambda value, error: results.append((value, error)))
        wait_for(lambda: results)
        self.assertEqual([("tok-2", None)], results)
        self.assertEqual(["ref-1"], [c[2]["refresh_token"] for c in site.calls if c[1] == "/token"])
        self.assertEqual("ref-2", state.account.refresh)

    def test_a_confirmed_email_gets_new_tokens_on_the_next_run(self) -> None:
        site = FakeSite({("POST", "/token"): tokens("tok-2", "ref-2", email_verified=True)})
        state = self.state(site, signed_in(verified=False))
        state.confirmed()
        self.assertTrue(state.account.verified)
        results = []
        state.run(lambda member: member.token, lambda value, error: results.append(value))
        wait_for(lambda: results)
        self.assertEqual(["tok-2"], results)   # the apps site reads email_verified from the access token

    def test_sign_out_gives_the_refresh_token_back(self) -> None:
        site = FakeSite({("POST", "/revoke"): {}})
        state = self.state(site, signed_in())
        state.sign_out()
        self.assertIsNone(state.account)
        self.assertIsNone(account.load())
        wait_for(lambda: site.calls)
        self.assertEqual(("POST", "/revoke"), site.calls[0][:2])

    def test_sign_in_dialog_signs_in_or_says_why_not(self) -> None:
        from caramos_app_center.ui.account import SignInDialog

        state = self.state(FakeSite())
        answers = [AccountError("wrong"), AccountError("unavailable"), signed_in()]
        tried = []

        def sign_in(login, password, http):
            tried.append((login, password))
            answer = answers.pop(0)
            if isinstance(answer, Exception):
                raise answer
            return answer

        done = []
        dialog = SignInDialog(state, on_signed_in=done.append, sign_in=sign_in)
        self.assertFalse(dialog.button.get_sensitive())
        dialog.login.set_text("lan_anh")
        dialog.password.set_text("sai")
        dialog.button.emit("clicked")
        wait_for(lambda: dialog.error.get_visible())
        self.assertEqual("The email, username or password is not right.", dialog.error.get_label())
        self.assertEqual("", dialog.password.get_text())
        dialog.password.set_text("cũ")
        dialog.button.emit("clicked")
        wait_for(lambda: "VNLF Social" in dialog.error.get_label())
        dialog.password.set_text("đúng")
        dialog.button.emit("clicked")
        wait_for(lambda: done)
        self.assertEqual([("lan_anh", "sai"), ("lan_anh", "cũ"), ("lan_anh", "đúng")], tried)
        self.assertEqual("tok-1", state.account.token)
        self.assertEqual("tok-1", account.load().token)
        for row in (dialog.login, dialog.password):   # Telex would put tone marks in them
            self.assertEqual("gtk-im-context-simple", row.get_delegate().get_property("im-module"))
        for text in ("Create an account", "Forgot the password?"):
            self.assertIn(text, self.buttons(dialog.get_child()))
        for text in ("Continue with Google", "Continue with Discord"):    # beside the logo, inside the button
            self.assertIn(text, self.labels(dialog.get_child()))
        self.assertEqual(["google", "discord"], list(dialog.providers))

    def test_google_and_discord_sign_in_in_the_browser_and_can_be_cancelled(self) -> None:
        from caramos_app_center.ui.account import SignInDialog

        state = self.state(FakeSite())
        asked = []
        release = threading.Event()

        def browser(provider, *, locale, open_url, http, cancel):
            asked.append(provider)
            while not release.is_set():
                if cancel.is_set():
                    raise AccountError("cancelled")
                time.sleep(0.02)
            return signed_in(name="Từ Google")

        done = []
        dialog = SignInDialog(state, on_signed_in=done.append, browser_sign_in=browser)
        dialog.providers["discord"].emit("clicked")
        wait_for(lambda: asked)
        self.assertEqual((False, True), (dialog.form.get_visible(), dialog.waiting.get_visible()))
        self.click(dialog.get_child(), "Cancel")
        wait_for(lambda: dialog.form.get_visible() and not dialog.waiting.get_visible())
        self.assertFalse(dialog.error.get_visible())   # a cancel is not an error
        dialog.providers["google"].emit("clicked")
        wait_for(lambda: len(asked) == 2)
        release.set()
        wait_for(lambda: done)
        self.assertEqual(["discord", "google"], asked)
        self.assertEqual("Từ Google", state.account.name)

    def test_the_browser_button_signs_in_with_the_browser_s_vnlf_account(self) -> None:
        """Someone already signed in to VNLF ID in the browser gets in with one click (owner 12/12)."""
        from caramos_app_center.ui.account import SignInDialog

        state = self.state(FakeSite())
        asked = []

        def browser(provider, *, locale, open_url, http, cancel):
            asked.append(provider)
            return signed_in(name="Từ trình duyệt")

        done = []
        dialog = SignInDialog(state, on_signed_in=done.append, browser_sign_in=browser)
        self.assertIn("Sign in with VNLF SSO", self.labels(dialog.get_child()))
        # A quiet extra at the very bottom, under the links (owner 12/12: "nó là phụ thôi").
        self.assertIs(dialog.in_browser, dialog.form.get_last_child())
        self.assertTrue(dialog.in_browser.has_css_class("flat"))
        dialog.in_browser.emit("clicked")
        wait_for(lambda: done)
        self.assertEqual([None], asked)     # no provider: VNLF ID's own page, or straight back when signed in
        self.assertEqual("Từ trình duyệt", state.account.name)

    def test_an_email_to_confirm_first_goes_on_in_the_browser(self) -> None:
        from caramos_app_center.ui.account import SignInDialog

        state = self.state(FakeSite())
        asked = []

        def sign_in(login, password, http):
            raise AccountError("browser")

        def browser(provider, *, locale, open_url, http, cancel):
            asked.append(provider)
            return signed_in()

        done = []
        dialog = SignInDialog(state, on_signed_in=done.append, sign_in=sign_in, browser_sign_in=browser)
        dialog.login.set_text("lan@example.com")
        dialog.password.set_text("đúng")
        dialog.button.emit("clicked")
        wait_for(lambda: done)
        self.assertEqual([None], asked)

    def test_the_sidebar_button_shows_who_is_signed_in_and_signs_out(self) -> None:
        from caramos_app_center.ui.account import AccountButton

        state = self.state(FakeSite())
        button = AccountButton(state)
        window = self.Gtk.Window(child=button)
        self.addCleanup(window.destroy)
        self.assertEqual("Sign in", button.title.get_label())
        state.set(signed_in(verified=False))
        self.assertEqual(("Lan Anh", "lan@example.com"), (button.title.get_label(), button.subtitle.get_label()))
        self.assertEqual("Your VNLF account", button.get_tooltip_text())
        # While its popover is open the button has no tooltip: it showed over Sign out (VM check 13/12).
        button._clicked()
        self.assertIsNone(button.get_tooltip_text())
        button.popover.popdown()
        self.assertEqual("Your VNLF account", button.get_tooltip_text())
        box = button._account_box(state.account)
        self.assertIn("Send the confirmation email again", self.buttons(box))
        self.assertIn("Manage the account", self.buttons(box))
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
        from caramos_app_center.app_requests import Checked, Store
        from caramos_app_center.ui.account import AccountState
        from caramos_app_center.ui.requests import RequestsView

        if member is not None:
            account.save(member)
        self.state = AccountState(http=site)
        self.toasts = []
        canva = OpenRequest(id=ID2, name="Canva", ask_count=2, notes=("slide cho lớp",))
        view = RequestsView(on_install=lambda link: None, on_seen=lambda n: None,
                            store=Store(self.path.with_name("app-requests.json")),
                            check=lambda ids, **signed: Checked(), open_requests=lambda skip=(): [canva],
                            account_state=self.state, search_apps=search or (lambda query: []),
                            on_toast=self.toasts.append, reports_mine=lambda device, **signed: [])
        window = self.Gtk.Window(child=view)
        self.addCleanup(window.destroy)
        view.refresh()
        wait_for(lambda: view.others is not None)
        return view

    def test_signed_out_there_is_a_sign_in_button_and_suggest_asks_to_sign_in(self) -> None:
        view = self.view(FakeSite(), None)
        self.assertIn("Sign in", self.buttons(view))
        self.assertTrue(any("Sign in with your VNLF account, then press Suggest." in t for t in self.labels(view)))
        asked = []
        with patch("caramos_app_center.ui.requests.ask_sign_in",
                   lambda parent, state, then=None: asked.append(then)):
            self.click(view, "Suggest")
        self.assertEqual(1, len(asked))
        self.assertIsNotNone(asked[0])     # signed in, it goes on to the suggestion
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
                         ("POST", "/api/resend-verify"): {"email_verified": False, "sent": True}})
        view = self.view(site, signed_in(verified=False), search=lambda q: [app])
        shown = []
        with patch.object(SuggestDialog, "present", lambda dialog, parent: shown.append(dialog)):
            self.click(view, "Suggest")
        dialog = shown[0]
        dialog.entry.set_text("libre")
        wait_for(lambda: dialog.results.get_visible())
        dialog.results.emit("row-activated", dialog.results.get_row_at_index(0))
        wait_for(lambda: dialog.resend.get_visible())
        self.assertEqual("Confirm your email first: open the link VNLF ID sent you.", dialog.status.get_label())
        dialog.resend.emit("clicked")
        wait_for(lambda: dialog.status.get_label().startswith("Sent."))
        self.assertEqual(("POST", "/api/resend-verify?lang=en", None, "tok-1"), site.calls[-1])


@NEEDS_DISPLAY   # ui.listspage imports Adw, which CI's unit-test job has not
class BackupNameTests(unittest.TestCase):
    """Owner check 13/12: the lab's computers, made from one disk image, all saved as "caramos-disk"."""

    def backup(self, **fields) -> Backup:
        values = {"id": ID1, "label": "caramos-disk", "app_count": 4, "edition": "cinnamon", "caramos": "1.5.4",
                  "created": "2026-12-13 07:05:00"}
        return Backup(**{**values, **fields})

    def test_the_name_says_edition_and_when(self) -> None:
        from datetime import datetime, timedelta, timezone

        from caramos_app_center.ui.listspage import backup_title, short_when

        vn = timezone(timedelta(hours=7))
        later = datetime(2026, 12, 20, 9, 0, tzinfo=vn)
        self.addCleanup(time.tzset)
        with patch.dict(os.environ, {"TZ": "Asia/Ho_Chi_Minh"}):
            time.tzset()
            self.assertEqual("caramos-disk, Cinnamon, 13/12 14:05", backup_title(self.backup(), later))
            self.assertEqual("caramos-disk, Xfce, 14:05 today",
                             backup_title(self.backup(edition="xfce"), datetime(2026, 12, 13, 20, 0, tzinfo=vn)))
            self.assertEqual("13/12/2026 14:05", short_when("2026-12-13 07:05:00", datetime(2027, 1, 2, tzinfo=vn)))
            self.assertEqual("A computer, 13/12 14:05", backup_title(self.backup(label="", edition=""), later))

    def test_the_computer_in_use_says_so(self) -> None:
        from caramos_app_center.ui.listspage import backup_about

        mine = self.backup(device="d" * 32, auto=True)
        self.assertEqual("The computer you are using, Automatic, 4 apps, CaramOS 1.5.4", backup_about(mine, "d" * 32))
        self.assertEqual("Automatic, 4 apps, CaramOS 1.5.4", backup_about(mine, "e" * 32))
        self.assertEqual("4 apps, CaramOS 1.5.4", backup_about(self.backup(), ""))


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
                         on_install=lambda text, this_computer: self.installed.append((text, this_computer)))
        window = self.Gtk.Window(child=view)
        self.addCleanup(window.destroy)
        view.refresh()
        return view

    def test_what_the_backup_holds_says_it_in_words(self) -> None:
        # Owner check 13/12: ticks and crosses said what is kept. Two lists with headings say it now.
        view = self.view(FakeSite(), None)
        facts = [row for row in self.widgets(view, self.Adw.ActionRow)
                 if row.get_title() in ("Apps you installed from Flathub", "Apps that come with CaramOS")]
        self.assertEqual(2, len(facts))
        self.assertEqual([], [image for row in facts for image in self.widgets(row, self.Gtk.Image)
                              if image.get_icon_name() in ("object-select-symbolic", "window-close-symbolic")])
        labels = self.labels(view)
        kept, not_kept = labels.index("What the backup holds"), labels.index("Not in the backup")
        self.assertLess(kept, labels.index("Apps you installed from Flathub"))
        self.assertLess(labels.index("Apps you installed from the Ubuntu archive"), not_kept)
        self.assertLess(not_kept, labels.index("Apps that come with CaramOS"))

    def test_signed_out_the_part_says_what_it_does_and_signs_in(self) -> None:
        site = FakeSite()
        view = self.view(site, None)
        self.assertIn("Sign in", self.buttons(view))
        self.assertTrue(any(t.startswith("Sign in with your VNLF account to keep the backup there")
                            for t in self.labels(view)))
        self.assertEqual([], site.calls)
        site.answers[("GET", "/backups")] = {"backups": [self.ROW]}
        self.state.set(signed_in())
        wait_for(lambda: view.backups is not None)
        self.assertNotIn("Sign in", self.buttons(view))
        self.assertTrue(any(t.startswith("may-ke-toan, Xfce, ") for t in self.labels(view)), self.labels(view))

    def test_the_backups_of_the_account_install_and_delete(self) -> None:
        content = {"format": "caramos-apps", "version": 1, "exported": "2026-12-12T09:00:00", "caramos": "1.5.4.7",
                   "edition": "xfce", "catalog": ["chitup-office"], "flathub": [], "apt": ["gparted"]}
        site = FakeSite({("GET", "/backups"): {"backups": [self.ROW]},
                         ("GET", f"/backups/{ID1}"): {"backup": {**self.ROW, "content": content}},
                         ("DELETE", f"/backups/{ID1}"): {"ok": True}})
        view = self.view(site, signed_in())
        wait_for(lambda: view.backups is not None)
        labels = self.labels(view)
        self.assertIn("3 apps, CaramOS 1.5.4.7", labels)
        self.assertTrue(any(t.startswith("may-ke-toan, Xfce, 12/12") for t in labels), labels)
        self.assertTrue(any("lan@example.com, newest first" in t for t in labels))
        self.click(view, "Install…")
        wait_for(lambda: self.installed)
        text, this_computer = self.installed[0]
        self.assertEqual(["chitup-office"], applist.parse_list(text).catalog)
        self.assertFalse(this_computer)   # saved without a hash, or by another computer
        self.installed.clear()
        view.backups = [replace(view.backups[0], device="d" * 32)]
        with patch("caramos_app_center.auto_backup.device_id", lambda: "d" * 32):
            view._install(view.backups[0])
            wait_for(lambda: self.installed)
        self.assertEqual(True, self.installed[0][1])   # this computer's own backup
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
                patch("caramos_app_center.auto_backup.device_id", lambda: "d" * 32), \
                patch("caramos_app_center.account.computer_name", lambda: "may-ke-toan"):
            actions.export_to_account(state, lambda: done.append(True))
            wait_for(lambda: done)
        # The computer's hash goes with it, so this computer knows its own backup again (owner check 13/12).
        self.assertEqual(("POST", "/backups", {"label": "may-ke-toan", "content": content, "app_count": 1,
                                               "device": "d" * 32}, "tok-1"), site.calls[-1])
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

    def test_computers_cloned_from_one_image_are_told_apart(self) -> None:
        """Owner check 13/12: a lab's computers, cloned from one disk image, share /etc/machine-id (and often the name),
        and each said "The computer you are using" of the others' backups."""

        import hashlib

        from caramos_app_center import auto_backup

        machine = lambda: "d41d8cd98f00b204e9800998ecf8427e\n"
        one = auto_backup.device_id(machine, lambda: "5c:60:ba:5a:6a:1c", lambda: "caramos-disk")
        self.assertEqual(one, auto_backup.device_id(machine, lambda: "5c:60:ba:5a:6a:1c", lambda: "pc-01"))
        self.assertNotEqual(one, auto_backup.device_id(machine, lambda: "5c:60:ba:5a:6a:1d", lambda: "caramos-disk"))
        # No network card of its own: the computer's name tells them apart.
        named = auto_backup.device_id(machine, lambda: "", lambda: "pc-01")
        self.assertNotEqual(named, auto_backup.device_id(machine, lambda: "", lambda: "pc-02"))
        # Not the key of App Center 1.4.0 (the machine id's hash alone), which every clone shared.
        old = hashlib.sha256(b"caramos-app-center automatic backup\nd41d8cd98f00b204e9800998ecf8427e").hexdigest()[:32]
        self.assertNotIn(old, (one, named))
        self.assertEqual("", auto_backup.device_id(lambda: "", lambda: "5c:60:ba:5a:6a:1c"))

    def test_the_network_card_is_the_computers_own(self) -> None:
        from caramos_app_center import auto_backup

        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            net = root / "class/net"

            def card(name: str, address: str, kind: str = "0", device: str = "pci0000:00/0000:00:1f.6",
                     wireless: bool = False) -> None:
                (net / name).mkdir(parents=True)
                (net / name / "address").write_text(address + "\n")
                (net / name / "addr_assign_type").write_text(kind + "\n")
                if device:
                    (root / "devices" / device).mkdir(parents=True, exist_ok=True)
                    (net / name / "device").symlink_to(root / "devices" / device)
                if wireless:
                    (net / name / "wireless").mkdir()

            card("docker0", "02:f3:96:d8:b5:fa", "3", device="")
            card("lo", "00:00:00:00:00:00", device="")
            card("enx001122334455", "00:11:22:33:44:55", device="pci0000:00/0000:00:14.0/usb2/2-1")
            card("wlp0s20f3", "f8:9e:94:29:a9:14", device="pci0000:00/0000:00:14.3", wireless=True)
            self.assertEqual("f8:9e:94:29:a9:14", auto_backup.hardware_address(net, lambda name: ""))
            card("enp0s31f6", "5C:60:BA:5A:6A:1C")
            self.assertEqual("5c:60:ba:5a:6a:1c", auto_backup.hardware_address(net, lambda name: ""))

        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            net = root / "class/net"
            # A random Wi-Fi address (set, not the card's): the card's own address, read by ip.
            card("wlp0s20f3", "3a:11:22:33:44:55", "3", device="pci0000:00/0000:00:14.3", wireless=True)
            self.assertEqual("f8:9e:94:29:a9:14",
                             auto_backup.hardware_address(net, {"wlp0s20f3": "f8:9e:94:29:a9:14"}.get))
            self.assertEqual("", auto_backup.hardware_address(net, lambda name: ""))
            self.assertEqual("", auto_backup.hardware_address(root / "nothing", lambda name: ""))

    def test_the_device_is_a_hash_of_the_machine_id_and_the_digest_ignores_order_and_time(self) -> None:
        from caramos_app_center import auto_backup

        device = auto_backup.device_id(lambda: "d41d8cd98f00b204e9800998ecf8427e\n", lambda: "5c:60:ba:5a:6a:1c")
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
        backup = account.save_backup(signed_in(), "may", content, app_count=1, device="d" * 32, auto=True, http=site)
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
        self.assertIn("Automatic, 2 apps, CaramOS 1.5.4.7", self.labels(view))
        view.auto_row.set_active(True)
        self.assertEqual([True], turned)
        auto_backup.switched(True, signed_in())
        view._draw()
        self.assertTrue(view.auto_row.get_active())


if __name__ == "__main__":
    unittest.main()
