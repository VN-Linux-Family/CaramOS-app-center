"""The community apps site (apps.vietnamlinuxfamily.net) for the Find apps page.

Lists, searches, categories and picks come from the site's whole list of apps: one static file that the site rewrites
every 30 minutes (INDEX_URL). It is downloaded once and searched on the computer, so typing waits for nothing. An app's
page (its description and screenshots) comes from the site's public read-only API. When the file cannot be read but the
site answers, the API serves the lists too, as before.

GET only, https only, a plain User-Agent and nothing else about the person. Answers and icons are kept on disk for a
while, so a slow or missing connection costs little. Every network failure becomes an ApiError of one of three kinds.
The site's `install_command` is never read: what installs an app is the App Center's own flow, from the Flatpak id.
Without GTK, so the tests can use it.
"""

from __future__ import annotations

import datetime
import hashlib
import http.client
import itertools
import json
import os
import random
import re
import tempfile
import threading
import time
import unicodedata
import urllib.error
import urllib.parse
import urllib.request
import zlib
from collections.abc import Callable, Mapping
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, replace
from pathlib import Path

from .catalog import FLATPAK_RE, App, Catalog

API_BASE = "https://apps-api.vietnamlinuxfamily.net"
# The site's whole list of apps (every category with its number of apps, every app without its long description or
# screenshots), written by the site's Worker: backend/src/lib/dump.ts in VN-Linux-Family/apps-vietnamlinuxfamily.
INDEX_URL = "https://apps-media.vietnamlinuxfamily.net/data/v1/index.json"
SITE_APP_URL = "https://apps.vietnamlinuxfamily.net/app/{slug}"
ICON_HOSTS = ("apps-media.vietnamlinuxfamily.net", "dl.flathub.org", "flathub.org")
API_TTL = 3600   # an answer this young is fresh
API_STALE = 7 * 86400   # an answer this young is still shown at once, and refreshed in the background
API_WORKERS = 4
ICON_TTL = 30 * 86400
CACHE_MAX_BYTES = 50 * 1024 * 1024
TIMEOUT = 20
PAGE_SIZE = 50
MAX_JSON_BYTES = 4 * 1024 * 1024
INDEX_MAX_BYTES = 16 * 1024 * 1024   # about 0.4 MB for the site's 977 apps in December 2026
INDEX_RETRY = 300   # after the site answered but the file could not be read, the API serves the lists this long
HOME_PICKS = 8
MAX_ICON_BYTES = 1024 * 1024
MAX_SHOT_BYTES = 10 * 1024 * 1024
# The site's shell command for an app: taken out of every answer before it is parsed or cached.
INSTALL_COMMAND = "install_command"


class RedirectRefused(urllib.error.URLError):
    """A redirect to somewhere the client does not go."""


def redirect_target_ok(url: str, hosts: tuple[str, ...] | None = None) -> bool:
    """A redirect may only end on https, and, when hosts is given, on one of those hosts."""

    try:
        parts = urllib.parse.urlsplit(url)
        port = parts.port
    except ValueError:
        return False
    if parts.scheme != "https" or not parts.hostname or parts.username or port not in (None, 443):
        return False
    return hosts is None or parts.hostname in hosts


class _SafeRedirects(urllib.request.HTTPRedirectHandler):
    def __init__(self, hosts: tuple[str, ...] | None = None) -> None:
        self.hosts = hosts

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        if not redirect_target_ok(urllib.parse.urljoin(req.full_url, newurl), self.hosts):
            raise RedirectRefused(f"redirect to {newurl!r} refused")
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def _safe_opener(hosts: tuple[str, ...] | None = None):
    return urllib.request.build_opener(_SafeRedirects(hosts)).open


class ApiError(Exception):
    """kind: "offline" (no answer), "server" (an HTTP error) or "bad-answer" (an answer that is not what the site sends)."""

    def __init__(self, kind: str, message: str = "") -> None:
        super().__init__(message or kind)
        self.kind = kind


@dataclass(frozen=True)
class SiteApp:
    slug: str
    name: str
    short_desc: str
    description: str
    icon_url: str
    flatpak_id: str
    download_url: str
    website_url: str
    source_code_url: str
    license: str
    developer: str
    rating: float | None
    review_count: int
    category_slug: str
    category_name: str
    featured: bool
    verified: bool


@dataclass(frozen=True)
class SiteAppDetail:
    app: SiteApp
    screenshots: tuple[str, ...]


@dataclass(frozen=True)
class SiteCategory:
    slug: str
    name: str
    app_count: int | None = None   # the site's number of apps; None when it does not tell


@dataclass(frozen=True)
class SearchPage:
    apps: list[SiteApp]
    page: int
    total_pages: int
    total: int


class ResponseGate:
    """Hands out a token per request; only the newest request's answer is accepted, an older one arriving late is not."""

    def __init__(self) -> None:
        self._counter = itertools.count(1)
        self._newest = 0
        self._lock = threading.Lock()

    def next_token(self) -> int:
        with self._lock:
            self._newest = next(self._counter)
            return self._newest

    def accept(self, token: int) -> bool:
        with self._lock:
            return token == self._newest


EVICT_EVERY = 60   # seconds between two walks of the cache folder


class ApiCache:
    """Files named by the sha256 of the key; a file's age is its modification time."""

    def __init__(self, directory: Path, clock=time.time) -> None:
        self.directory = Path(directory)
        self.clock = clock
        self._last_walk: float | None = None

    def path(self, key: str) -> Path:
        return self.directory / hashlib.sha256(key.encode()).hexdigest()

    def get(self, key: str, ttl: int) -> bytes | None:
        path = self.path(key)
        try:
            age = self.clock() - path.stat().st_mtime
            if age > ttl:
                return None
            return path.read_bytes()
        except OSError:
            return None

    def age(self, key: str) -> float | None:
        """Seconds since the entry was written; None when there is none."""

        try:
            return self.clock() - self.path(key).stat().st_mtime
        except OSError:
            return None

    def put(self, key: str, data: bytes) -> None:
        try:
            self.directory.mkdir(parents=True, exist_ok=True)
            fd, tmp = tempfile.mkstemp(dir=self.directory, prefix=".tmp-")
            try:
                with os.fdopen(fd, "wb") as handle:
                    handle.write(data)
                now = self.clock()
                os.utime(tmp, (now, now))
                os.replace(tmp, self.path(key))
            except BaseException:
                Path(tmp).unlink(missing_ok=True)
                raise
        except OSError:
            pass   # a cache that cannot be written is only slower

    def evict(self, max_bytes: int = CACHE_MAX_BYTES) -> None:
        """Drop the oldest files above max_bytes. The folder is walked at most once a minute: a page of results
        writes a file for every icon."""

        now = self.clock()
        if self._last_walk is not None and now - self._last_walk < EVICT_EVERY:
            return
        self._last_walk = now
        try:
            entries = []
            for path in self.directory.iterdir():
                stat = path.stat()
                entries.append((stat.st_mtime, stat.st_size, path))
        except OSError:
            return
        total = sum(size for _, size, _ in entries)
        for _, size, path in sorted(entries):
            if total <= max_bytes:
                break
            try:
                path.unlink()
            except OSError:
                continue
            total -= size


def _text(value: object) -> str:
    return value.strip() if isinstance(value, str) else ""


def _count(value: object) -> int:
    return value if isinstance(value, int) and not isinstance(value, bool) and value >= 0 else 0


def _https(value: object) -> str:
    text = _text(value)
    return text if text.startswith("https://") else ""


def icon_url_ok(url: object) -> bool:
    """Only https from the site's own media server or Flathub's."""

    if not isinstance(url, str):
        return False
    try:
        parts = urllib.parse.urlsplit(url)
        port = parts.port
    except ValueError:
        return False
    return parts.scheme == "https" and parts.hostname in ICON_HOSTS and not parts.username and port is None


def _loads(data: bytes) -> object:
    """The parsed answer without any `install_command` (_drop_install_commands)."""

    try:
        return _drop_install_commands(json.loads(data))
    except (ValueError, RecursionError) as exc:
        raise ApiError("bad-answer", "not JSON") from exc


def _drop_install_commands(value: object) -> object:
    """value, a parsed answer, with every `install_command` key taken out, at any depth (in place): the site's install
    command is never read, kept or run (the App Center installs from the Flatpak id)."""

    stack = [value]
    while stack:
        item = stack.pop()
        if isinstance(item, dict):
            item.pop(INSTALL_COMMAND, None)
            stack.extend(item.values())
        elif isinstance(item, list):
            stack.extend(item)
    return value


def _parse_app(raw: object, lang: str) -> SiteApp:
    if not isinstance(raw, Mapping):
        raise ApiError("bad-answer", "an app is not an object")

    def pick(name: str) -> str:
        vi, en = _text(raw.get(name)), _text(raw.get(f"{name}_en"))
        return (en or vi) if lang == "en" else (vi or en)

    flatpak_id = _text(raw.get("flatpak_id"))
    rating = raw.get("avg_rating")
    count = _count(raw.get("review_count"))
    has_rating = isinstance(rating, (int, float)) and not isinstance(rating, bool) and count > 0
    category_vi, category_en = _text(raw.get("category_name_vi")), _text(raw.get("category_name_en"))
    icon = _text(raw.get("icon_url"))
    return SiteApp(
        slug=_text(raw.get("slug")) or _text(raw.get("id")),
        name=_text(raw.get("name")),
        short_desc=pick("short_desc"),
        description=pick("description"),
        icon_url=icon if icon_url_ok(icon) else "",
        flatpak_id=flatpak_id if FLATPAK_RE.fullmatch(flatpak_id) else "",
        download_url=_https(raw.get("download_url")),
        website_url=_https(raw.get("website_url")),
        source_code_url=_https(raw.get("source_code_url")),
        license=_text(raw.get("license")),
        developer=_text(raw.get("developer_name")),
        rating=float(rating) if has_rating else None,
        review_count=count,
        category_slug=_text(raw.get("category_slug")),
        category_name=(category_en or category_vi) if lang == "en" else (category_vi or category_en),
        featured=bool(raw.get("is_featured")),
        verified=bool(raw.get("is_verified")),
    )


def _parse_categories(raw: object, lang: str) -> list[SiteCategory]:
    if not isinstance(raw, list):
        raise ApiError("bad-answer", "no list of categories")
    result = []
    for item in raw:
        if not isinstance(item, Mapping):
            raise ApiError("bad-answer", "a category is not an object")
        vi, en = _text(item.get("name_vi")), _text(item.get("name_en"))
        slug = _text(item.get("slug"))
        if slug:
            count = item.get("app_count")
            if not isinstance(count, int) or isinstance(count, bool) or count < 0:
                count = None
            result.append(SiteCategory(slug, (en or vi) if lang == "en" else (vi or en), count))
    return result


def _words(text: str) -> list[str]:
    """The words of text, folded (_fold: no case, no accents, đ as d)."""

    return re.findall(r"\w+", _fold(text))


@dataclass(frozen=True)
class _Entry:
    app: SiteApp
    name: str     # the name's folded words, joined by spaces
    words: str    # " " + the folded words of the name, both short descriptions, the developer and the Flathub id

    def in_name(self, token: str) -> bool:
        """At the start of a word of the name; a word of 4 letters or more also inside one ("office" finds
        "LibreOffice", "van" does not find "Advanced")."""

        return " " + token in " " + self.name or (len(token) >= 4 and token in self.name)

    def rank(self, tokens: list[str], phrase: str) -> int | None:
        """How well the app answers the query: 0 its name, 1 its name's start, 2 every word in its name, 3 the words
        together in its texts, 4 the words apart; None when a word is missing. In the texts a word matches at the start
        of a word ("phon" finds "phòng"); in the name, as in_name says."""

        if not all(" " + token in self.words or self.in_name(token) for token in tokens):
            return None
        if self.name == phrase:
            return 0
        if self.name.startswith(phrase):
            return 1
        if all(self.in_name(token) for token in tokens):
            return 2
        return 3 if " " + phrase in self.words else 4


class SiteIndex:
    """The site's whole list of apps (INDEX_URL), searched on the computer."""

    def __init__(self, categories: list[SiteCategory], entries: list[_Entry]) -> None:
        self.categories = categories
        self._entries = entries   # the file's order: newest first

    @classmethod
    def parse(cls, raw: object, lang: str) -> SiteIndex:
        if not isinstance(raw, Mapping) or raw.get("version") != 1 or not isinstance(raw.get("apps"), list):
            raise ApiError("bad-answer", "not the site's list of apps")
        categories = _parse_categories(raw.get("categories"), lang)
        names = {category.slug: category.name for category in categories}
        entries, seen = [], set()
        for item in raw["apps"]:
            app = _parse_app(item, lang)
            if not app.slug or not app.name or app.slug in seen:
                continue
            seen.add(app.slug)
            app = replace(app, category_name=names.get(app.category_slug, app.category_name))
            texts = [app.name, _text(item.get("short_desc")), _text(item.get("short_desc_en")), app.developer,
                     app.flatpak_id]
            entries.append(_Entry(app, " ".join(_words(app.name)), " " + " ".join(_words(" ".join(texts)))))
        return cls(categories, entries)

    def search(self, query: str, category: str = "", page: int = 1) -> SearchPage:
        """Like the site's GET /api/apps: PAGE_SIZE apps a page. With a query, the best matches first (_Entry.rank);
        without one, the verified apps first; then by name."""

        tokens = _words(query)
        entries = [e for e in self._entries if not category or e.app.category_slug == category]
        if tokens:
            phrase = " ".join(tokens)
            ranked = [(rank, e) for e in entries if (rank := e.rank(tokens, phrase)) is not None]
            ranked.sort(key=lambda item: (item[0], not item[1].app.verified, item[1].name, item[1].app.slug))
            found = [e.app for _, e in ranked]
        else:
            found = [e.app for e in sorted(entries, key=lambda e: (not e.app.verified, e.name, e.app.slug))]
        page = max(1, page)
        start = (page - 1) * PAGE_SIZE
        return SearchPage(found[start:start + PAGE_SIZE], page, max(1, -(-len(found) // PAGE_SIZE)), len(found))

    def featured(self) -> list[SiteApp]:
        return [e.app for e in self._entries if e.app.featured][:PAGE_SIZE]

    def picks(self, day: str) -> list[SiteApp]:
        """HOME_PICKS verified apps with an icon, the same all day (day: "2026-12-08") and others the next."""

        apps = [e.app for e in self._entries if e.app.verified and e.app.icon_url]
        return random.Random(day).sample(apps, min(HOME_PICKS, len(apps)))


def _screenshots(raw: object) -> tuple[str, ...]:
    media = raw.get("media") if isinstance(raw, Mapping) else None
    if not isinstance(media, list):
        return ()
    shots = [m for m in media if isinstance(m, Mapping) and m.get("type") == "screenshot" and icon_url_ok(m.get("image_url"))]
    shots.sort(key=lambda m: m.get("sort_order") if isinstance(m.get("sort_order"), int) else 0)
    return tuple(m["image_url"] for m in shots)


class AppsApi:
    def __init__(self, cache: ApiCache, *, lang: str, opener=None, version: str | Callable[[], str],
                 index_url: str | None = INDEX_URL) -> None:
        """version: the App Center's version for the User-Agent, or a function that says it (dpkg-query), which the
        first request calls once, in its own thread. index_url: the site's list of apps; None asks the API for every
        list (the tests of the API)."""

        self.cache = cache
        self.lang = "en" if lang == "en" else "vi"
        # Tests pass one opener for everything; otherwise redirects stay on https (and, for icons, on ICON_HOSTS).
        self.opener = opener or _safe_opener()
        self.icon_opener = opener or _safe_opener(ICON_HOSTS)
        self._version = version
        self._version_lock = threading.Lock()
        # Every API call of the views runs here: a few connections, never one thread per request.
        self.pool = ThreadPoolExecutor(max_workers=API_WORKERS, thread_name_prefix="apps-api")
        self._refreshing: dict[str, list[Callable[[object], None]]] = {}
        self._refreshing_lock = threading.Lock()
        self.index_url = index_url
        self._index_loading = threading.Lock()   # one first load at a time: the other callers wait and use its index
        self._index_lock = threading.Lock()      # guards the four fields below
        self._index: SiteIndex | None = None
        self._index_kept: bytes | None = None
        self._index_failed: float | None = None   # when the site last answered with something that is not the file
        self._index_listeners: list[Callable[[SiteIndex], None]] | None = None   # None: no refresh runs

    @property
    def version(self) -> str:
        with self._version_lock:   # the first requests run side by side: one asks, the others wait for its answer
            if callable(self._version):
                self._version = self._version()
            return self._version

    def _fetch(self, url: str, limit: int, opener=None, gzip: bool = False) -> bytes:
        headers = {"Accept": "application/json", "User-Agent": f"CaramOS-App-Center/{self.version}"}
        if gzip:
            headers["Accept-Encoding"] = "gzip"
        request = urllib.request.Request(url, headers=headers, method="GET")
        try:
            with (opener or self.opener)(request, timeout=TIMEOUT) as response:
                data = response.read(limit + 1)
                packed = gzip and (response.headers.get("Content-Encoding") or "").strip().lower() == "gzip"
        except RedirectRefused as exc:
            raise ApiError("bad-answer", str(exc)) from exc
        except urllib.error.HTTPError as exc:
            raise ApiError("server", f"{url}: HTTP {exc.code}") from exc
        except (urllib.error.URLError, OSError, http.client.HTTPException) as exc:
            # A cut or garbled connection (a flaky proxy) is a connection that did not work.
            raise ApiError("offline", str(exc) or type(exc).__name__) from exc
        if len(data) > limit:
            raise ApiError("bad-answer", f"{url}: answer too large")
        if packed:
            # Inflate with a limit: a small answer that unpacks to gigabytes never gets that far in memory.
            inflater = zlib.decompressobj(16 + zlib.MAX_WBITS)
            try:
                data = inflater.decompress(data, limit + 1)
            except zlib.error as exc:
                raise ApiError("bad-answer", f"{url}: bad gzip answer") from exc
            if len(data) > limit or inflater.unconsumed_tail:
                raise ApiError("bad-answer", f"{url}: answer too large")
        return data

    def _download(self, url: str, parse: Callable[[object], object],
                  limit: int = MAX_JSON_BYTES) -> tuple[object, bytes | None]:
        """(the parsed answer, the bytes to keep for it). parse checks the shape (raising ApiError) before anything is
        kept. The kept bytes are the answer without its `install_command` keys; None when they cannot be written (the
        site is asked again next time)."""

        answer = _loads(self._fetch(url, limit, gzip=True))
        result = parse(answer)
        try:
            # ASCII escapes: a lone surrogate the site may send (as "\ud800") still writes.
            return result, json.dumps(answer).encode("ascii")
        except (ValueError, RecursionError):
            return result, None

    def _refresh(self, url: str, parse: Callable[[object], object], old: bytes,
                 on_newer: Callable[[object], None] | None) -> None:
        """On the pool, once per URL at a time: fetch again. A different answer is kept and given to the on_newer of
        every caller that asked while it ran (in the pool thread); the same answer only renews the entry's age; a
        failure changes nothing."""

        with self._refreshing_lock:
            waiting = self._refreshing.get(url)
            if waiting is not None:   # a refresh runs: this caller gets its answer too
                if on_newer is not None:
                    waiting.append(on_newer)
                return
            self._refreshing[url] = [on_newer] if on_newer is not None else []

        def work() -> None:
            try:
                result, kept = self._download(url, parse)
                if kept is None:
                    return
                self.cache.put(url, kept)
                self.cache.evict()
                with self._refreshing_lock:
                    callbacks = self._refreshing.pop(url, [])
                if kept != old:
                    for callback in callbacks:
                        try:
                            callback(result)
                        except Exception:   # a view's callback that raised must not stop the others
                            pass
            except Exception:   # a failed refresh must not break the pool
                pass
            finally:
                with self._refreshing_lock:
                    self._refreshing.pop(url, None)

        try:
            self.pool.submit(work)
        except RuntimeError:   # the pool is shut down
            with self._refreshing_lock:
                self._refreshing.pop(url, None)

    def _get_json(self, path: str, parse: Callable[[object], object], params: Mapping[str, object] | None = None,
                  *, on_newer: Callable[[object], None] | None = None):
        """The parsed answer. A cached answer up to API_STALE old that parses is returned at once; when it is older
        than API_TTL it is refreshed in the background (_refresh). With none, the site is asked and a failure raises."""

        url = API_BASE + path
        if params:
            url += "?" + urllib.parse.urlencode(params)
        cached = self.cache.get(url, API_STALE)
        if cached is not None:
            try:
                result = parse(_loads(cached))
            except ApiError:
                pass   # a bad file in the cache: ask the site again
            else:
                age = self.cache.age(url)
                if age is None or age > API_TTL:
                    self._refresh(url, parse, cached, on_newer)
                return result
        result, kept = self._download(url, parse)
        if kept is not None:
            self.cache.put(url, kept)
            self.cache.evict()
        return result

    def _parse_index(self, raw: object) -> SiteIndex:
        return SiteIndex.parse(raw, self.lang)

    def _site_index(self) -> tuple[SiteIndex, bool]:
        """(the site's list, whether it is due for a refresh). From memory, else from the disk cache (up to API_STALE
        old), else downloaded; due when the copy on disk is older than API_TTL or missing. Raises ApiError: "server"
        also when the site answered with something that is not the file in the last INDEX_RETRY seconds."""

        with self._index_lock:
            index = self._index
        if index is None:
            with self._index_loading:
                with self._index_lock:
                    index = self._index
                if index is None:
                    index = self._load_index()
        age = self.cache.age(self.index_url)
        return index, age is None or age < 0 or age > API_TTL

    def _load_index(self) -> SiteIndex:
        url = self.index_url
        cached = self.cache.get(url, API_STALE)
        if cached is not None:
            try:
                index = self._parse_index(_loads(cached))
            except ApiError:
                pass   # a bad file in the cache: download it again
            else:
                with self._index_lock:
                    self._index, self._index_kept = index, cached
                return index
        with self._index_lock:
            failed = self._index_failed
        if failed is not None and 0 <= self.cache.clock() - failed < INDEX_RETRY:
            raise ApiError("server", "the list of apps could not be read a moment ago")
        try:
            index, kept = self._download(url, self._parse_index, INDEX_MAX_BYTES)
        except ApiError as exc:
            if exc.kind != "offline":
                with self._index_lock:
                    self._index_failed = self.cache.clock()
            raise
        if kept is not None:
            self.cache.put(url, kept)
            self.cache.evict()
        with self._index_lock:
            self._index, self._index_kept, self._index_failed = index, kept, None
        return index

    def _refresh_index(self, listener: Callable[[SiteIndex], None] | None) -> None:
        """On the pool, once at a time: download the list again. A different one replaces the one in memory and is
        given to every listener that asked while it ran; the same one only renews its age; a failure changes nothing."""

        with self._index_lock:
            if self._index_listeners is not None:   # a refresh runs: this listener gets its answer too
                if listener is not None:
                    self._index_listeners.append(listener)
                return
            self._index_listeners = [listener] if listener is not None else []

        def work() -> None:
            try:
                index, kept = self._download(self.index_url, self._parse_index, INDEX_MAX_BYTES)
                if kept is None:
                    return
                self.cache.put(self.index_url, kept)
                self.cache.evict()
                with self._index_lock:
                    changed = kept != self._index_kept
                    if changed:
                        self._index, self._index_kept, self._index_failed = index, kept, None
                    listeners = (self._index_listeners or []) if changed else []
                    self._index_listeners = None
                for callback in listeners:
                    try:
                        callback(index)
                    except Exception:   # a view's callback that raised must not stop the others
                        pass
            except Exception:   # a failed refresh must not break the pool
                pass
            finally:
                with self._index_lock:
                    self._index_listeners = None

        try:
            self.pool.submit(work)
        except RuntimeError:   # the pool is shut down
            with self._index_lock:
                self._index_listeners = None

    def _indexed(self, derive: Callable[[SiteIndex], object], on_newer: Callable[[object], None] | None,
                 api: Callable[[], object]):
        """derive(the site's list). When the list is due for a refresh, on_newer gets derive(the newer list) if that
        differs. Without a list (no index_url, or the site answered with something else) the API answers instead (api);
        an offline error is raised: the API is on the same network."""

        if self.index_url is None:
            return api()
        try:
            index, due = self._site_index()
        except ApiError as exc:
            if exc.kind == "offline":
                raise
            return api()
        first = derive(index)
        if due:
            listener = None
            if on_newer is not None:
                def listener(newer: SiteIndex) -> None:
                    value = derive(newer)
                    if value != first:
                        on_newer(value)
            self._refresh_index(listener)
        return first

    def _parse_apps(self, answer: object) -> tuple[list[SiteApp], Mapping[str, object]]:
        if not isinstance(answer, Mapping) or not isinstance(answer.get("apps"), list):
            raise ApiError("bad-answer", "no list of apps")
        pagination = answer.get("pagination")
        return [_parse_app(raw, self.lang) for raw in answer["apps"]], pagination if isinstance(pagination, Mapping) else {}

    def search(self, query: str, category: str = "", page: int = 1, *,
               on_newer: Callable[[SearchPage], None] | None = None) -> SearchPage:
        return self._indexed(lambda index: index.search(query, category, page), on_newer,
                             lambda: self._api_search(query, category, page, on_newer))

    def _api_search(self, query: str, category: str, page: int,
                    on_newer: Callable[[SearchPage], None] | None) -> SearchPage:
        params: dict[str, object] = {"limit": PAGE_SIZE, "page": page}
        if query:
            params["q"] = query
        if category:
            params["category"] = category

        def parse(answer: object) -> SearchPage:
            apps, pagination = self._parse_apps(answer)
            total = _count(pagination.get("total")) if "total" in pagination else len(apps)
            return SearchPage(apps, _count(pagination.get("page")) or page,
                              _count(pagination.get("totalPages")) or 1, total)

        # lang picks the columns the site searches (Vietnamese or English text); it defaults to English there.
        return self._get_json("/api/apps", parse, {**params, "lang": self.lang}, on_newer=on_newer)

    def featured_only(self, *, on_newer: Callable[[list[SiteApp]], None] | None = None) -> list[SiteApp]:
        """The apps the site features; empty when it features none."""

        return self._indexed(SiteIndex.featured, on_newer, lambda: self._get_json(
            "/api/apps", lambda answer: self._parse_apps(answer)[0],
            {"featured": 1, "limit": PAGE_SIZE, "lang": self.lang}, on_newer=on_newer))

    def home_picks(self, *, on_newer: Callable[[list[SiteApp]], None] | None = None) -> list[SiteApp]:
        """A few verified apps of the site's list, others each day (SiteIndex.picks); from the API, the editors' picks,
        else the popular apps, of the site's home page."""

        day = datetime.date.fromtimestamp(self.cache.clock()).isoformat()
        return self._indexed(lambda index: index.picks(day), on_newer,
                             lambda: self._get_json("/api/apps/homepage", self._parse_home, on_newer=on_newer))

    def prefetch(self) -> None:
        """On the pool, warm the answers the Find apps page opens with; errors are ignored."""

        def warm(call: Callable[[], object]) -> None:
            try:
                call()
            except Exception:
                pass

        for call in (self.categories, self.featured_only, self.home_picks):
            try:
                self.pool.submit(warm, call)
            except RuntimeError:
                return

    def _parse_home(self, home: object) -> list[SiteApp]:
        if not isinstance(home, Mapping):
            raise ApiError("bad-answer", "no home page")
        for key in ("editors_picks", "popular"):
            picks = home.get(key)
            if isinstance(picks, list) and picks:
                return [_parse_app(raw, self.lang) for raw in picks]
        return []

    def detail(self, slug: str, *, on_newer: Callable[[SiteAppDetail], None] | None = None) -> SiteAppDetail:
        def parse(raw: object) -> SiteAppDetail:
            if not isinstance(raw, Mapping):
                raise ApiError("bad-answer", "an app is not an object")
            return SiteAppDetail(_parse_app(raw, self.lang), _screenshots(raw))

        return self._get_json("/api/apps/" + urllib.parse.quote(slug, safe=""), parse, on_newer=on_newer)

    def _parse_categories(self, raw: object) -> list[SiteCategory]:
        return _parse_categories(raw, self.lang)

    def categories(self, *, on_newer: Callable[[list[SiteCategory]], None] | None = None) -> list[SiteCategory]:
        return self._indexed(lambda index: index.categories, on_newer,
                             lambda: self._get_json("/api/categories", self._parse_categories, on_newer=on_newer))

    def icon_file(self, url: str) -> Path | None:
        """The icon as a file in the cache, fetched when it is not there; None when the address is not allowed or the
        icon does not come."""

        if not icon_url_ok(url):
            return None
        path = self.cache.path(url)
        if self.cache.get(url, ICON_TTL) is not None:
            return path
        try:
            data = self._fetch(url, MAX_ICON_BYTES, self.icon_opener)
        except ApiError:
            return None
        self.cache.put(url, data)
        self.cache.evict()
        return path if path.exists() else None

    def screenshot(self, url: str) -> bytes | None:
        """A screenshot's bytes, kept in memory only (never written to the cache); None when the address is not allowed
        or the picture does not come."""

        if not icon_url_ok(url):
            return None
        try:
            return self._fetch(url, MAX_SHOT_BYTES, self.icon_opener)
        except ApiError:
            return None


def _fold(text: str) -> str:
    text = unicodedata.normalize("NFD", text.casefold().replace("đ", "d"))
    return "".join(ch for ch in text if not unicodedata.combining(ch))


def catalog_matches(catalog: Catalog, query: str) -> list[App]:
    """The catalog's apps whose name, id or summary holds the query, ignoring case and accents."""

    needle = _fold(query.strip())
    if not needle:
        return []
    found = []
    for app in catalog.apps.values():
        haystack = " ".join([app.name, app.id, *(str(v) for v in app.summary.values())])
        if needle in _fold(haystack):
            found.append(app)
    return found


def merge_with_catalog(apps: list[SiteApp], catalog: Catalog, query: str) -> tuple[list[App], list[SiteApp]]:
    """The catalog's own matches first, then the site's apps without the ones the catalog already has."""

    rest = [app for app in apps if not catalog.app_for_site(app.flatpak_id, app.slug)]
    return catalog_matches(catalog, query), rest
