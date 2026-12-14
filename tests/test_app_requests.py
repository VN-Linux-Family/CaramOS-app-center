"""Ask for an app (owner 2026-12-11): app_requests.py and the section that shows it (ui/requests.py)."""

from __future__ import annotations

import io
import json
import os
import tempfile
import time
import unittest
import urllib.error
from dataclasses import replace
from pathlib import Path
from unittest.mock import patch

import display_lock  # noqa: F401 - one test run at a time on this X server (display_lock.py)
from caramos_app_center import account, app_requests
from caramos_app_center.account import Account, AccountError
from caramos_app_center.app_requests import AppRequest, Checked, FoundApp, OpenRequest, RequestError, Store
from test_search_view import NEEDS_DISPLAY, GtkCase, wait_for

ID1 = "a" * 32
ID2 = "b" * 32
ID3 = "c" * 32
ID4 = "d" * 32
LAN = "lan@example.com"
# 2026-12-12 03:04:05 UTC, as the site writes asked_at
ASKED_AT, ASKED = "2026-12-12 03:04:05", 1797044645.0


def member(email=LAN, token="tok-1") -> Account:
    return Account(token=token, email=email, name="Lan", verified=True, saved=time.time(), refresh="ref-1",
                   expires=time.time() + 900)


class FakeSite:
    """The apps site: what each URL answers, and what was asked."""

    def __init__(self, answer=None, error: RequestError | None = None) -> None:
        self.answer = answer
        self.error = error
        self.calls: list[tuple[str, dict | None]] = []
        self.tokens: list[str] = []      # the sign-in token of each call ("" signed out)

    def __call__(self, url: str, body: dict | None, token: str = "", method: str = "") -> object:
        self.calls.append((url, body) if not method else (url, body, method))
        self.tokens.append(token)
        if self.error is not None:
            raise self.error
        return self.answer(url, body) if callable(self.answer) else self.answer


def requests_tokens(site: FakeSite) -> list[str]:
    """The tokens of the calls about requests (signed in, the login check asks about install reports too)."""

    return [token for (url, *_rest), token in zip(site.calls, site.tokens) if "/app-requests" in url]


def found(slug="chitup-office", name="CHITUP Office", install_id="chitup-office") -> dict:
    return {"slug": slug, "name": name, "install_id": install_id, "url": f"https://apps.vietnamlinuxfamily.net/app/{slug}"}


class TempStore(unittest.TestCase):
    def setUp(self) -> None:
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.path = Path(folder.name) / "caramos-app-center" / "app-requests.json"
        env = patch.dict(os.environ, {"XDG_CONFIG_HOME": folder.name}, clear=False)
        env.start()
        self.addCleanup(env.stop)
        os.environ.pop(app_requests.API_OVERRIDE, None)


class SendTests(TempStore):
    def test_sends_only_the_name_and_the_note_cleaned(self) -> None:
        site = FakeSite({"request": {"id": ID1, "state": "searching", "app": None}, "counted": True})
        request = app_requests.send("  Lark\n Suite ", "  for work\tchats ", http=site, now=100.0)
        self.assertEqual([("https://apps-api.vietnamlinuxfamily.net/api/app-requests",
                           {"name": "Lark Suite", "note": "for work chats"})], site.calls)
        self.assertEqual(AppRequest(id=ID1, name="Lark Suite", note="for work chats", asked=100.0), request)

    def test_no_note_no_note_field(self) -> None:
        self.assertEqual({"name": "Zed"}, app_requests.request_body("Zed", "   "))
        self.assertEqual(app_requests.NOTE_MAX, len(app_requests.request_body("Zed", "x" * 900)["note"]))

    def test_signed_in_the_token_goes_along_and_the_request_is_this_computer_s(self) -> None:
        site = FakeSite({"request": {"id": ID1, "state": "searching", "app": None}, "counted": True})
        request = app_requests.send("Lark", "chat", http=site, now=100.0, token="tok-1")
        self.assertEqual(["tok-1"], site.tokens)
        self.assertEqual({"name": "Lark", "note": "chat"}, site.calls[0][1])
        self.assertEqual("", request.account)
        app_requests.send("Lark", http=site)
        self.assertEqual("", site.tokens[1])

    def test_the_request_knows_whether_the_account_keeps_it(self) -> None:
        answer = {"request": {"id": ID1, "state": "searching", "app": None}, "linked": True}
        self.assertEqual(LAN, app_requests.send("Lark", http=FakeSite(answer), token="tok-1", account=LAN).linked)
        unlinked = {**answer, "linked": False}   # a token the site could not use: signed out there
        self.assertEqual("", app_requests.send("Lark", http=FakeSite(unlinked), token="tok-1", account=LAN).linked)
        self.assertEqual("", app_requests.send("Lark", http=FakeSite(answer)).linked)

    def test_a_name_needs_two_letters_and_nothing_is_sent_without(self) -> None:
        site = FakeSite({})
        for name in ("", " x ", "!!", "-"):
            with self.subTest(name=name), self.assertRaises(RequestError):
                app_requests.send(name, http=site)
        self.assertEqual([], site.calls)
        self.assertTrue(app_requests.name_ok("QQ"))

    def test_a_name_already_found_comes_back_with_its_app(self) -> None:
        site = FakeSite({"request": {"id": ID1, "state": "found", "app": found()}})
        request = app_requests.send("Lark", http=site)
        self.assertEqual("found", request.state)
        self.assertEqual("caramos-app://install/chitup-office", request.app.link)
        self.assertEqual("https://apps.vietnamlinuxfamily.net/app/chitup-office", request.app.url)
        self.assertTrue(request.seen)

    def test_a_found_app_of_flathub_keeps_its_page(self) -> None:
        # Round 2 (13/12): 974 of the site's 978 app pages are named like Flathub ids; an answer pointing at one stayed
        # "being looked for" in the App Center.
        rustdesk = found(slug="com.rustdesk.RustDesk", name="RustDesk", install_id="com.rustdesk.RustDesk")
        for answer in ({"request": {"id": ID1, "state": "found", "app": rustdesk}},):
            request = app_requests.send("RustDesk", http=FakeSite(answer))
            self.assertEqual("found", request.state)
            self.assertEqual("https://apps.vietnamlinuxfamily.net/app/com.rustdesk.RustDesk", request.app.url)
            self.assertEqual("caramos-app://install/com.rustdesk.RustDesk", request.app.link)
        checked = app_requests.check([ID1], http=FakeSite({"requests": [{"id": ID1, "state": "found", "app": rustdesk}]}))
        self.assertEqual("found", checked.answers[ID1][0])
        for bad in ("../x", "a/b", "com.x Y", ".hidden", "x" * 121):
            with self.subTest(bad=bad):
                odd = {"request": {"id": ID1, "state": "found", "app": found(slug=bad)}}
                self.assertEqual("searching", app_requests.send("Lark", http=FakeSite(odd)).state)

    def test_found_without_an_app_waits(self) -> None:
        site = FakeSite({"request": {"id": ID1, "state": "found", "app": None}})
        self.assertEqual("searching", app_requests.send("Lark", http=site).state)

    def test_an_install_id_that_is_not_one_is_dropped(self) -> None:
        for bad in ("../etc", "chitup office", "a" * 60, "caramos-app://install/x", 5):
            with self.subTest(bad=bad):
                site = FakeSite({"request": {"id": ID1, "state": "found", "app": found(install_id=bad)}})
                app = app_requests.send("Lark", http=site).app
                self.assertEqual(("", ""), (app.install_id, app.link))
        site = FakeSite({"request": {"id": ID1, "state": "found", "app": found(install_id="dev.zed.Zed")}})
        self.assertEqual("caramos-app://install/dev.zed.Zed", app_requests.send("Zed", http=site).app.link)

    def test_odd_answers_are_refused(self) -> None:
        for answer in (None, [], {"request": {"id": "nope", "state": "searching"}}, {"request": "x"}):
            with self.subTest(answer=answer), self.assertRaises(RequestError) as caught:
                app_requests.send("Lark", http=FakeSite(answer))
            self.assertEqual("refused", caught.exception.kind)

    def test_the_site_can_be_another_for_tests(self) -> None:
        with patch.dict(os.environ, {app_requests.API_OVERRIDE: "http://192.168.122.1:8799/api/"}):
            self.assertEqual("http://192.168.122.1:8799/api", app_requests.api_base())
        with patch.dict(os.environ, {app_requests.API_OVERRIDE: "file:///etc"}):
            self.assertEqual(app_requests.API, app_requests.api_base())


class HttpTests(unittest.TestCase):
    def urlopen(self, error=None, data=b"{}"):
        def fake(request, timeout):
            self.requests.append(request)
            if error is not None:
                raise error
            return io.BytesIO(data)

        self.requests = []
        return patch.object(app_requests.urllib.request, "urlopen", fake)

    def test_errors_have_kinds(self) -> None:
        cases = ((urllib.error.HTTPError("u", 429, "", {}, None), "rate-limited"),
                 (urllib.error.HTTPError("u", 400, "", {}, None), "refused"),
                 (urllib.error.URLError("no route"), "network"), (TimeoutError(), "network"))
        for error, kind in cases:
            with self.subTest(kind=kind), self.urlopen(error), self.assertRaises(RequestError) as caught:
                app_requests._http("https://x/api/app-requests", {"name": "Lark"})
            self.assertEqual(kind, caught.exception.kind)
        with self.urlopen(data=b"not json"), self.assertRaises(RequestError):
            app_requests._http("https://x/api/app-requests", None)

    def test_a_token_goes_in_the_authorization_header_only_when_there_is_one(self) -> None:
        with self.urlopen(data=b'{"requests": []}'):
            app_requests._http("https://x/api/app-requests/status?ids=", None, token="tok-1")
            app_requests._http("https://x/api/app-requests/status?ids=", None)
        self.assertEqual(["Bearer tok-1", None], [r.get_header("Authorization") for r in self.requests])

    def test_a_post_is_json_with_the_app_center_user_agent(self) -> None:
        with self.urlopen(data=b'{"ok": 1}'), patch.object(app_requests, "_user_agent", lambda: "CaramOS-App-Center/9"):
            self.assertEqual({"ok": 1}, app_requests._http("https://x/api/app-requests", {"name": "Lark"}))
        request = self.requests[0]
        self.assertEqual(("POST", b'{"name": "Lark"}', "application/json", "CaramOS-App-Center/9"),
                         (request.get_method(), request.data, request.get_header("Content-type"),
                          request.get_header("User-agent")))


class StoreTests(TempStore):
    def test_saved_and_read_again(self) -> None:
        store = Store.load()
        self.assertEqual(self.path, store.path)
        store.add(AppRequest(id=ID1, name="Lark", note="chat", asked=5.0))
        store.add(AppRequest(id=ID2, name="Zed", asked=6.0, state="found",
                             app=FoundApp("zed", "Zed", "dev.zed.Zed"), answered=7.0, seen=False))
        store.checked = 8.0
        store.save()
        again = Store.load()
        self.assertEqual(store.requests, again.requests)
        self.assertEqual(["Zed", "Lark"], [r.name for r in again.requests])
        self.assertEqual(8.0, again.checked)
        self.assertEqual([], [p.name for p in self.path.parent.iterdir() if p.name.startswith(".")])

    def test_a_broken_file_is_an_empty_list(self) -> None:
        self.path.parent.mkdir(parents=True)
        for text in ("{", "[]", '{"requests": [{"id": "x", "name": "y"}, 5]}'):
            self.path.write_text(text)
            self.assertEqual([], Store.load().requests)

    def test_asking_again_moves_it_up_and_keeps_an_answer(self) -> None:
        store = Store(self.path)
        store.add(AppRequest(id=ID1, name="Lark", state="no_linux"))
        store.add(AppRequest(id=ID2, name="Zed"))
        store.add(AppRequest(id=ID1, name="lark", asked=9.0))
        self.assertEqual([(ID1, "no_linux", 9.0), (ID2, "searching", 0.0)],
                         [(r.id, r.state, r.asked) for r in store.requests])

    def test_keeps_the_newest_fifty(self) -> None:
        store = Store(self.path)
        for n in range(60):
            store.add(AppRequest(id=f"{n:032x}", name=f"app {n}"))
        self.assertEqual(app_requests.MAX_KEPT, len(store.requests))
        self.assertEqual("app 59", store.requests[0].name)

    def test_the_account_s_requests_join_the_list_once(self) -> None:
        store = Store(self.path, [AppRequest(id=ID1, name="Lark", asked=ASKED + 60)])
        zed = FoundApp("zed", "Zed", "dev.zed.Zed")
        checked = Checked(answers={ID1: ("searching", None), ID2: ("searching", None), ID3: ("found", zed)},
                          account=(AppRequest(id=ID1, name="lark", asked=ASKED, account=LAN),
                                   AppRequest(id=ID2, name="Canva", asked=ASKED + 120, account=LAN),
                                   AppRequest(id=ID3, name="Zed", asked=ASKED, state="found", app=zed, account=LAN)))
        fresh = store.take(checked, now=500.0)
        self.assertEqual([(ID2, LAN), (ID1, ""), (ID3, LAN)], [(r.id, r.account) for r in store.requests])
        self.assertEqual([(ID3, False, 500.0)], [(r.id, r.seen, r.answered) for r in fresh])
        self.assertEqual("Lark", store.requests[1].name)     # asked here: this computer's own words stay
        self.assertEqual(500.0, store.checked)
        self.assertEqual([], store.take(checked, now=600.0))   # the same answers again: nothing new
        self.assertEqual(3, len(store.requests))

    def test_signing_out_drops_the_account_s_requests_and_keeps_this_computer_s(self) -> None:
        store = Store(self.path, [AppRequest(id=ID1, name="Lark"), AppRequest(id=ID2, name="Canva", account=LAN),
                                  AppRequest(id=ID3, name="Zed", account="binh@example.com")])
        self.assertTrue(store.keep_account(LAN))
        self.assertEqual([ID1, ID2], [r.id for r in store.requests])
        self.assertFalse(store.keep_account(LAN))
        self.assertTrue(store.keep_account(""))
        self.assertEqual([ID1], [r.id for r in store.requests])

    def test_removed_requests_do_not_come_back_from_the_account_until_asked_again(self) -> None:
        store = Store(self.path, [AppRequest(id=ID2, name="Canva", account=LAN)])
        store.remove(ID2)
        store.take(Checked(answers={ID2: ("searching", None)},
                           account=(AppRequest(id=ID2, name="Canva", account=LAN),)), now=5.0)
        self.assertEqual([], store.requests)
        store.save()
        again = Store.load()
        again.take(Checked(account=(AppRequest(id=ID2, name="Canva", account=LAN),)), now=6.0)
        self.assertEqual([], again.requests)
        again.add(AppRequest(id=ID2, name="Canva", asked=7.0))
        self.assertEqual([(ID2, "")], [(r.id, r.account) for r in again.requests])
        self.assertEqual([], again.hidden)

    def test_removing_a_request_the_account_keeps_takes_it_off_the_account_too(self) -> None:
        # Owner check 13/12: the x took a request off one computer; the account brought it back on the others.
        store = Store(self.path, [AppRequest(id=ID1, name="Lark", linked=LAN), AppRequest(id=ID2, name="Canva", account=LAN),
                                  AppRequest(id=ID3, name="Zed")])
        lark = store.remove(ID1)
        canva = store.remove(ID2)
        store.remove(ID3)                                     # asked signed out: this computer's only
        self.assertEqual([(ID2, LAN), (ID1, LAN)], store.unlink)
        self.assertEqual([ID2, ID1], store.pending_unlink(LAN))
        self.assertEqual([], store.pending_unlink("binh@example.com"))
        store.save()
        self.assertEqual([(ID2, LAN), (ID1, LAN)], Store.load().unlink)
        # Undo: back where it was, nothing to take off the account.
        store.restore(canva, 1)
        store.restore(lark, 0)
        self.assertEqual([ID1, ID2], [r.id for r in store.requests])
        self.assertEqual(([], [ID3]), (store.unlink, store.hidden))
        store.remove(ID1)
        store.forgotten([ID1])
        self.assertEqual([], store.unlink)

    def test_a_request_the_account_no_longer_has_leaves_the_list(self) -> None:
        # Taken off the account on another computer: gone here too, whether this computer asked it or the account
        # brought it. Not when the account's list may be cut short, nor for another account's.
        def store() -> Store:
            return Store(self.path, [AppRequest(id=ID1, name="Lark", linked=LAN), AppRequest(id=ID2, name="Canva", account=LAN),
                                     AppRequest(id=ID3, name="Zed"), AppRequest(id=ID4, name="Figma", linked="binh@example.com")])

        kept = (AppRequest(id=ID2, name="Canva", account=LAN),)
        here = store()
        here.take(Checked(account=kept, email=LAN, complete=True), now=5.0)
        self.assertEqual([ID2, ID3, ID4], [r.id for r in here.requests])
        here = store()
        here.take(Checked(account=kept, email=LAN, complete=False), now=5.0)
        self.assertEqual([ID1, ID2, ID3, ID4], [r.id for r in here.requests])
        here = store()
        here.take(Checked(answers={ID1: ("searching", None)}), now=5.0)   # signed out
        self.assertEqual(4, len(here.requests))

    def test_asking_here_makes_an_account_request_this_computer_s(self) -> None:
        store = Store(self.path, [AppRequest(id=ID2, name="Canva", state="no_linux", account=LAN)])
        store.add(AppRequest(id=ID2, name="Canva", asked=9.0))
        self.assertEqual([(ID2, "no_linux", "")], [(r.id, r.state, r.account) for r in store.requests])
        store.save()
        self.assertEqual("", Store.load().requests[0].account)

    def test_the_account_is_kept_in_the_file(self) -> None:
        store = Store(self.path, [AppRequest(id=ID2, name="Canva", account=LAN)], hidden=[ID3])
        store.save()
        again = Store.load()
        self.assertEqual((LAN, [ID3]), (again.requests[0].account, again.hidden))

    def test_answers_count_once_and_are_seen_once(self) -> None:
        store = Store(self.path, [AppRequest(id=ID1, name="Lark"), AppRequest(id=ID2, name="Zed"),
                                  AppRequest(id=ID3, name="Old", state="no_linux")])
        fresh = store.apply({ID1: ("found", FoundApp("chitup-office", "CHITUP Office", "chitup-office")),
                             ID2: ("searching", None), ID3: ("no_linux", None)}, now=50.0)
        self.assertEqual([ID1], [r.id for r in fresh])
        self.assertEqual((False, 50.0), (fresh[0].seen, fresh[0].answered))
        self.assertEqual([ID1], [r.id for r in store.unseen()])
        self.assertEqual(50.0, store.checked)
        self.assertEqual([], store.apply({ID1: ("found", fresh[0].app)}))   # the same answer again: nothing new
        self.assertTrue(store.mark_seen())
        self.assertFalse(store.mark_seen())
        self.assertEqual([], store.unseen())


class StatusTests(TempStore):
    def test_asks_by_id_and_reads_the_answers(self) -> None:
        site = FakeSite({"requests": [
            {"id": ID1, "state": "found", "app": found()},
            {"id": ID2, "state": "no_linux", "app": None},
            {"id": ID3, "state": "found", "app": None},              # no page: asked again later
            {"id": "d" * 32, "state": "found", "app": found()},      # not asked
            {"id": ID3, "state": "gone"}, "junk"]})
        answers = app_requests.statuses([ID1, ID2, ID3, "not-an-id"], http=site)
        self.assertEqual({ID1: ("found", FoundApp("chitup-office", "CHITUP Office", "chitup-office")),
                          ID2: ("no_linux", None)}, answers)
        self.assertEqual(f"https://apps-api.vietnamlinuxfamily.net/api/app-requests/status?ids={ID1}%2C{ID2}%2C{ID3}",
                         site.calls[0][0])
        self.assertIsNone(site.calls[0][1])

    def test_signed_in_the_account_s_requests_come_with_their_names(self) -> None:
        site = FakeSite({"requests": [
            {"id": ID1, "state": "searching", "app": None},                                   # asked here
            {"id": ID2, "state": "searching", "app": None, "name": " Canva\n", "asked_at": ASKED_AT},
            {"id": ID3, "state": "found", "app": found(), "name": "Office", "asked_at": "yesterday"},
            {"id": ID4, "state": "found", "app": None, "name": "Lark", "asked_at": ASKED_AT},   # no page yet
            {"id": "e" * 32, "state": "found", "app": found()},                               # not ours: no name
            {"id": "f" * 32, "state": "searching", "name": "!"}]})
        checked = app_requests.check([ID1], http=site, token="tok-1", account=LAN)
        self.assertEqual([f"https://apps-api.vietnamlinuxfamily.net/api/app-requests/status?ids={ID1}"],
                         [url for url, _body in site.calls])
        self.assertEqual(["tok-1"], site.tokens)
        office = FoundApp("chitup-office", "CHITUP Office", "chitup-office")
        self.assertEqual({ID1: ("searching", None), ID2: ("searching", None), ID3: ("found", office)},
                         checked.answers)
        self.assertEqual([AppRequest(id=ID2, name="Canva", asked=ASKED, account=LAN),
                          AppRequest(id=ID3, name="Office", state="found", app=office, account=LAN),
                          AppRequest(id=ID4, name="Lark", asked=ASKED, account=LAN)], list(checked.account))

    def test_signed_out_names_bring_nothing(self) -> None:
        site = FakeSite({"requests": [{"id": ID2, "state": "searching", "app": None, "name": "Canva"}]})
        self.assertEqual(Checked(), app_requests.check([ID1], http=site))
        self.assertEqual([""], site.tokens)

    def test_signed_in_with_no_requests_here_the_account_is_still_asked(self) -> None:
        site = FakeSite({"requests": []})
        # The account has none: the whole list, so the ones it kept here and no longer has leave (Store.take).
        self.assertEqual(Checked(email=LAN, complete=True), app_requests.check([], http=site, token="tok-1", account=LAN))
        self.assertEqual(["https://apps-api.vietnamlinuxfamily.net/api/app-requests/status?ids="],
                         [url for url, _body in site.calls])
        store = Store(self.path)
        site = FakeSite({"requests": [{"id": ID2, "state": "no_linux", "app": None, "name": "Canva",
                                       "asked_at": ASKED_AT}]})
        fresh = app_requests.refresh(store, http=site, now=70.0, token="tok-1", account=LAN)
        self.assertEqual([(ID2, "no_linux", LAN)], [(r.id, r.state, r.account) for r in fresh])
        self.assertEqual([ID2], [r.id for r in Store.load().requests])

    def test_signed_in_the_answer_says_whether_it_holds_the_whole_account(self) -> None:
        rows = [{"id": f"{i:032x}", "state": "searching", "app": None, "name": f"App {i}", "asked_at": ASKED_AT}
                for i in range(3)]
        checked = app_requests.check([], http=FakeSite({"requests": rows}), token="tok-1", account=LAN)
        self.assertEqual((LAN, True), (checked.email, checked.complete))
        many = [{**rows[0], "id": f"{i:032x}"} for i in range(app_requests.MAX_IDS)]
        checked = app_requests.check([], http=FakeSite({"requests": many}), token="tok-1", account=LAN)
        self.assertFalse(checked.complete)    # the site sends the newest 50: older ones may be missing
        self.assertFalse(app_requests.check([ID1], http=FakeSite({"requests": []})).complete)

    def test_forget_takes_requests_off_the_account(self) -> None:
        site = FakeSite(lambda url, body: {"removed": True})
        self.assertEqual([ID1, ID2], app_requests.forget_all([ID1, ID2], http=site, token="tok-1"))
        self.assertEqual([(f"https://apps-api.vietnamlinuxfamily.net/api/app-requests/{ID1}/account", None, "DELETE"),
                          (f"https://apps-api.vietnamlinuxfamily.net/api/app-requests/{ID2}/account", None, "DELETE")],
                         site.calls)
        self.assertEqual(["tok-1", "tok-1"], site.tokens)
        # No network: kept for the next time. The site said no (a request it does not know): nothing more to do.
        self.assertEqual([], app_requests.forget_all([ID1], http=FakeSite(error=RequestError("network")), token="t"))
        self.assertEqual([ID1], app_requests.forget_all([ID1], http=FakeSite(error=RequestError("refused")), token="t"))
        self.assertEqual([], app_requests.forget_all([ID1], http=site, token=""))

    def test_refresh_signed_in_first_takes_the_removed_ones_off_the_account(self) -> None:
        store = Store(self.path, [AppRequest(id=ID2, name="Canva", account=LAN)], unlink=[(ID1, LAN), (ID3, "binh@example.com")])

        def answer(url, body):
            return {"removed": True} if url.endswith("/account") else {"requests": []}

        site = FakeSite(answer)
        app_requests.refresh(store, http=site, token="tok-1", account=LAN, now=10.0)
        self.assertEqual((f"https://apps-api.vietnamlinuxfamily.net/api/app-requests/{ID1}/account", None, "DELETE"),
                         site.calls[0])
        self.assertEqual([(ID3, "binh@example.com")], Store.load().unlink)
        self.assertEqual([], Store.load().requests)   # the account has no Canva any more

    def test_nothing_to_ask_asks_nothing(self) -> None:
        site = FakeSite({})
        self.assertEqual({}, app_requests.statuses(["x"], http=site))
        store = Store(self.path, [AppRequest(id=ID1, name="Lark", state="no_linux")])
        self.assertEqual([], app_requests.refresh(store, http=site))
        self.assertEqual([], site.calls)

    def test_refresh_saves(self) -> None:
        store = Store(self.path, [AppRequest(id=ID1, name="Lark")])
        site = FakeSite({"requests": [{"id": ID1, "state": "no_linux", "app": None}]})
        fresh = app_requests.refresh(store, http=site, now=70.0)
        self.assertEqual(["no_linux"], [r.state for r in fresh])
        saved = json.loads(self.path.read_text())
        self.assertEqual((70.0, "no_linux", False), (saved["checked"], saved["requests"][0]["state"],
                                                     saved["requests"][0]["seen"]))


class OpenRequestsTests(TempStore):
    """Help others find: the site's public list of the apps CaramOS users are looking for."""

    def answer(self, rows) -> dict:
        return {"searching": rows, "answered": [{"id": ID3, "name": "Zed", "state": "found"}]}

    def test_lists_what_others_look_for_without_ours(self) -> None:
        site = FakeSite(self.answer([
            {"id": ID1, "name": "Lark  Suite", "ask_count": 3, "notes": ["chat ở công ty", "  họp  "],
             "suggested": [{"slug": "mattermost", "name": "Mattermost", "votes": 2}], "software": None},
            {"id": ID2, "name": "Photoshop", "ask_count": 1, "notes": [], "suggested": []}]))
        others = app_requests.open_requests(http=site, skip={ID2})
        self.assertEqual([("https://apps-api.vietnamlinuxfamily.net/api/app-requests", None)], site.calls)
        self.assertEqual([OpenRequest(id=ID1, name="Lark Suite", ask_count=3, notes=("chat ở công ty", "họp"),
                                      suggested=("Mattermost",))], others)
        self.assertEqual("https://apps.vietnamlinuxfamily.net/community-help?suggest=" + ID1, others[0].help_url)

    def test_odd_rows_are_left_out_and_the_list_is_short(self) -> None:
        good = [{"id": f"{n:032x}", "name": f"App {n}"} for n in range(1, 15)]
        site = FakeSite(self.answer([
            "Lark", {"id": "../etc", "name": "Lark"}, {"id": ID1, "name": "x"}, {"id": ID2, "name": 7},
            {"id": ID3, "name": "Zalo", "ask_count": "many", "notes": "chat", "suggested": [{"slug": "x"}, "y"]},
            *good]))
        others = app_requests.open_requests(http=site)
        self.assertEqual(app_requests.MAX_OPEN, len(others))
        self.assertEqual(OpenRequest(id=ID3, name="Zalo"), others[0])
        self.assertEqual("App 1", others[1].name)

    def test_odd_answers_are_refused(self) -> None:
        for answer in (None, [], {"searching": "Lark"}, {"answered": []}):
            with self.assertRaises(RequestError) as caught:
                app_requests.open_requests(http=FakeSite(answer))
            self.assertEqual("refused", caught.exception.kind)


class LoginTests(TempStore):
    def test_due_only_with_waiting_requests_and_not_too_often(self) -> None:
        store = Store(self.path)
        self.assertFalse(app_requests.due(store, now=10_000.0))
        store.requests = [AppRequest(id=ID1, name="Lark")]
        self.assertTrue(app_requests.due(store, now=10_000.0))
        store.checked = 10_000.0 - 60
        self.assertFalse(app_requests.due(store, now=10_000.0))
        store.checked = 10_000.0 - app_requests.LOGIN_EVERY
        self.assertTrue(app_requests.due(store, now=10_000.0))
        store.checked = 20_000.0   # a clock set back
        self.assertTrue(app_requests.due(store, now=10_000.0))

    def test_tells_about_new_answers(self) -> None:
        store = Store(self.path, [AppRequest(id=ID1, name="Lark")])
        told = []
        site = FakeSite({"requests": [{"id": ID1, "state": "found", "app": found()}]})
        self.assertEqual(0, app_requests.at_login(store=store, http=site, notify=lambda *text: told.append(text)))
        self.assertEqual([("Lark is in the App Center now",
                           "The app you asked for was found. Open the App Center to install it.")], told)
        self.assertEqual(1, len(Store.load().unseen()))
        # Checked: not again at the next login soon after.
        self.assertEqual(0, app_requests.at_login(http=site, notify=lambda *text: told.append(text)))
        self.assertEqual(1, len(site.calls))

    def test_no_answer_no_network_or_an_error_tells_nothing(self) -> None:
        told = []
        notify = lambda *text: told.append(text)
        store = Store(self.path, [AppRequest(id=ID1, name="Lark")])
        site = FakeSite({"requests": [{"id": ID1, "state": "searching", "app": None}]})
        app_requests.at_login(store=store, http=site, notify=notify, wait_network=lambda: False)
        self.assertEqual([], site.calls)
        app_requests.at_login(store=store, http=site, notify=notify)
        app_requests.at_login(store=Store(self.path, [AppRequest(id=ID2, name="Zed")]),
                              http=FakeSite(error=RequestError("network")), notify=notify)
        self.assertEqual([], told)

    def test_signed_in_the_login_check_asks_with_the_account_and_tells_about_its_answers(self) -> None:
        account.save(member())
        store = Store(self.path)
        self.assertFalse(app_requests.due(store, now=10_000.0))
        self.assertTrue(app_requests.due(store, now=10_000.0, signed_in=True))
        told = []
        site = FakeSite({"requests": [{"id": ID2, "state": "found", "app": found(), "name": "Office",
                                       "asked_at": ASKED_AT}]})
        app_requests.at_login(store=store, http=site, notify=lambda *text: told.append(text),
                              signed_in=lambda: member(token="tok-2"))
        self.assertEqual(["tok-2"], requests_tokens(site))
        self.assertEqual([("Office is in the App Center now",
                           "The app you asked for was found. Open the App Center to install it.")], told)
        self.assertEqual([(ID2, LAN, False)], [(r.id, r.account, r.seen) for r in Store.load().requests])

    def test_a_token_that_cannot_be_renewed_asks_as_this_computer(self) -> None:
        account.save(member())
        store = Store(self.path, [AppRequest(id=ID1, name="Lark"), AppRequest(id=ID2, name="Canva", account=LAN)])

        def expired():
            raise AccountError("expired")

        site = FakeSite({"requests": [{"id": ID1, "state": "searching", "app": None}]})
        app_requests.at_login(store=store, http=site, notify=lambda *text: None, signed_in=expired)
        self.assertEqual([""], requests_tokens(site))
        self.assertEqual([ID1, ID2], [r.id for r in Store.load().requests])   # the window signs out, not this

    def test_the_login_check_drops_the_requests_of_an_account_signed_out(self) -> None:
        store = Store(self.path, [AppRequest(id=ID1, name="Lark", state="no_linux"),
                                  AppRequest(id=ID2, name="Canva", account=LAN)])
        site = FakeSite({"requests": []})
        app_requests.at_login(store=store, http=site, notify=lambda *text: None,
                              signed_in=lambda: self.fail("nobody is signed in"))
        self.assertEqual([], site.calls)
        self.assertEqual([ID1], [r.id for r in Store.load().requests])

    def test_the_check_starts_when_signed_in_even_without_requests_here(self) -> None:
        with patch("subprocess.Popen") as popen:
            account.save(member())
            app_requests.start_login_check()
        popen.assert_called_once()

    def test_notice_texts(self) -> None:
        lark = AppRequest(id=ID1, name="Lark", state="no_linux")
        self.assertEqual("No Linux version of Lark yet", app_requests.notice_text([lark])[0])
        both = [lark, AppRequest(id=ID2, name="Zed", state="found", app=FoundApp("zed", "Zed"))]
        self.assertEqual(("2 apps you asked for have an answer", "Lark, Zed"), app_requests.notice_text(both))

    def test_the_check_starts_its_own_process_only_when_due(self) -> None:
        with patch("subprocess.Popen") as popen:
            app_requests.start_login_check()
            popen.assert_not_called()
            store = Store(self.path, [AppRequest(id=ID1, name="Lark")])
            store.save()
            app_requests.start_login_check()
        command = popen.call_args.args[0]
        self.assertEqual(["-m", "caramos_app_center.app_requests", "--at-login"], command[1:])
        self.assertTrue(popen.call_args.kwargs["start_new_session"])


@NEEDS_DISPLAY
class RequestsViewTests(GtkCase, TempStore):
    def setUp(self) -> None:
        GtkCase.setUp(self)
        TempStore.setUp(self)

    def view(self, store=None, send=None, check=None, open_requests=None, account_state=None, opener=None):
        from caramos_app_center.ui.requests import RequestsView

        self.installs, self.seen, self.toasts = [], [], []
        view = RequestsView(on_install=self.installs.append, on_seen=self.seen.append, store=store or Store(self.path),
                            add_toast=self.toasts.append, opener=opener,
                            send=send or (lambda name, note: AppRequest(id=ID1, name=name, note=note, asked=1.0)),
                            check=check or (lambda ids: Checked()),
                            open_requests=open_requests or (lambda skip=(): []), account_state=account_state,
                            reports_mine=lambda device, **signed: [])
        window = self.Gtk.Window()
        window.set_child(view)
        self.addCleanup(window.destroy)
        return view

    def test_sends_and_lists_the_request(self) -> None:
        sent = []
        view = self.view(send=lambda name, note: sent.append((name, note)) or AppRequest(id=ID1, name=name, note=note))
        self.assertFalse(view.button.get_sensitive())
        view.ask("  Lark  Suite ")
        self.assertEqual("Lark Suite", view.name.get_text())
        self.assertTrue(view.button.get_sensitive())
        view.note.set_text("chat at work")
        view.button.emit("clicked")
        wait_for(lambda: "Asked from this computer" in self.labels(view))
        self.assertEqual([("Lark Suite", "chat at work")], sent)
        self.assertIn("Being looked for", self.labels(view))
        self.assertEqual(("", ""), (view.name.get_text(), view.note.get_text()))
        self.assertEqual([ID1], [r.id for r in Store.load().requests])
        self.assertIn("Sends only the name and the note you type: nothing about you or this computer.",
                      self.labels(view))

    def test_a_failed_send_says_why_and_keeps_the_words(self) -> None:
        def fail(name, note):
            raise RequestError("rate-limited")

        view = self.view(send=fail)
        view.ask("Lark")
        view.button.emit("clicked")
        wait_for(lambda: view.sent_error.get_visible())
        self.assertEqual("This computer asked many times today. Try again tomorrow.", view.sent_error.get_label())
        self.assertEqual("Lark", view.name.get_text())
        self.assertTrue(view.button.get_sensitive())

    def test_found_apps_install_and_other_answers_say_so(self) -> None:
        store = Store(self.path, [
            AppRequest(id=ID1, name="Lark", state="found", app=FoundApp("chitup-office", "CHITUP Office",
                                                                         "chitup-office"), seen=False),
            AppRequest(id=ID2, name="Photoshop", state="no_linux", seen=False),
            AppRequest(id=ID3, name="Zed", state="found", app=FoundApp("zed", "Zed"))])
        store.save()
        asked = []
        view = self.view(store=store, check=lambda ids: asked.append(ids) or Checked())
        view.refresh()
        view.refresh()   # the sidebar's second call for the same click asks nothing more
        wait_for(lambda: not view.checking)
        self.assertEqual([[ID1, ID3]], asked)
        self.assertEqual([0], self.seen[-1:])
        self.assertEqual([], Store.load().unseen())
        labels = self.labels(view)
        for text in ("Found", "No Linux version yet", "Lark", "Photoshop"):
            self.assertIn(text, labels)
        self.assertTrue(any(text.startswith("Found as CHITUP Office") for text in labels))   # another name
        self.assertFalse(any(text.startswith("Found as Zed") for text in labels))
        self.click(view, "Install")
        self.assertEqual(["caramos-app://install/chitup-office"], self.installs)
        self.assertIn("See the page", self.buttons(view))   # found, but nothing the App Center installs

    def test_a_found_app_installed_already_opens(self) -> None:
        # Round 2 (13/12): Zalo, found and installed meanwhile, still said Install.
        store = Store(self.path, [AppRequest(id=ID1, name="Zalo", state="found",
                                             app=FoundApp("zalo", "Zalo", "zalo-full"), seen=True)])
        store.save()
        opened, installed = [], set()
        view = self.view(store=store, opener=lambda install_id: (lambda: opened.append(install_id))
                         if install_id in installed else None)
        self.assertIn("Install", self.buttons(view))
        self.assertNotIn("Open", self.buttons(view))
        installed.add("zalo-full")
        view.installed_changed()
        self.assertNotIn("Install", self.buttons(view))
        self.click(view, "Open")
        self.assertEqual(["zalo-full"], opened)
        self.assertEqual([], self.installs)

    def test_an_answer_shows_once_the_site_says_it(self) -> None:
        Store(self.path, [AppRequest(id=ID1, name="Photoshop")]).save()
        view = self.view(check=lambda ids: Checked({ID1: ("no_linux", None)}))
        view.refresh()
        view.refresh()
        wait_for(lambda: not view.checking)
        self.assertIn("No Linux version yet", self.labels(view))
        self.assertNotIn("Being looked for", self.labels(view))
        saved = Store.load().requests[0]
        self.assertEqual(("no_linux", True), (saved.state, saved.seen))

    def test_answers_that_cannot_be_read_say_so(self) -> None:
        Store(self.path, [AppRequest(id=ID1, name="Photoshop")]).save()

        def fail(ids):
            raise RequestError("refused")

        view = self.view(check=fail)
        view.refresh()
        wait_for(lambda: not view.checking)
        self.assertIn("Could not read the answers from the apps site. Try again later.", self.labels(view))
        self.assertIn("Being looked for", self.labels(view))

    def test_remove_takes_it_off_the_list(self) -> None:
        store = Store(self.path, [AppRequest(id=ID1, name="Lark", state="no_linux")])
        view = self.view(store=store)
        remove = [b for b in self.widgets(view, self.Gtk.Button) if b.get_tooltip_text() == "Remove from this list"]
        remove[0].emit("clicked")
        self.assertNotIn("Lark", self.labels(view))
        self.assertEqual([], Store.load().requests)

    def test_remove_says_so_with_undo(self) -> None:
        store = Store(self.path, [AppRequest(id=ID1, name="Lark", state="no_linux"), AppRequest(id=ID2, name="Canva")])
        view = self.view(store=store)
        remove = [b for b in self.widgets(view, self.Gtk.Button) if b.get_tooltip_text() == "Remove from this list"]
        remove[1].emit("clicked")
        toast = self.toasts[-1]
        self.assertEqual(("Removed Canva from the list", "Undo"), (toast.get_title(), toast.get_button_label()))
        self.assertNotIn("Canva", self.labels(view))
        toast.emit("button-clicked")
        toast.emit("dismissed")
        self.assertEqual(["Lark", "Canva"], [r.name for r in Store.load().requests])
        self.assertIn("Canva", self.labels(view))

    def opened(self) -> list[str]:
        """Patch the web browser: the addresses the view opens."""

        urls: list[str] = []
        opener = patch("caramos_app_center.ui.requests.open_uri", lambda _widget, url: urls.append(url))
        opener.start()
        self.addCleanup(opener.stop)
        return urls

    def test_help_others_find_lists_their_apps_and_suggest_opens_the_site(self) -> None:
        urls = self.opened()
        lark = OpenRequest(id=ID2, name="Lark", ask_count=3, notes=("chat ở công ty",), suggested=("Mattermost",))
        view = self.view(open_requests=lambda skip=(): [lark])
        self.assertIn("Asking the apps site…", self.labels(view))
        view.refresh()
        wait_for(lambda: view.others is not None)
        labels = self.labels(view)
        for text in ("Help others find", "Lark", "3 asks", "See all on the Community help page"):
            self.assertIn(text, labels)
        self.assertIn("chat ở công ty. Suggested: Mattermost", labels)
        self.click(view, "Suggest")
        self.assertEqual(["https://apps.vietnamlinuxfamily.net/community-help?suggest=" + ID2], urls)
        row = next(r for r in self.widgets(view, self.Gtk.ListBoxRow)
                   if (r.get_tooltip_text() or "").endswith("community-help in the web browser"))
        row.get_parent().emit("row-activated", row)
        self.assertEqual("https://apps.vietnamlinuxfamily.net/community-help", urls[-1])

    def test_our_own_requests_are_not_in_help_others_find(self) -> None:
        Store(self.path, [AppRequest(id=ID1, name="Lark")]).save()
        skipped = []
        mine = OpenRequest(id=ID1, name="Lark")
        view = self.view(open_requests=lambda skip=(): skipped.append(set(skip)) or [mine])
        view.refresh()
        wait_for(lambda: view.others is not None and not view.checking)
        self.assertEqual([{ID1}], skipped)
        self.assertNotIn("Suggest", self.buttons(view))
        self.assertTrue(any(text.startswith("Nobody is looking for an app right now.") for text in self.labels(view)))

    def test_a_list_that_cannot_be_read_says_so_and_is_asked_again(self) -> None:
        asked = []

        def fail(skip=()):
            asked.append(1)
            raise RequestError("network")

        view = self.view(open_requests=fail)
        view.refresh()
        wait_for(lambda: not view.loading_others)
        self.assertIn("Could not read the list from the apps site. Try again later.", self.labels(view))
        self.assertIn("See all on the Community help page", self.labels(view))
        view.refresh()
        wait_for(lambda: not view.loading_others)
        self.assertEqual(2, len(asked))

    def test_the_list_is_asked_again_only_after_a_while(self) -> None:
        from caramos_app_center.ui import requests

        asked = []
        view = self.view(open_requests=lambda skip=(): asked.append(1) or [])
        view.refresh()
        wait_for(lambda: view.others is not None)
        view.refresh()
        self.assertEqual(1, len(asked))
        view.others_at -= requests.OTHERS_EVERY + 1
        view.refresh()
        wait_for(lambda: not view.loading_others)
        self.assertEqual(2, len(asked))


@NEEDS_DISPLAY
class AccountRequestsViewTests(GtkCase, TempStore):
    """Signed in, the requests follow the VNLF account (owner 2026-12-12)."""

    def setUp(self) -> None:
        GtkCase.setUp(self)
        TempStore.setUp(self)

    def state(self, signed_in: Account | None):
        from caramos_app_center.ui.account import AccountState

        if signed_in is not None:
            account.save(signed_in)
        return AccountState(http=lambda *args, **kwargs: self.fail("no VNLF ID call: the token is good"))

    def test_signed_in_a_request_goes_with_the_token_and_the_page_says_so(self) -> None:
        sent = []
        view = RequestsViewTests.view(self, account_state=self.state(member()),
                                      send=lambda name, note, token="", account="": sent.append((name, token))
                                      or AppRequest(id=ID1, name=name, note=note))
        self.assertIn("Sends the name and the note you type, and keeps the request in your VNLF account: your other "
                      "computers signed in to it show it too.", self.labels(view))
        view.ask("Lark")
        view.button.emit("clicked")
        wait_for(lambda: Store.load().requests)
        self.assertEqual([("Lark", "tok-1")], sent)
        self.assertEqual("", Store.load().requests[0].account)

    def test_signed_in_the_list_brings_the_account_s_requests_from_other_computers(self) -> None:
        Store(self.path, [AppRequest(id=ID1, name="Lark", asked=ASKED + 60)]).save()
        office = FoundApp("chitup-office", "CHITUP Office", "chitup-office")
        asked = []

        def check(ids, token="", account=""):
            asked.append((ids, token, account))
            return Checked({ID1: ("searching", None), ID2: ("found", office)},
                           (AppRequest(id=ID2, name="Office", asked=ASKED, state="found", app=office, account=account),))

        view = RequestsViewTests.view(self, account_state=self.state(member()), check=check)
        view.refresh()
        wait_for(lambda: not view.checking)
        self.assertEqual([([ID1], "tok-1", LAN)], asked)
        labels = self.labels(view)
        self.assertIn("Your requests", labels)
        self.assertIn("Office", labels)
        self.assertTrue(any(text.endswith("from another computer") for text in labels), labels)
        self.click(view, "Install")
        self.assertEqual(["caramos-app://install/chitup-office"], self.installs)
        self.assertEqual([], Store.load().unseen())     # the section is open: seen

    def test_signed_in_remove_takes_it_off_the_account_once_the_undo_is_gone(self) -> None:
        Store(self.path, [AppRequest(id=ID1, name="Lark", linked=LAN), AppRequest(id=ID2, name="Canva", account=LAN)]).save()
        forgotten = []
        view = RequestsViewTests.view(self, store=Store.load(), account_state=self.state(member()))
        view._forget = lambda ids, token: forgotten.append((list(ids), token)) or list(ids)
        remove = [b for b in self.widgets(view, self.Gtk.Button) if b.get_tooltip_text() == "Remove from this list"]
        remove[1].emit("clicked")
        toast = self.toasts[-1]
        self.assertEqual("Removed Canva from the list, on all your computers", toast.get_title())
        self.assertEqual([], forgotten)            # not yet: Undo is still there
        toast.emit("dismissed")
        wait_for(lambda: forgotten and not Store.load().unlink)
        self.assertEqual([([ID2], "tok-1")], forgotten)
        self.assertEqual(["Lark"], [r.name for r in Store.load().requests])

    def test_signing_in_asks_the_account_and_signing_out_drops_its_requests(self) -> None:
        Store(self.path, [AppRequest(id=ID1, name="Lark", state="no_linux")]).save()
        state = self.state(None)
        asked = []

        def check(ids, token="", account=""):
            asked.append((ids, token))
            return Checked({ID2: ("no_linux", None)},
                           (AppRequest(id=ID2, name="Canva", asked=ASKED, state="no_linux", account=account),))

        view = RequestsViewTests.view(self, store=Store.load(), account_state=state, check=check)
        self.assertIn("Asked from this computer", self.labels(view))
        state.set(member())
        wait_for(lambda: "Canva" in self.labels(view))
        self.assertEqual([([], "tok-1")], asked)
        self.assertEqual([1], self.seen[-1:])          # the section is not open: the sidebar counts the answer
        self.assertEqual([ID2, ID1], [r.id for r in Store.load().requests])
        state.set(None)
        self.assertNotIn("Canva", self.labels(view))
        self.assertIn("Lark", self.labels(view))
        self.assertEqual([ID1], [r.id for r in Store.load().requests])
        self.assertIn("Sends only the name and the note you type: nothing about you or this computer.",
                      self.labels(view))

    def test_a_token_that_cannot_be_renewed_asks_as_this_computer(self) -> None:
        from caramos_app_center.ui.account import AccountState

        Store(self.path, [AppRequest(id=ID1, name="Lark")]).save()
        account.save(replace(member(), expires=0.0))

        def vnlf_id(*args, **kwargs):
            raise AccountError("network")

        asked = []
        view = RequestsViewTests.view(self, account_state=AccountState(http=vnlf_id),
                                      check=lambda ids, token="", account="": asked.append((ids, token)) or
                                      Checked({ID1: ("no_linux", None)}))
        view.refresh()
        wait_for(lambda: not view.checking)
        self.assertEqual([([ID1], "")], asked)
        self.assertIn("No Linux version yet", self.labels(view))


if __name__ == "__main__":
    unittest.main()
