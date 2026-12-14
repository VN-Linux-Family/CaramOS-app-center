"""Reviews of an app (owner 2026-12-14): what the apps site answers (reviews.py) and the Reviews section of an app's
page (ui/reviews.py): read only once shown, a page at a time, newest or most helpful first; writing, changing and
deleting the own review, replying and Helpful need the account; writing only for an installed app; a review is
reported as a report about the app; failures are a quiet line."""

from __future__ import annotations

import datetime
import os
import tempfile
import threading
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from caramos_app_center import account, reviews
from caramos_app_center.account import Account, AccountError
from caramos_app_center.app_reports import Subject
from test_search_view import CATALOG, NEEDS_DISPLAY, GtkCase, settle, site_app, wait_for

API = "https://apps-api.vietnamlinuxfamily.net/api"
R1, R2, R3 = "1" * 32, "2" * 32, "3" * 32


def raw_review(review_id=R1, rating=4, content="Dùng ổn, mở nhanh.", **extra) -> dict:
    return {"id": review_id, "rating": rating, "title": None, "content": content, "helpful_count": 0,
            "created_at": "2026-12-13 20:30:00", "user_display_name": "Lan", "mine": False, "helpful": False,
            "replies": [], **extra}


def raw_page(items=None, *, page=1, total_pages=1, mine=None, average=4.0, count=None, app_id="a1",
             slug="org.gimp.GIMP", sort="newest") -> dict:
    items = [raw_review()] if items is None else items
    return {"app": {"id": app_id, "slug": slug, "avg_rating": average,
                    "review_count": len(items) if count is None else count},
            "reviews": items, "mine": mine, "sort": sort, "page": page, "limit": 10,
            "total": len(items) if count is None else count, "total_pages": total_pages}


class FakeSite:
    """The apps site: answers by (method, path without the query), and what was asked."""

    def __init__(self, answers=None) -> None:
        self.answers = dict(answers or {})
        self.calls: list[tuple[str, str, dict | None, str]] = []
        self.hold: threading.Event | None = None

    def __call__(self, method: str, url: str, body: dict | None = None, token: str = "", form: bool = False):
        path = url.removeprefix(API)
        self.calls.append((method, path, body, token))
        if self.hold is not None:
            self.hold.wait(10)
        answer = self.answers.get((method, path.split("?")[0]))
        if callable(answer):
            answer = answer(path, body, token)
        if isinstance(answer, Exception):
            raise answer
        return answer

    def asked(self, method: str, start: str) -> list:
        return [call for call in self.calls if call[0] == method and call[1].startswith(start)]


def member(token="tok-1") -> Account:
    return Account(token=token, email="lan@example.com", name="Lan", verified=True, saved=time.time(),
                   refresh="ref-1", expires=time.time() + 900)


class TextTests(unittest.TestCase):
    def test_text_keeps_lines_drops_control_characters_and_cuts_at_the_limit(self) -> None:
        self.assertEqual(reviews.clean_text("  Tốt\r\n\r\n\r\n\r\nNhanh\x00\x07 \t ", 100), "Tốt\n\nNhanh")
        self.assertEqual(reviews.clean_text("x" * 50, 10), "x" * 10)
        self.assertEqual(reviews.clean_text(None, 10), "")

    def test_what_the_site_would_refuse(self) -> None:
        self.assertEqual(reviews.text_problem("  \n ", 10), "empty")
        self.assertEqual(reviews.text_problem("x" * 11, 10), "long")
        self.assertEqual(reviews.text_problem(" ổn ", 10), "")

    def test_stars_to_the_nearest_half(self) -> None:
        self.assertEqual(reviews.stars(4.3), (4, 1, 0))
        self.assertEqual(reviews.stars(4.2), (4, 0, 1))
        self.assertEqual(reviews.stars(5), (5, 0, 0))
        self.assertEqual(reviews.stars(None), (0, 0, 5))
        self.assertEqual(reviews.stars(float("nan")), (0, 0, 5))

    def test_the_day_is_the_local_day(self) -> None:
        hanoi = datetime.timezone(datetime.timedelta(hours=7))
        self.assertEqual(reviews.day("2026-12-13 20:30:00", "vi", hanoi), "14/12/2026")
        self.assertEqual(reviews.day("2026-12-13 20:30:00", "en", hanoi), "14 Dec 2026")
        self.assertEqual(reviews.day("yesterday", "vi", hanoi), "")

    def test_a_report_note_says_which_review_whose_and_why(self) -> None:
        review = reviews.Review(id=R1, rating=1, title="", text="Mua ngay tại shop abc " * 20, author="Spam Bot",
                                created="2026-12-13 20:30:00")
        note = reviews.report_note(review, "spam", "  quảng cáo  shop ", words={"spam": "Quảng cáo"})
        self.assertIn(R1, note)
        self.assertIn("Spam Bot (1/5)", note)
        self.assertIn("Lý do: Quảng cáo.", note)
        self.assertTrue(note.endswith("quảng cáo shop"))
        self.assertLess(len(note), 400)


class ParseTests(unittest.TestCase):
    def test_a_page_with_replies_mine_and_votes(self) -> None:
        raw = raw_page([raw_review(R1, helpful=True, helpful_count=3,
                                   replies=[{"id": "x1", "content": "Bản nào?", "user_display_name": "Minh",
                                             "created_at": "2026-12-14 01:00:00", "mine": True}]),
                        raw_review(R2, rating=2, mine=True)],
                       mine=raw_review(R2, rating=2, mine=True), average=3.0, count=12, total_pages=2)
        page = reviews.parse_page(raw)
        self.assertEqual((page.app_id, page.slug, page.average, page.count, page.total_pages), ("a1", "org.gimp.GIMP",
                                                                                               3.0, 12, 2))
        self.assertTrue(page.more)
        first = page.reviews[0]
        self.assertEqual((first.rating, first.helpful, first.helpful_count, first.author), (4, True, 3, "Lan"))
        self.assertEqual(first.replies[0].text, "Bản nào?")
        self.assertTrue(first.replies[0].mine)
        self.assertEqual(page.mine.id, R2)

    def test_reviews_that_are_not_what_the_site_writes_are_left_out(self) -> None:
        bad = [raw_review("short"), raw_review(R1, rating=0), raw_review(R2, rating=True), raw_review(R3, content=" "),
               "text", {"id": 5}]
        page = reviews.parse_page(raw_page(bad + [raw_review(R1, user_display_name="  A\nB  " + "x" * 200)]))
        self.assertEqual([r.id for r in page.reviews], [R1])
        self.assertLessEqual(len(page.reviews[0].author), reviews.NAME_MAX)
        self.assertNotIn("\n", page.reviews[0].author)

    def test_no_reviews_means_no_average(self) -> None:
        page = reviews.parse_page(raw_page([], average=0, count=0))
        self.assertIsNone(page.average)
        self.assertFalse(page.more)

    def test_an_answer_that_is_not_a_page_is_refused(self) -> None:
        for raw in (None, [], {"app": {}, "reviews": []}, {"app": {"id": "a b"}, "reviews": []},
                    {"app": {"id": "a1"}, "reviews": "none"}):
            with self.subTest(raw=raw), self.assertRaises(AccountError):
                reviews.parse_page(raw)


class SiteTests(unittest.TestCase):
    def setUp(self) -> None:
        env = patch.dict(os.environ, {}, clear=False)
        env.start()
        self.addCleanup(env.stop)
        os.environ.pop("CARAMOS_APP_CENTER_REQUESTS_API", None)

    def test_a_page_is_asked_by_slug_with_the_sort_the_page_and_the_token(self) -> None:
        site = FakeSite({("GET", "/apps/org.gimp.GIMP/reviews"): raw_page()})
        reviews.page("org.gimp.GIMP", sort="helpful", number=2, token="tok-1", http=site)
        method, path, body, token = site.calls[0]
        self.assertEqual((method, body, token), ("GET", None, "tok-1"))
        self.assertEqual(path, "/apps/org.gimp.GIMP/reviews?sort=helpful&page=2&limit=10")
        reviews.page("org.gimp.GIMP", sort="weird", number=0, http=site)
        self.assertIn("sort=newest&page=1", site.calls[1][1])

    def test_a_bad_key_never_reaches_the_site(self) -> None:
        site = FakeSite()
        for key in ("", "../admin", "a b", "x" * 300):
            with self.subTest(key=key), self.assertRaises(AccountError) as caught:
                reviews.page(key, http=site)
            self.assertEqual(caught.exception.kind, "not-found")
        with self.assertRaises(AccountError):
            reviews.delete("tok-1", "../reviews", http=site)
        self.assertEqual(site.calls, [])

    def test_write_edit_delete_reply_and_helpful(self) -> None:
        site = FakeSite({("POST", "/apps/a1/reviews"): {"id": R3, "message": "Review created"},
                         ("PUT", f"/reviews/{R3}"): {"id": R3}, ("DELETE", f"/reviews/{R3}"): {},
                         ("POST", f"/reviews/{R1}/reply"): {"id": "r"},
                         ("POST", f"/reviews/{R1}/helpful"): {"helpful": True}})
        self.assertEqual(reviews.write("tok-1", "a1", 5, "  Rất tốt\n\n\n\nNhẹ  ", http=site), R3)
        self.assertEqual(site.calls[-1][2], {"rating": 5, "content": "Rất tốt\n\nNhẹ"})
        reviews.edit("tok-1", R3, 2, "Bản mới lỗi", http=site)
        self.assertEqual(site.calls[-1][:3], ("PUT", f"/reviews/{R3}", {"rating": 2, "content": "Bản mới lỗi"}))
        reviews.delete("tok-1", R3, http=site)
        reviews.reply("tok-1", R1, "Cảm ơn", http=site)
        self.assertEqual(site.calls[-1][2], {"content": "Cảm ơn"})
        self.assertTrue(reviews.helpful("tok-1", R1, http=site))
        self.assertTrue(all(call[3] == "tok-1" for call in site.calls))

    def test_what_the_site_would_refuse_is_not_sent(self) -> None:
        site = FakeSite()
        for rating, text in ((0, "ok"), (6, "ok"), (3, ""), (3, "x" * 2001)):
            with self.subTest(rating=rating, length=len(text)), self.assertRaises(AccountError):
                reviews.write("tok-1", "a1", rating, text, http=site)
        with self.assertRaises(AccountError):
            reviews.reply("tok-1", R1, "x" * 1001, http=site)
        self.assertEqual(site.calls, [])

    def test_a_second_review_says_so(self) -> None:
        site = FakeSite({("POST", "/apps/a1/reviews"): AccountError("refused", "HTTP 409")})
        with self.assertRaises(AccountError) as caught:
            reviews.write("tok-1", "a1", 4, "ok", http=site)
        self.assertEqual(caught.exception.kind, "exists")

    def test_an_unexpected_answer_to_writing_is_refused(self) -> None:
        site = FakeSite({("POST", "/apps/a1/reviews"): {"id": "not-an-id"}})
        with self.assertRaises(AccountError):
            reviews.write("tok-1", "a1", 4, "ok", http=site)

    def test_the_test_api_override_is_used(self) -> None:
        os.environ["CARAMOS_APP_CENTER_REQUESTS_API"] = "http://127.0.0.1:8799/api"
        urls = []
        reviews.page("a1", http=lambda method, url, body=None, token="": urls.append(url) or raw_page())
        self.assertTrue(urls[0].startswith("http://127.0.0.1:8799/api/apps/a1/reviews?"))


class SlugTests(unittest.TestCase):
    """A catalog app's page on the site, checked against the site's list on 14/12/2026: 53 of the 116 catalog apps
    are on the site; Thunderbird only by its slug (the site's Flathub id is in lower case); the vendor recipes are not
    there."""

    def test_by_the_catalogs_own_rule(self) -> None:
        sites = [site_app("zalo-for-linux", "Zalo for Linux", app_center_id="zalo-full"),
                 site_app("org.kde.krita", "Krita", flatpak_id="org.kde.krita")]
        zalo = CATALOG.apps["zalo-full"]
        self.assertEqual(reviews.site_slug(zalo, CATALOG, sites), "zalo-for-linux")

    def test_by_slug_or_flathub_id_whatever_the_case(self) -> None:
        thunderbird = CATALOG.apps["thunderbird"]
        sites = [site_app("org.mozilla.Thunderbird", "Thunderbird", flatpak_id="org.mozilla.thunderbird")]
        self.assertEqual(reviews.site_slug(thunderbird, CATALOG, sites), "org.mozilla.Thunderbird")

    def test_an_app_the_site_does_not_have(self) -> None:
        claude = CATALOG.apps["claude-code"]
        sites = [site_app("org.kde.krita", "Krita", flatpak_id="org.kde.krita"), site_app("claude", "Claude Web")]
        self.assertEqual(reviews.site_slug(claude, CATALOG, sites), "")
        self.assertEqual(reviews.site_slug(claude, CATALOG, []), "")


class FakeApi:
    def __init__(self, apps=(), error: Exception | None = None) -> None:
        from concurrent.futures import ThreadPoolExecutor

        self.pool = ThreadPoolExecutor(max_workers=2)
        self.apps = list(apps)
        self.error = error
        self.asked = 0

    def site_apps(self):
        self.asked += 1
        if self.error is not None:
            raise self.error
        return self.apps


@NEEDS_DISPLAY
class SectionTests(GtkCase):
    def setUp(self) -> None:
        super().setUp()
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        env = patch.dict(os.environ, {"XDG_CONFIG_HOME": folder.name})
        env.start()
        self.addCleanup(env.stop)
        os.environ.pop("CARAMOS_APP_CENTER_REQUESTS_API", None)
        self.path = Path(folder.name) / "account.json"
        settings = self.Gtk.Settings.get_default()
        animations = settings.get_property("gtk-enable-animations")
        settings.set_property("gtk-enable-animations", False)
        self.addCleanup(settings.set_property, "gtk-enable-animations", animations)

    def hub(self, site: FakeSite, *, signed_in: bool = False, api=None, reporter=None):
        from caramos_app_center.ui.account import AccountState
        from caramos_app_center.ui.reviews import ReviewsHub

        if signed_in:
            account.save(member(), self.path)
        state = AccountState(path=self.path, http=site)
        self.api = api or FakeApi()
        self.addCleanup(self.api.pool.shutdown, wait=True)
        return ReviewsHub(account=state, catalog=CATALOG, api=self.api, reporter=reporter, http=site)

    def show(self, section, *, above: int = 0):
        """section in a window's scrolled page, under `above` pixels of other things."""

        Gtk = self.Gtk
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        box.append(Gtk.Box(height_request=above))
        box.append(section)
        scroller = Gtk.ScrolledWindow(child=box, vexpand=True)
        window = Gtk.Window(default_width=800, default_height=600, child=scroller)
        window.present()
        self.addCleanup(window.destroy)
        settle(0.3)
        return window, scroller

    def present(self, dialog, window) -> None:
        """dialog over window, closed at the end of the test. On a plain Gtk.Window (not an Adw one) libadwaita shows
        a dialog in a window of its own; one left open (a failed send keeps it, by design) took the keys and clicks
        of the tests that came after (test_search_view's typing tests, test_tiles' click)."""

        dialog.present(window)
        # Only one still open: force_close on a dialog that has closed (a sent review's) crashes libadwaita 1.5.
        self.addCleanup(lambda: dialog.get_parent() is not None and dialog.force_close())

    def section(self, hub, key="org.gimp.GIMP", installed=True, **kwargs):
        from caramos_app_center.ui.reviews import RatingLine, ReviewsSection

        line = RatingLine()
        section = ReviewsSection(hub, key=key, installed=lambda: installed, rating=line,
                                 subject=Subject("org.gimp.GIMP", "GIMP", "flatpak"), **kwargs)
        return section, line

    def test_nothing_is_asked_until_the_section_is_scrolled_into_view(self) -> None:
        site = FakeSite({("GET", "/apps/org.gimp.GIMP/reviews"): raw_page()})
        section, line = self.section(self.hub(site))
        _window, scroller = self.show(section, above=3000)
        settle(0.3)
        self.assertEqual(site.calls, [], "below the fold: not asked")
        adjustment = scroller.get_vadjustment()
        adjustment.set_value(adjustment.get_upper())
        wait_for(lambda: section.page is not None)
        self.assertEqual(len(site.asked("GET", "/apps/org.gimp.GIMP/reviews")), 1)
        self.assertIn("Dùng ổn, mở nhanh.", self.labels(section))
        self.assertIn("4.0 out of 5, from 1 review.", self.labels(line))
        self.assertTrue(line.get_visible())
        adjustment.set_value(0)
        adjustment.set_value(adjustment.get_upper())
        settle(0.3)
        self.assertEqual(len(site.calls), 1, "asked once")

    def test_newest_or_most_helpful_and_a_page_more(self) -> None:
        def answer(path, _body, _token):
            if "page=2" in path:
                return raw_page([raw_review(R3, content="Trang hai")], page=2, total_pages=2, count=3)
            if "sort=helpful" in path:
                return raw_page([raw_review(R2, content="Hữu ích nhất")], sort="helpful")
            return raw_page([raw_review(R1), raw_review(R2, content="Thứ hai")], total_pages=2, count=3)

        site = FakeSite({("GET", "/apps/org.gimp.GIMP/reviews"): answer})
        section, _line = self.section(self.hub(site))
        self.show(section)
        wait_for(lambda: section.page is not None)
        self.assertTrue(section.more.get_visible())
        self.click(section, "More reviews")
        wait_for(lambda: len(section.shown) == 3)
        self.assertIn("Trang hai", self.labels(section))
        self.assertFalse(section.more.get_visible())
        section.sort_buttons["helpful"].set_active(True)
        wait_for(lambda: section.page.sort == "helpful")
        self.assertEqual([r.id for r in section.shown], [R2])
        self.assertIn("sort=helpful&page=1", site.calls[-1][1])

    def test_offline_is_a_quiet_line_with_try_again(self) -> None:
        site = FakeSite({("GET", "/apps/org.gimp.GIMP/reviews"): AccountError("network", "down")})
        section, _line = self.section(self.hub(site))
        self.show(section)
        wait_for(lambda: section.retry.get_visible())
        self.assertIn("Could not reach the apps site. Check the Internet connection and try again.",
                      self.labels(section))
        site.answers[("GET", "/apps/org.gimp.GIMP/reviews")] = raw_page([])
        self.click(section, "Try again")
        wait_for(lambda: section.page is not None)
        self.assertIn("Nobody has reviewed this app yet.", self.labels(section))
        self.assertFalse(section.retry.get_visible())

    def test_an_app_the_site_no_longer_has_hides_the_section(self) -> None:
        site = FakeSite({("GET", "/apps/org.gimp.GIMP/reviews"): AccountError("not-found", "HTTP 404")})
        section, _line = self.section(self.hub(site))
        self.show(section)
        wait_for(lambda: not section.get_visible())

    def test_writing_is_offered_only_for_an_installed_app(self) -> None:
        site = FakeSite({("GET", "/apps/org.gimp.GIMP/reviews"): raw_page()})
        section, _line = self.section(self.hub(site, signed_in=True), installed=False)
        self.show(section)
        wait_for(lambda: section.page is not None)
        self.assertFalse(section.write_button.get_visible())
        self.assertIn("Install the app first, then you can review it.", self.labels(section))

    def test_signed_out_write_and_helpful_ask_to_sign_in(self) -> None:
        from caramos_app_center.ui import reviews as ui

        site = FakeSite({("GET", "/apps/org.gimp.GIMP/reviews"): raw_page()})
        section, _line = self.section(self.hub(site))
        self.show(section)
        wait_for(lambda: section.page is not None)
        asked = []
        with patch.object(ui, "ask_sign_in", lambda parent, state, then=None: asked.append(then)):
            self.click(section, "Write a review")
            helpful = next(b for b in self.widgets(section, self.Gtk.ToggleButton) if b.get_label() == "Helpful")
            helpful.set_active(True)
        self.assertEqual(len(asked), 2)
        self.assertFalse(helpful.get_active(), "not pressed before the site says so")
        self.assertEqual(site.asked("POST", "/reviews"), [])

    def test_helpful_signed_in(self) -> None:
        site = FakeSite({("GET", "/apps/org.gimp.GIMP/reviews"): raw_page([raw_review(helpful_count=2)]),
                         ("POST", f"/reviews/{R1}/helpful"): {"helpful": True}})
        section, _line = self.section(self.hub(site, signed_in=True))
        self.show(section)
        wait_for(lambda: section.page is not None)
        self.assertEqual(site.calls[0][3], "tok-1", "signed in, the page is asked with the token")
        helpful = next(b for b in self.widgets(section, self.Gtk.ToggleButton) if b.get_label() == "Helpful (2)")
        helpful.set_active(True)
        wait_for(lambda: section.shown[0].helpful)
        self.assertEqual(section.shown[0].helpful_count, 3)
        self.assertIn("Helpful (3)", self.buttons(section))
        self.assertEqual(site.asked("POST", f"/reviews/{R1}/helpful")[0][3], "tok-1")

    def test_write_a_review_then_the_page_is_read_again(self) -> None:
        from caramos_app_center.ui.reviews import ReviewDialog

        pages = [raw_page([]), raw_page([raw_review(R3, mine=True)], mine=raw_review(R3, mine=True))]
        site = FakeSite({("GET", "/apps/org.gimp.GIMP/reviews"): lambda *_a: pages.pop(0) if len(pages) > 1
                         else pages[0],
                         ("POST", "/apps/a1/reviews"): {"id": R3}})
        section, _line = self.section(self.hub(site, signed_in=True))
        window, _scroller = self.show(section)
        wait_for(lambda: section.page is not None)
        dialog = ReviewDialog(section, None)
        self.present(dialog, window)
        self.assertFalse(dialog.send.get_sensitive(), "no stars, no text")
        dialog.text.get_buffer().set_text("Nhẹ, mở nhanh")
        self.assertFalse(dialog.send.get_sensitive(), "no stars yet")
        dialog.choose(5)
        self.assertTrue(dialog.send.get_sensitive())
        self.assertIn("Very good", self.labels(dialog))
        dialog.send.emit("clicked")
        wait_for(lambda: section.page.mine is not None)
        self.assertEqual(site.asked("POST", "/apps/a1/reviews")[0][2], {"rating": 5, "content": "Nhẹ, mở nhanh"})
        self.assertEqual(section.write_button.get_label(), "Change your review")
        self.assertIn("Change", self.buttons(section))
        self.assertIn("Delete", self.buttons(section))

    def test_a_failed_send_keeps_the_dialog_and_says_why(self) -> None:
        from caramos_app_center.ui.reviews import ReviewDialog

        site = FakeSite({("GET", "/apps/org.gimp.GIMP/reviews"): raw_page([]),
                         ("POST", "/apps/a1/reviews"): AccountError("network", "down")})
        section, _line = self.section(self.hub(site, signed_in=True))
        window, _scroller = self.show(section)
        wait_for(lambda: section.page is not None)
        dialog = ReviewDialog(section, None)
        self.present(dialog, window)
        dialog.choose(3)
        dialog.text.get_buffer().set_text("Tạm")
        dialog.send.emit("clicked")
        wait_for(lambda: dialog.error.get_visible())
        self.assertIn("Could not reach the apps site", dialog.error.get_label())
        self.assertEqual(dialog.written(), "Tạm", "the text stays")

    def test_change_and_delete_the_own_review(self) -> None:
        from caramos_app_center.ui.reviews import ReviewDialog
        from test_entry_detail import respond

        mine = raw_review(R2, rating=2, content="Hay treo", mine=True)
        site = FakeSite({("GET", "/apps/org.gimp.GIMP/reviews"): raw_page([raw_review(), mine], mine=mine),
                         ("PUT", f"/reviews/{R2}"): {"id": R2}, ("DELETE", f"/reviews/{R2}"): {}})
        section, _line = self.section(self.hub(site, signed_in=True))
        window, _scroller = self.show(section)
        wait_for(lambda: section.page is not None)
        self.assertEqual(section.write_button.get_label(), "Change your review")
        dialog = ReviewDialog(section, section.page.mine)
        self.present(dialog, window)
        self.assertEqual(dialog.written(), "Hay treo")
        self.assertEqual(dialog.rating, 2)
        dialog.choose(4)
        dialog.send.emit("clicked")
        wait_for(lambda: site.asked("PUT", f"/reviews/{R2}"))
        self.assertEqual(site.asked("PUT", f"/reviews/{R2}")[0][2], {"rating": 4, "content": "Hay treo"})
        wait_for(lambda: len(site.asked("GET", "/apps")) == 2 and not section.loading)   # read again after
        dialogs = []
        with patch.object(__import__("gi").repository.Adw.AlertDialog, "present",
                          lambda self, parent: dialogs.append(self)):
            self.click(section, "Delete")
        respond(dialogs[0], "delete")
        wait_for(lambda: site.asked("DELETE", f"/reviews/{R2}"))
        self.assertEqual(site.asked("DELETE", f"/reviews/{R2}")[0][3], "tok-1")

    def test_reply(self) -> None:
        from caramos_app_center.ui.reviews import ReplyDialog

        site = FakeSite({("GET", "/apps/org.gimp.GIMP/reviews"): raw_page(),
                         ("POST", f"/reviews/{R1}/reply"): {"id": "r"}})
        section, _line = self.section(self.hub(site, signed_in=True))
        window, _scroller = self.show(section)
        wait_for(lambda: section.page is not None)
        dialog = ReplyDialog(section, section.shown[0])
        self.present(dialog, window)
        self.assertIn("Your reply to Lan", self.labels(dialog))
        dialog.text.get_buffer().set_text("Bạn dùng bản nào?")
        dialog.send.emit("clicked")
        wait_for(lambda: site.asked("POST", f"/reviews/{R1}/reply"))
        self.assertEqual(site.asked("POST", f"/reviews/{R1}/reply")[0][2], {"content": "Bạn dùng bản nào?"})
        wait_for(lambda: dialog.get_parent() is None and not section.loading)   # sent: it closes, the page is read again
        self.assertEqual(len(site.asked("GET", "/apps")), 2)

    def test_a_review_is_reported_as_a_report_about_the_app(self) -> None:
        from caramos_app_center.ui.reviews import ReportReviewDialog
        from test_entry_detail import respond

        sent = []
        reporter = SimpleNamespace(make=lambda subject, kind: (subject, kind),
                                   send=lambda draft, note, with_log: sent.append((draft, note, with_log)))
        site = FakeSite({("GET", "/apps/org.gimp.GIMP/reviews"): raw_page()})
        section, _line = self.section(self.hub(site, reporter=reporter))
        window, _scroller = self.show(section)
        wait_for(lambda: section.page is not None)
        dialog = ReportReviewDialog(section, section.shown[0])
        self.assertFalse(dialog.get_response_enabled("send"))
        dialog.choose("abuse")
        dialog.note.set_text("Chửi người khác")
        respond(dialog, "send")
        (subject, kind), note, with_log = sent[0]
        self.assertEqual((subject.app_id, kind, with_log), ("org.gimp.GIMP", "other", False))
        self.assertIn(R1, note)
        self.assertIn("Insults or abuse", note)
        self.assertIn("Chửi người khác", note)

    def test_a_catalog_apps_page_on_the_site_is_found_in_the_background(self) -> None:
        from caramos_app_center.ui.reviews import catalog_parts

        thunderbird = site_app("org.mozilla.Thunderbird", "Thunderbird", flatpak_id="org.mozilla.thunderbird", rating=4.5,
                         review_count=2)
        site = FakeSite({("GET", "/apps/org.mozilla.Thunderbird/reviews"): raw_page(slug="org.mozilla.Thunderbird")})
        site.hold = threading.Event()
        self.addCleanup(site.hold.set)
        hub = self.hub(site, api=FakeApi([thunderbird]))
        line, section = catalog_parts(hub, CATALOG.apps["thunderbird"], lambda: True)
        self.assertFalse(section.get_visible())
        self.assertFalse(line.get_visible())
        self.show(section)
        wait_for(lambda: section.key == "org.mozilla.Thunderbird")
        wait_for(lambda: line.get_visible())
        self.assertIn("4.5 out of 5, from 2 reviews.", self.labels(line), "from the site's list, before the reviews")
        site.hold.set()
        wait_for(lambda: section.page is not None)
        self.assertIn("4.0 out of 5, from 1 review.", self.labels(line), "the reviews' answer is newer")

        none = self.hub(FakeSite(), api=FakeApi([]))
        line, section = catalog_parts(none, CATALOG.apps["claude-code"], lambda: True)
        self.show(section)
        wait_for(lambda: section.key == "")
        self.assertFalse(section.get_visible())
        self.assertFalse(line.get_visible())

    def test_signing_in_reads_the_open_sections_again(self) -> None:
        site = FakeSite({("GET", "/apps/org.gimp.GIMP/reviews"): raw_page()})
        hub = self.hub(site)
        section, _line = self.section(hub)
        self.show(section)
        wait_for(lambda: section.page is not None)
        hub.account.set(member("tok-9"))
        wait_for(lambda: len(site.calls) == 2)
        self.assertEqual(site.calls[1][3], "tok-9")


@NEEDS_DISPLAY
class PageTests(GtkCase):
    def test_the_stars_are_drawn_not_taken_from_the_icon_theme(self) -> None:
        # Tela (the Xfce edition's icons) draws starred-symbolic and non-starred-symbolic the same outline.
        import cairo

        from caramos_app_center.ui.reviews import Star, Stars

        self.assertEqual(Stars(4.5).fills(), [1.0, 1.0, 1.0, 1.0, 0.5])
        self.assertEqual(Stars(2).fills(), [1.0, 1.0, 0.0, 0.0, 0.0])
        for fill in (1.0, 0.5, 0.0):
            surface = cairo.ImageSurface(cairo.FORMAT_ARGB32, 24, 24)
            Star(fill, 24)._draw(None, cairo.Context(surface), 24, 24)
            data = surface.get_data()
            # The middle of the star: full and half (left half) are filled, empty is not.
            middle = data[(13 * 24 + 9) * 4 + 3]
            self.assertEqual(middle > 128, fill > 0, fill)

    def test_the_site_apps_page_has_the_stars_and_the_section(self) -> None:
        from caramos_app_center.apps_api import SiteAppDetail
        from caramos_app_center.ui.account import AccountState
        from caramos_app_center.ui.reviews import ReviewsHub, site_parts
        from caramos_app_center.ui.site_detail import SiteDetailPage

        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        site = FakeSite()
        api = FakeApi()
        self.addCleanup(api.pool.shutdown, wait=True)
        hub = ReviewsHub(account=AccountState(path=Path(folder.name) / "a.json", http=site), api=api, http=site)
        gimp = site_app("org.gimp.GIMP", "GIMP", flatpak_id="org.gimp.GIMP", rating=4.5, review_count=3)
        rating, section = site_parts(hub, gimp, lambda: True)
        page = SiteDetailPage(SiteAppDetail(gimp, ()), installed=True, on_action=lambda a: None, rating=rating,
                              reviews=section)
        texts = self.labels(page)
        self.assertIn("4.5 out of 5, from 3 reviews.", texts)
        self.assertNotIn("Rated 4.5 out of 5 from 3 reviews.", texts, "the stars take the sentence's place")
        self.assertIn("Reviews", texts)
        self.assertEqual(site_parts(hub, site_app("apt-gimp", "GIMP", apt_package="gimp"), lambda: True),
                         (None, None))
        self.assertEqual(site_parts(None, gimp, lambda: True), (None, None))


if __name__ == "__main__":
    unittest.main()
