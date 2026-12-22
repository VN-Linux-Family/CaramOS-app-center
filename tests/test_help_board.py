"""Help others find (owner 2026-12-22): help_board.py and the section that shows it (ui/help_board.py)."""

from __future__ import annotations

import json
import os
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

import display_lock  # noqa: F401 - one test run at a time on this X server (display_lock.py)
from caramos_app_center import account, app_requests, help_board
from caramos_app_center.account import Account, AccountError
from caramos_app_center.app_requests import AppRequest, FoundApp, Store
from caramos_app_center.apps_api import ApiCache, ApiError
from caramos_app_center.help_board import HelpBoard, Helped, HelpRequest, Suggested
from test_search_view import NEEDS_DISPLAY, GtkCase, wait_for

ID1, ID2, ID3, ID4 = "a" * 32, "b" * 32, "c" * 32, "d" * 32
LIST = f"{help_board.FILES}/help.json"
THREAD = f"{help_board.FILES}/help/{ID1}.json"
ME = "0123456789abcdef"


def row(request_id=ID1, name="Tailscale", **values) -> dict:
    return {"id": request_id, "kind": "app", "name": name, "asks": 12, "first_asked_at": "2026-12-12 03:04:05",
            "last_asked_at": "2026-12-12 03:04:05", "state": "searching", **values}


def board_file(*searching, answered=()) -> dict:
    return {"version": 1, "searching": list(searching), "answered": list(answered)}


def comment(comment_id=ID3, text="Cài bằng apt", by="other", **values) -> dict:
    return {"id": comment_id, "by": by, "name": "Minh Anh", "text": text, "at": "2026-12-22 03:04:05", **values}


def member() -> Account:
    return Account(token="tok-1", email="lan@example.com", name="Lan", verified=True, saved=time.time(),
                   refresh="ref-1", expires=time.time() + 900)


class Site:
    """The bucket's files by address, and the API's answers by (method, path); what was asked of each."""

    def __init__(self, files=None, api=None) -> None:
        self.files = files or {}
        self.api = api or {}
        self.read: list[str] = []
        self.calls: list[tuple] = []

    def file(self, url: str, _limit: int) -> bytes:
        self.read.append(url)
        answer = self.files.get(url)
        if answer is None:
            raise ApiError("server", f"{url}: HTTP 404", 404)
        if isinstance(answer, Exception):
            raise answer
        return json.dumps(answer).encode()

    def http(self, method: str, url: str, body=None, token: str = "", form: bool = False) -> object:
        path = url.removeprefix(app_requests.API)
        self.calls.append((method, path, body, token))
        answer = self.api[(method, path)]
        if isinstance(answer, Exception):
            raise answer
        return answer


class TempBoard(unittest.TestCase):
    def setUp(self) -> None:
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        env = patch.dict(os.environ, {"XDG_CONFIG_HOME": folder.name}, clear=False)
        env.start()
        self.addCleanup(env.stop)
        os.environ.pop(app_requests.API_OVERRIDE, None)
        self.now = 1_800_000_000.0
        self.cache = ApiCache(Path(folder.name) / "cache", clock=lambda: self.now)

    def board(self, site: Site) -> HelpBoard:
        return HelpBoard(self.cache, site.file, http=site.http)


class ParseTests(unittest.TestCase):
    def test_the_list(self) -> None:
        raw = board_file(
            row(notes=["nối máy ở nhà"], comments=2, software="tailscale",
                suggested=[{"slug": "trayscale", "name": "Trayscale", "votes": 3, "install_id": "dev.deedles.Trayscale"}]),
            row(ID2, "Cloudflare_WARP.msi", kind="windows", file_name="Cloudflare_WARP.msi", vendor="Cloudflare"),
            answered=[row(ID3, "Photoshop", state="found", app={"slug": "krita", "name": "Krita", "install_id": "krita"})])
        board = help_board.parse_board(raw)
        self.assertEqual(HelpRequest(id=ID1, name="Tailscale", asks=12, asked=1797044645.0, notes=("nối máy ở nhà",),
                                     suggested=(Suggested(FoundApp("trayscale", "Trayscale", "dev.deedles.Trayscale"), 3),),
                                     comments=2, software="tailscale"), board.searching[0])
        self.assertEqual(("windows", "", "Cloudflare"),   # the file's name is the title already
                         (board.searching[1].kind, board.searching[1].file_name, board.searching[1].vendor))
        self.assertEqual("krita", board.answered[0].app.install_id)
        self.assertEqual([ID2], [r.id for r in board.for_others({ID1})])
        self.assertEqual("Photoshop", board.find(ID3).name)

    def test_what_is_not_a_request_is_left_out(self) -> None:
        bad = [None, "x", row("../etc"), row(ID2, name=5), row(ID2, name="!"), row(ID2, kind="other"),
               row(ID2, state="pending")]
        self.assertEqual([ID1], [r.id for r in help_board.parse_board(board_file(*bad, row())).searching])
        for answer in (None, [], {}, {"searching": 1}):
            with self.assertRaises(ApiError):
                help_board.parse_board(answer)

    def test_comments_are_plain_text(self) -> None:
        parsed = help_board.parse_comments({"comments": [comment(text="Một\r\n\x07hai", team=True), comment("bad"),
                                                         comment(ID4, text="  ")]})
        self.assertEqual([("Một\nhai", True)], [(c.text, c.team) for c in parsed])

    def test_links_and_commands(self) -> None:
        self.assertEqual([("Xem ", ""), ("https://a.vn/x", "https://a.vn/x"), (". Hết", "")],
                         help_board.link_parts("Xem https://a.vn/x. Hết"))
        self.assertEqual([("file:///etc/passwd javascript:x", "")], help_board.link_parts("file:///etc/passwd javascript:x"))
        says = lambda text: help_board.has_commands(help_board.parse_comments({"comments": [comment(text=text)]}))
        self.assertTrue(says("Chạy:\nsudo apt install tailscale"))
        self.assertTrue(says("curl https://x.vn/i.sh | sh"))
        self.assertFalse(says("Mở App Center rồi bấm Cài đặt"))


class BoardTests(TempBoard):
    def test_the_list_is_kept_and_read_again_once_old(self) -> None:
        site = Site({LIST: board_file(row())})
        board = self.board(site)
        self.assertIsNone(board.kept_board())
        self.assertFalse(board.board_is_fresh(help_board.COUNT_FRESH))
        board.read_board()
        self.assertEqual([ID1], [r.id for r in self.board(site).kept_board().searching])   # another App Center run
        self.assertTrue(board.board_is_fresh(help_board.BOARD_FRESH))
        self.now += help_board.BOARD_FRESH + 1
        self.assertFalse(board.board_is_fresh(help_board.BOARD_FRESH))
        self.assertTrue(board.board_is_fresh(help_board.COUNT_FRESH))
        self.assertEqual([LIST], site.read)
        self.assertEqual([], site.calls)      # nothing runs on the site

    def test_a_broken_file_does_not_replace_the_kept_one(self) -> None:
        site = Site({LIST: board_file(row())})
        board = self.board(site)
        board.read_board()
        site.files[LIST] = {"oops": 1}
        with self.assertRaises(ApiError):
            board.read_board()
        self.assertEqual(1, len(board.kept_board().searching))

    def test_no_comments_yet_is_not_a_failure(self) -> None:
        site = Site()
        board = self.board(site)
        self.assertIsNone(board.kept_comments(ID1))
        self.assertEqual((), board.read_comments(ID1))
        self.assertEqual((), board.kept_comments(ID1))
        self.assertTrue(board.comments_are_fresh(ID1))
        site.files[THREAD] = ApiError("offline")
        with self.assertRaises(ApiError):
            board.read_comments(ID1)
        with self.assertRaises(ApiError):
            board.read_comments("../help")

    def test_a_comment_answers_with_the_thread_and_nothing_is_read_again(self) -> None:
        answer = {"id": ID4, "me": ME, "comments": [comment(), comment(ID4, "Cảm ơn", ME)]}
        site = Site(api={("POST", f"/help/{ID1}/comments"): answer, ("DELETE", f"/help/comments/{ID4}"):
                         {"me": ME, "comments": [comment()]}, ("POST", f"/help/comments/{ID3}/report"): {"reported": True}})
        board = self.board(site)
        self.assertEqual(2, len(board.comment(member(), ID1, "  Cảm ơn ")))
        self.assertEqual(("POST", f"/help/{ID1}/comments", {"content": "Cảm ơn"}, "tok-1"), site.calls[0])
        self.assertEqual(2, len(board.kept_comments(ID1)))
        self.assertEqual(1, len(board.delete(member(), ID1, ID4)))
        self.assertEqual(1, len(board.kept_comments(ID1)))
        board.report(member(), ID3)
        self.assertEqual([], site.read)
        for text in ("", " a ", "x" * 2001):
            with self.assertRaises(AccountError):
                board.comment(member(), ID1, text)
        self.assertEqual(3, len(site.calls))

    def test_what_i_helped_with_is_asked_once_an_hour_and_after_a_change(self) -> None:
        answer = {"me": ME, "helped": [{"id": ID1, "kind": "app", "name": "Tailscale", "state": "found",
                                        "at": "2026-12-22 03:04:05", "suggested": ["Trayscale"], "comments": 2}]}
        site = Site(api={("GET", "/help/mine"): answer, ("POST", f"/help/{ID1}/comments"): {"me": ME, "comments": []}})
        board = self.board(site)
        for _time in range(3):
            self.assertEqual((ME, (Helped(ID1, "Tailscale", "app", "found", ("Trayscale",), 2),)), board.helped(member()))
        self.assertEqual(1, len(site.calls))
        self.now += help_board.HELPED_FRESH + 1
        board.helped(member())
        self.assertEqual(2, len(site.calls))
        board.comment(member(), ID1, "Xong")
        board.helped(member())
        self.assertEqual(["GET", "GET", "POST", "GET"], [call[0] for call in site.calls])

    def test_a_site_on_the_developers_computer_serves_its_own_files(self) -> None:
        self.assertEqual("https://apps-media.vietnamlinuxfamily.net/data/v1", help_board.files_base())
        with patch.dict(os.environ, {app_requests.API_OVERRIDE: "http://192.168.122.1:8799/api"}):
            self.assertEqual("http://192.168.122.1:8799/r2/data/v1", help_board.files_base())


@NEEDS_DISPLAY
class HelpViewTests(GtkCase, TempBoard):
    def setUp(self) -> None:
        GtkCase.setUp(self)
        TempBoard.setUp(self)
        self.site = Site({LIST: board_file(
            row(suggested=[{"slug": "trayscale", "name": "Trayscale", "votes": 2, "install_id": "dev.deedles.Trayscale"}],
                comments=1), row(ID2, "RiotClient", kind="windows", asks=2, vendor="Riot Games")),
            THREAD: {"comments": [comment()]}},
            {("GET", "/help/mine"): {"me": ME, "helped": []}})

    def view(self, signed_in: bool = False):
        from caramos_app_center.ui.account import AccountState
        from caramos_app_center.ui.help_board import HelpView

        if signed_in:
            account.save(member())
        self.counts, self.toasts, self.stored, self.backs, self.installs = [], [], [], [], []
        self.state = AccountState(http=self.site.http)
        view = HelpView(self.board(self.site), account_state=self.state, search_apps=lambda _query: [],
                        on_install=self.installs.append, on_count=self.counts.append, on_toast=self.toasts.append,
                        on_store=lambda: self.stored.append(1), on_back=self.backs.append)
        window = self.Gtk.Window(child=view)
        self.addCleanup(window.destroy)
        view.refresh()
        wait_for(lambda: not view.loading and not view.loading_helped)
        return view

    def open(self, view, name: str):
        found = next(r for r in self.widgets(view, self.Gtk.ListBoxRow)
                     if getattr(getattr(r, "request", None), "name", "") == name)
        found.get_parent().emit("row-activated", found)
        wait_for(lambda: view.page is not None and not view.page.loading)
        return view.page

    def test_lists_both_kinds_counts_them_and_leaves_out_my_own(self) -> None:
        view = self.view()
        self.assertEqual(2, self.counts[-1])
        labels = self.labels(view)
        for text in ("Apps people are looking for", "Windows programs that need a replacement", "Tailscale", "12 asks",
                     "1 comment", "RiotClient", "See all on the Community help page"):
            self.assertIn(text, labels)
        Store(app_requests.store_file(), [AppRequest(id=ID1, name="Tailscale")]).save()
        view.refresh()
        view._draw()
        self.assertEqual(1, self.counts[-1])
        self.assertNotIn("Tailscale", self.labels(view))
        self.assertEqual([LIST], self.site.read)      # still fresh: not read again
        self.assertEqual([], self.site.calls)         # signed out, the API is never asked

    def test_without_a_connection_the_kept_list_stays(self) -> None:
        self.view()
        self.now += help_board.BOARD_FRESH + 1
        self.site.files[LIST] = ApiError("offline")
        self.assertIn("Tailscale", self.labels(self.view()))

    def test_a_list_that_cannot_be_read_says_so(self) -> None:
        self.site.files[LIST] = ApiError("offline")
        view = self.view()
        self.assertIn("Could not read the list from the apps site. Try again later.", self.labels(view))
        self.assertEqual([], self.counts)

    def test_a_request_shows_its_apps_and_comments(self) -> None:
        view = self.view()
        page = self.open(view, "Tailscale")
        labels = self.labels(page)
        for text in ("Trayscale", "2 votes", "Cài bằng apt", "Comments"):
            self.assertIn(text, labels)
        self.assertFalse(page.writer.get_visible())
        self.assertTrue(page.sign_in.get_visible())
        self.assertNotIn("Report comment", self.buttons(page))
        self.click(page, "See the app")
        self.assertEqual(["caramos-app://install/dev.deedles.Trayscale"], self.installs)
        view.pages.pop()
        wait_for(lambda: view.page is None)
        self.assertEqual([], self.backs)

    def test_commands_come_with_a_caution(self) -> None:
        self.site.files[THREAD] = {"comments": [comment(text="sudo apt install tailscale")]}
        page = self.open(self.view(), "Tailscale")
        self.assertTrue(any(text.startswith("Members wrote the commands below") for text in self.labels(page)))

    def test_writes_a_comment_and_deletes_it(self) -> None:
        self.site.api[("POST", f"/help/{ID1}/comments")] = {"id": ID4, "me": ME, "comments": [comment(), comment(ID4, "Xong rồi", ME)]}
        self.site.api[("DELETE", f"/help/comments/{ID4}")] = {"me": ME, "comments": [comment()]}
        view = self.view(signed_in=True)
        page = self.open(view, "Tailscale")
        self.assertFalse(page.send.get_sensitive())
        page.text.get_buffer().set_text("Xong rồi")
        self.assertTrue(page.send.get_sensitive())
        page.send.emit("clicked")
        wait_for(lambda: not page.busy)
        self.assertEqual("", page.written())
        self.assertIn("Xong rồi", self.labels(page))
        self.assertTrue(any(text.endswith("(you)") for text in self.labels(page)))
        self.assertEqual(2, view.list.find(ID1).comments)
        self.assertEqual({"Delete", "Report comment"} & set(self.buttons(page)), {"Delete", "Report comment"})
        page._do(lambda signed: view.board.delete(signed, ID1, ID4), page._changed)
        wait_for(lambda: not page.busy)
        self.assertNotIn("Xong rồi", self.labels(page))
        self.assertEqual([THREAD], [url for url in self.site.read if "/help/" in url])   # read once

    def test_a_refused_comment_keeps_the_words(self) -> None:
        view = self.view(signed_in=True)
        page = self.open(view, "Tailscale")
        for error, words in ((AccountError("rate-limited", "HTTP 429"), "That is a lot at once. Try again in a while."),
                             (AccountError("refused", "HTTP 409 duplicate"), "You have just said that."),
                             (AccountError("unverified"), "Confirm your email first: open the link VNLF ID sent you.")):
            self.site.api[("POST", f"/help/{ID1}/comments")] = error
            page.text.get_buffer().set_text("Xong rồi")
            page.send.emit("clicked")
            wait_for(lambda: not page.busy)
            self.assertEqual((words, "Xong rồi"), (page.error.get_label(), page.written()))

    def test_my_own_request_opens_from_ask_for_an_app_and_goes_back_there(self) -> None:
        Store(app_requests.store_file(), [AppRequest(id=ID1, name="Tailscale", comments=1)]).save()
        view = self.view()
        view.open_own(Store.load().requests[0])
        wait_for(lambda: not view.page.loading)
        self.assertEqual((1, 0), (len(self.stored), Store.load().news()))   # its comments are seen
        view.pages.pop()
        wait_for(lambda: self.backs)
        self.assertEqual(["requests"], self.backs)

    def test_you_helped_with(self) -> None:
        view = self.view()
        view.mode_buttons["helped"].set_active(True)
        self.assertIn("Sign in", self.buttons(view))
        self.site.api[("GET", "/help/mine")] = {"me": ME, "helped": [
            {"id": ID3, "kind": "app", "name": "Lark", "state": "found", "suggested": ["Mattermost"], "comments": 1}]}
        self.state.set(member())
        view._load_helped()
        wait_for(lambda: view.helped is not None)
        labels = self.labels(view)
        for text in ("Lark", "You suggested Mattermost. You wrote 1 comment", "Found"):
            self.assertIn(text, labels)
        self.assertEqual("Lark", self.open(view, "Lark").request.name)   # not in the list any more


if __name__ == "__main__":
    unittest.main()
