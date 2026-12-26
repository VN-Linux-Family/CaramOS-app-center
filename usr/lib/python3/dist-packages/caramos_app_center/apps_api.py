"""The community apps site (apps.vietnamlinuxfamily.net) for the Find apps page.

Lists, searches, categories and picks come from the site's whole list of apps: one static file that the site rewrites
every 30 minutes (INDEX_URL). It is downloaded once and searched on the computer, so typing waits for nothing. The file
leaves out the long descriptions: a search it answers with few apps also asks the API, which reads them. An app's page
(its description and screenshots) comes from the site's public read-only API. When the file cannot be read but the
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
import re
import tempfile
import threading
import time
import unicodedata
import urllib.error
import urllib.parse
import urllib.request
import zlib
from collections import Counter
from collections.abc import Callable, Mapping
from concurrent.futures import Future, ThreadPoolExecutor
from dataclasses import dataclass, replace
from pathlib import Path

from . import typed_keys
from .catalog import FLATPAK_RE, ID_RE, App, Catalog

API_BASE = "https://apps-api.vietnamlinuxfamily.net"
# The site's whole list of apps (every category with its number of apps, every app without its long description or
# screenshots), written by the site's Worker: backend/src/lib/dump.ts in VN-Linux-Family/apps-vietnamlinuxfamily.
INDEX_URL = "https://apps-media.vietnamlinuxfamily.net/data/v1/index.json"
SITE_APP_URL = "https://apps.vietnamlinuxfamily.net/app/{slug}"
ICON_HOSTS = ("apps-media.vietnamlinuxfamily.net", "dl.flathub.org", "flathub.org",
              "appstream.ubuntu.com")   # the last: icons and screenshots of the Ubuntu archive's apps (apt_apps.py)
API_TTL = 3600   # an answer this young is fresh
API_STALE = 7 * 86400   # an answer this young is still shown at once, and refreshed in the background
API_WORKERS = 4
ICON_TTL = 30 * 86400
CACHE_MAX_BYTES = 50 * 1024 * 1024
TIMEOUT = 20
PAGE_SIZE = 50
MAX_JSON_BYTES = 4 * 1024 * 1024
INDEX_MAX_BYTES = 16 * 1024 * 1024   # 0.45 MB (0.1 MB with gzip) for the site's 977 apps in December 2026
INDEX_RETRY = 300   # after the site answered but the file could not be read, the API serves the lists this long
# A search the list answers with fewer apps also asks the API, which reads the apps' long descriptions too ("teamviewer"
# finds RustDesk there, not in the list).
TOP_UP_BELOW = 5
HOME_PICKS = 8
# Categories the browse page's featured row leaves out (owner check 13/12: Vintage Story and Parallel Launcher among a
# few apps picked for everyone). Search and the category itself still find them.
NOT_FEATURED = frozenset({"game"})


def featurable(apps: list[SiteApp]) -> list[SiteApp]:
    return [app for app in apps if app.category_slug not in NOT_FEATURED]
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
    """kind: "offline" (no answer), "server" (an HTTP error, status) or "bad-answer" (an answer that is not what the site
    sends)."""

    def __init__(self, kind: str, message: str = "", status: int = 0) -> None:
        super().__init__(message or kind)
        self.kind = kind
        self.status = status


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
    # An app of the Ubuntu archive (apt_apps.py), not of the site: the package that installs it, its launcher and its
    # screenshots. Installed with the helper's pkg-install, opened by its launcher.
    apt_package: str = ""
    desktop_id: str = ""
    icon_name: str = ""
    screenshots: tuple[str, ...] = ()
    # The catalog id of the App Center's own app for a site app that is not on Flathub (the site's app_center_id):
    # the site's "Zalo for Linux" is the catalog's zalo-full. "" when the site names none.
    app_center_id: str = ""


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

    def drop(self, key: str) -> None:
        try:
            self.path(key).unlink(missing_ok=True)
        except OSError:
            pass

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
    """Only https from the site's own media server, Flathub's or the Ubuntu archive's (ICON_HOSTS)."""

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


def _kept(answer: object) -> bytes | None:
    """The bytes to keep on disk for a parsed answer; None when it cannot be written."""

    try:
        # ASCII escapes: a lone surrogate the site may send (as "\ud800") still writes.
        return json.dumps(answer).encode("ascii")
    except (ValueError, RecursionError):
        return None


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
    app_center_id = _text(raw.get("app_center_id"))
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
        app_center_id=app_center_id if ID_RE.fullmatch(app_center_id) else "",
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


_TOKEN = re.compile(r"\w+[+#]*")   # a word; "c++" and "c#" stay words
# The parts of a name written in one: "WeChat", "1Password", "RustDesk", "qBittorrent" (a capital after a small
# letter, or letters after digits, start a part).
_PARTS = re.compile(r"[A-Z]?[a-z]+|[A-Z]+(?![a-z])|\d+")
# A query word this long or longer may also match inside a word of a name ("torrent" in qBittorrent); a shorter one
# matches the start of a word only (owner check 13/12: "word" listed 1Password).
INSIDE_MIN = 5


def _tokens(text: str) -> tuple[tuple[str, str], ...]:
    """The words of text, each as (folded, in lower case with its accents). _fold drops case and accents, đ as d."""

    return tuple((_fold(word), word) for word in _TOKEN.findall(unicodedata.normalize("NFC", text.casefold())))


def name_parts(name: str) -> list[str]:
    """The parts of the words of a name written in one, folded, when a word has more than one ("WeChat": we, chat);
    the words themselves are _tokens'."""

    found = []
    for word in _TOKEN.findall(unicodedata.normalize("NFC", name)):
        parts = _PARTS.findall(word)
        if len(parts) > 1:
            found += [_fold(part) for part in parts]
    return found


def _page(apps: list[SiteApp], page: int) -> SearchPage:
    """Page `page` of apps, PAGE_SIZE apps a page."""

    page = max(1, page)
    start = (page - 1) * PAGE_SIZE
    return SearchPage(apps[start:start + PAGE_SIZE], page, max(1, -(-len(apps) // PAGE_SIZE)), len(apps))


@dataclass(frozen=True)
class _Entry:
    app: SiteApp
    name: str                                # the name's folded words, joined by spaces
    words: str                               # " " + the folded words of all the texts, joined by spaces
    name_words: tuple[tuple[str, str], ...]  # _tokens of the name
    texts: tuple[tuple[str, str], ...]       # _tokens of the name, its name_parts, then the other texts' _tokens
    name_all: tuple[tuple[str, str], ...] = ()   # name_words and the name's parts (name_parts)

    @classmethod
    def of(cls, app: SiteApp, texts: tuple[str, ...]) -> _Entry:
        """app, searched in its name, texts (its descriptions), its developer and its Flathub id."""

        name_words = _tokens(app.name)
        parts = tuple((part, part) for part in name_parts(app.name))
        words = name_words + parts + _tokens(" ".join([*texts, app.developer, app.flatpak_id]))
        return cls(app, " ".join(folded for folded, _ in name_words), " " + " ".join(folded for folded, _ in words),
                   name_words, words, name_words + parts)

    def rank(self, query: tuple[tuple[str, str, bool], ...],
             phrase: str) -> tuple[bool, int, int, int, int] | None:
        """How well the app answers the query (SiteIndex.query), lower first: (whether a word typed with accents only
        matched words written without any, the tier, how many words did so, -the words matched whole, -the words
        matched with the accents typed); None when a word of the query is missing.

        A word of the query matches a word of the texts that starts with it, accents ignored ("phon" finds "phòng").
        The accents typed only order the matches: "nhắn" lists "nhắn" first, then "nhận", and the apps that only
        have words written without accents ("nhanh") last. Telex shows such words while an English name is typed:
        "zô" for "zoom", "fỉ" for "firefox". The parts of a name written in one are words too ("chat" starts a word of
        "WeChat"). A word of INSIDE_MIN letters or more typed without accents also matches inside a word of the name
        ("torrent" finds "qBittorrent"; "word" does not find "1Password", "van" does not find "Advanced"). Tiers: 0 the name, 1 the
        name's start, 2 every word in the name, 3 the words together in the texts, 4 the words apart, 5 a Vietnamese
        word (one the list writes with accents somewhere) only inside a word of the name: "nhan" in "Enhancer"."""

        # Most apps miss a word of the query: two substring tests turn them away before the word by word walk.
        if not all(" " + folded in self.words or (len(folded) >= INSIDE_MIN and folded in self.name)
                   for folded, _, _ in query):
            return None
        names = self.name_words
        name_all = self.name_all or names
        whole = exact = conflicts = 0
        in_name, chance = True, False
        for folded, typed, vietnamese in query:
            accents = typed != folded
            best = None
            for word, written in self.texts:
                if word.startswith(folded):
                    found = (not accents or written != word, word == folded, accents and written.startswith(typed))
                    if best is None or found > best:
                        best = found
                        if found == (True, True, accents):   # nothing matches better
                            break
            inside = not accents and len(folded) >= INSIDE_MIN and any(folded in word for word, _ in names)
            if best is None:
                if not inside:
                    return None
                chance = chance or vietnamese
            else:
                conflicts += not best[0]
                whole += best[1]
                exact += best[2]
            if not ((inside and not vietnamese) or any(word.startswith(folded) for word, _ in name_all)):
                in_name = False
        last = len(query) - 1
        if chance:
            tier = 5
        elif len(names) > last and all(word.startswith(folded) and (i == last or word == folded)
                                       for i, ((folded, _, _), (word, _)) in enumerate(zip(query, names))):
            tier = 0 if len(names) == len(query) and names[last][0] == query[last][0] else 1
        elif in_name:
            tier = 2
        elif " " + phrase in self.words:
            tier = 3
        else:
            tier = 4
        return conflicts > 0, tier, conflicts, -whole, -exact


class SiteIndex:
    """The site's whole list of apps (INDEX_URL), searched on the computer."""

    def __init__(self, categories: list[SiteCategory], entries: list[_Entry]) -> None:
        self.categories = categories
        self._entries = entries   # the file's order: newest first
        self._by_slug = {e.app.slug: e for e in entries}
        # The folded words that the list writes with accents more often than without ("nhan" from "nhắn", "nhận"):
        # typed without accents, such a word is Vietnamese, and an English name only holds it by chance ("nhan" in
        # "Enhancer"). "chat" stays English: "chất" is rarer than "chat" there, so "chat" in "WeChat" is in the name.
        accented: Counter[str] = Counter()
        plain: Counter[str] = Counter()
        for e in entries:
            for folded, written in e.texts:
                (accented if folded != written else plain)[folded] += 1
        self._vietnamese = frozenset(word for word, n in accented.items() if n > plain[word])
        self._names = typed_keys.starts(word for e in entries for word, _ in e.name_all if word.isalnum())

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
            entries.append(_Entry.of(app, (_text(item.get("short_desc")), _text(item.get("short_desc_en")))))
        return cls(categories, entries)

    def query(self, text: str) -> tuple[tuple[str, str, bool], ...]:
        """The words of text (_tokens), each with whether it is a Vietnamese word typed without its accents."""

        return tuple((folded, typed, folded in self._vietnamese) for folded, typed in _tokens(text))

    def found(self, query: str, category: str = "") -> tuple[list[SiteApp], int]:
        """(the apps that answer the query, best first; how many of them match the accents typed: the others come
        last). Between them stand the apps whose name has the keys that a Vietnamese keyboard may have made the query of
        ("zôm": Zoom, typed_keys.py). With a query, ordered by _Entry.rank, then the verified apps first, then by name; a query without a word
        ("#", "...") finds nothing. Without one, every app: the verified apps first, then by name. Unlike the site's
        GET /api/apps, which lists the newest apps first and also reads the long descriptions."""

        words = self.query(query)
        entries = [e for e in self._entries if not category or e.app.category_slug == category]
        if words:
            ranked = self._ranked(entries, words)
            apps = [e.app for _, e in ranked]
            close = sum(1 for rank, _ in ranked if not rank[0])
            typed = []   # by the keys of the words, in the name only (tier 0 to 2)
            seen = {app.slug for app in apps[:close]}
            for keys in typed_keys.queries(query, self._names):
                typed += [e.app for rank, e in self._ranked(entries, self.query(keys))
                          if rank[1] <= 2 and e.app.slug not in seen]
                seen.update(app.slug for app in typed)
            return apps[:close] + typed + [app for app in apps[close:] if app.slug not in seen], close
        if query.strip():
            return [], 0
        apps = [e.app for e in sorted(entries, key=lambda e: (not e.app.verified, e.name, e.app.slug))]
        return apps, len(apps)

    @staticmethod
    def _ranked(entries: list[_Entry], words: tuple[tuple[str, str, bool], ...]) -> list[tuple[tuple, _Entry]]:
        phrase = " ".join(folded for folded, _, _ in words)
        ranked = [(rank, e) for e in entries if (rank := e.rank(words, phrase)) is not None]
        ranked.sort(key=lambda item: (item[0], not item[1].app.verified, item[1].name, item[1].app.slug))
        return ranked

    def search(self, query: str, category: str = "", page: int = 1) -> SearchPage:
        """A page of found(query, category)."""

        return _page(self.found(query, category)[0], page)

    def joined(self, query: str, close: list[SiteApp], known: list[SiteApp],
               apps: list[SiteApp]) -> tuple[list[SiteApp], int]:
        """close (the first apps that found gives for the query: they match its accents typed) and the apps that the
        site's API found (apps) that join them, ranked together as found ranks: (those apps, best first; how many of
        apps joined). An app joins when known (found's apps) lacks it and it answers the query with its accents typed,
        in its name, descriptions (the long one too), developer or Flathub id. The API finds the query inside any word
        ("hát" in "phát"; "_" matches every app there)."""

        words = self.query(query)
        if not words:
            return close, 0
        phrase = " ".join(folded for folded, _, _ in words)
        seen = {app.slug for app in known}
        ranked = [(self._by_slug[app.slug].rank(words, phrase), self._by_slug[app.slug]) for app in close]
        for app in apps:
            if app.slug in seen:
                continue
            entry = _Entry.of(app, (app.short_desc, app.description))
            rank = entry.rank(words, phrase)
            if rank is not None and not rank[0]:
                seen.add(app.slug)
                ranked.append((rank, entry))
        ranked.sort(key=lambda item: (item[0], not item[1].app.verified, item[1].name, item[1].app.slug))
        return [e.app for _, e in ranked], len(ranked) - len(close)

    def featured(self) -> list[SiteApp]:
        return featurable([e.app for e in self._entries if e.app.featured])[:PAGE_SIZE]

    def picks(self, day: str) -> list[SiteApp]:
        """HOME_PICKS verified apps with an icon, others each day (day: "2026-12-08"). Each app's place comes from a
        hash of the day and its slug, so an app added to the list changes one pick at most."""

        apps = featurable([e.app for e in self._entries if e.app.verified and e.app.icon_url])
        apps.sort(key=lambda app: hashlib.sha256(f"{day}/{app.slug}".encode()).digest())
        return apps[:HOME_PICKS]


def _merge(index: SiteIndex, query: str, listed: list[SiteApp], close: int, answer: SearchPage) -> SearchPage:
    """Page 1 of listed (index.found's apps for the query; the first close of them match the accents typed) with the
    apps of the API's answer that listed lacks and that answer the query, ranked with those close ones (index.joined),
    before the apps that match only without the accents typed. "kế toán": GnuCash and KMyMoney, whose long
    descriptions say "kế toán", before Surfshark ("Kết nối web an toàn"), then KeePassXC. The list's later pages
    stay as they are."""

    found = _page(listed, 1)
    close = min(close, len(found.apps))
    best, joined = index.joined(query, found.apps[:close], listed, answer.apps)
    if not joined:
        return found
    return SearchPage(best + found.apps[close:], 1, found.total_pages, found.total + joined)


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
        self._index_lock = threading.Lock()      # guards the fields below
        self._index: SiteIndex | None = None
        self._index_kept: bytes | None = None
        self._index_loading: Future | None = None   # the first load that runs: callers that come meanwhile share it
        self._index_failed: float | None = None   # when the site last answered with something that is not the file
        self._index_tried: float | None = None    # when this session last downloaded the list, or tried to
        self._index_ok = True                     # whether that download worked
        self._index_listeners: list[Callable[[SiteIndex], None]] | None = None   # None: no refresh runs
        self._search_seq = itertools.count(1)   # numbers the searches, oldest first
        self._top_up_lock = threading.Lock()      # guards the fields below
        self._top_up_seq = 0                      # the search whose top-up runs or waits
        self._top_up_running = False
        self._top_up_next: Callable[[], None] | None = None

    @property
    def version(self) -> str:
        with self._version_lock:   # the first requests run side by side: one asks, the others wait for its answer
            if callable(self._version):
                self._version = self._version()
            return self._version

    def file(self, url: str, limit: int) -> bytes:
        """One of the site's static files, as it is now (help_board.py keeps its own copies)."""

        return self._fetch(url, limit, gzip=True)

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
            raise ApiError("server", f"{url}: HTTP {exc.code}", exc.code) from exc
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
                  limit: int | None = None) -> tuple[object, bytes | None]:
        """(the parsed answer, the bytes to keep for it). parse checks the shape (raising ApiError) before anything is
        kept. The kept bytes are the answer without its `install_command` keys; None when they cannot be written (the
        site is asked again next time). limit: MAX_JSON_BYTES when None (read here, so a test can lower it)."""

        answer = _loads(self._fetch(url, MAX_JSON_BYTES if limit is None else limit, gzip=True))
        return parse(answer), _kept(answer)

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
            mine = self._refreshing[url] = [on_newer] if on_newer is not None else []

        def close() -> list[Callable[[object], None]]:
            """This refresh's callers; no caller joins them from now on. A newer refresh's list stays."""

            with self._refreshing_lock:
                if self._refreshing.get(url) is mine:
                    del self._refreshing[url]
            return mine

        def work() -> None:
            try:
                result, kept = self._download(url, parse)
                if kept is None:
                    return
                self.cache.put(url, kept)
                self.cache.evict()
                callbacks = close()
                if kept != old:
                    for callback in callbacks:
                        try:
                            callback(result)
                        except Exception:   # a view's callback that raised must not stop the others
                            pass
            except Exception:   # a failed refresh must not break the pool
                pass
            finally:
                close()

        try:
            self.pool.submit(work)
        except RuntimeError:   # the pool is shut down
            close()

    def _get_json(self, path: str, parse: Callable[[object], object], params: Mapping[str, object] | None = None,
                  *, on_newer: Callable[[object], None] | None = None, max_age: int = API_STALE,
                  network: bool = True):
        """The parsed answer. A cached answer up to max_age old that parses is returned at once; when it is older than
        API_TTL it is refreshed in the background (_refresh). With none, the site is asked and a failure raises.
        Without network, nothing is asked or refreshed: an answer not on disk raises ApiError "offline"."""

        url = API_BASE + path
        if params:
            url += "?" + urllib.parse.urlencode(params)
        cached = self.cache.get(url, max_age)
        if cached is not None:
            try:
                result = parse(_loads(cached))
            except ApiError:
                pass   # a bad file in the cache: ask the site again
            else:
                age = self.cache.age(url)
                if network and (age is None or age > API_TTL):
                    self._refresh(url, parse, cached, on_newer)
                return result
        if not network:
            raise ApiError("offline", f"{url}: not on disk")
        result, kept = self._download(url, parse)
        if kept is not None:
            self.cache.put(url, kept)
            self.cache.evict()
        return result

    def _parse_index(self, raw: object) -> SiteIndex:
        return SiteIndex.parse(raw, self.lang)

    def _tried_lately(self) -> bool:
        """Under _index_lock: this session downloaded the list, or tried to, less than API_TTL ago (INDEX_RETRY after
        a failure). The disk cache may not say so: it may be unwritable."""

        tried = self._index_tried
        return tried is not None and 0 <= self.cache.clock() - tried < (API_TTL if self._index_ok else INDEX_RETRY)

    def _site_index(self) -> tuple[SiteIndex, bool]:
        """(the site's list, whether it is due for a refresh). From memory, else from the disk cache (up to API_STALE
        old), else downloaded (_first_index). Due when the copy on disk is older than API_TTL or missing, but not when
        _tried_lately: a cache that cannot be written, or a site that keeps failing, costs a download an hour (or 5
        minutes), not one a search. Raises ApiError, "server" also when the site answered with something that is not
        the file in the last INDEX_RETRY seconds."""

        # The age before the list: a refresh replaces the list in memory first and writes the file after, so a caller
        # that sees the new file also sees the new list.
        age = self.cache.age(self.index_url)
        with self._index_lock:
            index, lately = self._index, self._tried_lately()
        if index is None:
            index = self._first_index()
            age = self.cache.age(self.index_url)
            with self._index_lock:
                lately = self._tried_lately()
        return index, not lately and (age is None or age < 0 or age > API_TTL)

    def _first_index(self) -> SiteIndex:
        """The first load (_load_index), one at a time: callers that come while it runs share its result, or its error
        ("offline" too: another try would wait as long for the same answer). The next call after it tries again."""

        with self._index_lock:
            if self._index is not None:
                return self._index
            future, mine = self._index_loading, False
            if future is None:
                future, mine = Future(), True
                self._index_loading = future
        if not mine:
            return future.result()
        try:
            index = self._load_index()
        except BaseException as exc:
            future.set_exception(exc)
            raise
        else:
            future.set_result(index)
            return index
        finally:
            with self._index_lock:
                self._index_loading = None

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
        with self._index_lock:
            self._index, self._index_kept, self._index_failed = index, kept, None
            self._index_tried, self._index_ok = self.cache.clock(), True
        if kept is not None:
            self.cache.put(url, kept)
            self.cache.evict()
        return index

    def _refresh_index(self, listener: Callable[[SiteIndex], None] | None, seen: SiteIndex) -> SiteIndex | None:
        """On the pool, once at a time: download the list again. A different one replaces the one in memory and is
        given to every listener that asked while it ran; the same one only renews its age and is not parsed again; a
        failure changes nothing (and the next try waits INDEX_RETRY). seen: the list the caller derived from. When the
        one in memory is no longer it, that one is returned and nothing starts: the caller derives again."""

        with self._index_lock:
            if self._index is not seen:
                return self._index
            if self._index_listeners is not None:   # a refresh runs: this listener gets its answer too
                if listener is not None:
                    self._index_listeners.append(listener)
                return None
            if self._tried_lately():   # a refresh ended after the caller looked, with the list it has
                return None
            mine = self._index_listeners = [listener] if listener is not None else []

        def close() -> None:
            if self._index_listeners is mine:   # a newer refresh's list stays
                self._index_listeners = None

        def work() -> None:
            try:
                answer = _loads(self._fetch(self.index_url, INDEX_MAX_BYTES, gzip=True))
                kept = _kept(answer)
                with self._index_lock:
                    same = kept is not None and kept == self._index_kept
                index = None if same else self._parse_index(answer)
                with self._index_lock:
                    if index is not None:
                        self._index, self._index_kept, self._index_failed = index, kept, None
                    self._index_tried, self._index_ok = self.cache.clock(), True
                    listeners = mine if index is not None else []
                    close()
                if kept is not None:
                    self.cache.put(self.index_url, kept)   # after the list in memory (see _site_index)
                    self.cache.evict()
                for callback in listeners:
                    try:
                        callback(index)
                    except Exception:   # a view's callback that raised must not stop the others
                        pass
            except Exception:   # a failed refresh must not break the pool
                with self._index_lock:
                    self._index_tried, self._index_ok = self.cache.clock(), False
            finally:
                with self._index_lock:
                    close()

        try:
            self.pool.submit(work)
        except RuntimeError:   # the pool is shut down
            with self._index_lock:
                close()
        return None

    def _indexed(self, derive: Callable[[SiteIndex], object], on_newer: Callable[[object], None] | None,
                 api: Callable[[], object]):
        """derive(the site's list). When the list is due for a refresh, on_newer gets derive(the newer list) if that
        differs. Without a list (no index_url, or the site answered with something else) the API answers instead (api);
        an offline error is raised: the API is on the same network. When the API fails too, the next call asks for the
        list again (Try again), without waiting INDEX_RETRY."""

        if self.index_url is None:
            return api()
        try:
            index, due = self._site_index()
        except ApiError as exc:
            if exc.kind == "offline":
                raise
            try:
                return api()
            except ApiError:
                with self._index_lock:
                    self._index_failed = None
                raise
        first = derive(index)
        if due:
            listener = None
            if on_newer is not None:
                def listener(newer: SiteIndex) -> None:
                    value = derive(newer)
                    if value != first:
                        on_newer(value)
            newer = self._refresh_index(listener, index)
            if newer is not None:   # the list changed while this call read it
                first = derive(newer)
        return first

    def _parse_apps(self, answer: object) -> tuple[list[SiteApp], Mapping[str, object]]:
        if not isinstance(answer, Mapping) or not isinstance(answer.get("apps"), list):
            raise ApiError("bad-answer", "no list of apps")
        pagination = answer.get("pagination")
        return [_parse_app(raw, self.lang) for raw in answer["apps"]], pagination if isinstance(pagination, Mapping) else {}

    def search(self, query: str, category: str = "", page: int = 1, *,
               on_newer: Callable[[SearchPage], None] | None = None) -> SearchPage:
        """A page of the site's apps for the query (SiteIndex.search). A page 1 from the list with fewer than
        TOP_UP_BELOW apps that match the accents typed also gets the apps that the API's answer for the query adds and
        that answer it (_merge): the API also reads the long descriptions. The API's answer joins at once when it is
        on disk; when that copy is older than API_TTL, or missing, the site is asked, one search at a time
        (_top_up_later), and on_newer gets its apps with the list in memory once it answered."""

        seq = next(self._search_seq)
        asked: list[SearchPage] = []   # pages from the list whose API answer is to be asked for

        def from_list(index: SiteIndex) -> SearchPage:
            listed, close = index.found(query, category)
            if page != 1 or close >= TOP_UP_BELOW or not index.query(query):
                return _page(listed, page)
            fresh = self._with_api(index, query, category, listed, close, max_age=API_TTL)
            if fresh is not None:
                return fresh
            shown = self._with_api(index, query, category, listed, close, max_age=API_STALE) or _page(listed, 1)
            asked.append(shown)
            return shown

        first = self._indexed(from_list, on_newer, lambda: self._api_search(query, category, page, on_newer))
        # A refresh of the list may give its listener a page (and add it to asked) before this line: the search's own
        # page still gets its top-up.
        if on_newer is not None and any(shown is first for shown in asked):
            def top_up() -> None:   # an error ends it (_top_up_later): the list's answer stays
                answer = self._api_search(query, category, 1, None, max_age=API_TTL, network=True)
                with self._index_lock:
                    index = self._index   # after the answer: a refresh meanwhile may have brought a newer list
                if index is None:
                    return
                more = _merge(index, query, *index.found(query, category), answer)
                if more != first:
                    on_newer(more)
            self._top_up_later(top_up, seq)
        return first

    def _with_api(self, index: SiteIndex, query: str, category: str, listed: list[SiteApp], close: int, *,
                  max_age: int) -> SearchPage | None:
        """_merge with the API's page 1 for the query when that answer, up to max_age old, is on disk; None when it is
        not. Nothing is asked here."""

        try:
            answer = self._api_search(query, category, 1, None, max_age=max_age, network=False)
        except Exception:
            return None
        return _merge(index, query, listed, close, answer)

    def _top_up_later(self, job: Callable[[], None], seq: int) -> None:
        """job on the pool, one at a time. seq: the search's number. A job that comes while one runs waits, in place of
        any job already waiting; a job of a search older than the one that runs or waits is dropped, so the newest
        search's job is the one left. A network that hangs then holds one worker, not every search's."""

        with self._top_up_lock:
            if seq <= self._top_up_seq:
                return
            self._top_up_seq = seq
            if self._top_up_running:
                self._top_up_next = job
                return
            self._top_up_running = True

        def run(job: Callable[[], None] | None = job) -> None:
            while job is not None:
                try:
                    job()
                except Exception:
                    pass
                with self._top_up_lock:
                    job, self._top_up_next = self._top_up_next, None
                    if job is None:
                        self._top_up_running = False

        try:
            self.pool.submit(run)
        except RuntimeError:   # the pool is shut down
            with self._top_up_lock:
                self._top_up_running, self._top_up_next = False, None

    def _api_search(self, query: str, category: str, page: int, on_newer: Callable[[SearchPage], None] | None, *,
                    max_age: int = API_STALE, network: bool = True) -> SearchPage:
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
        return self._get_json("/api/apps", parse, {**params, "lang": self.lang}, on_newer=on_newer, max_age=max_age,
                              network=network)

    def featured_only(self, *, on_newer: Callable[[list[SiteApp]], None] | None = None) -> list[SiteApp]:
        """The apps the site features; empty when it features none."""

        return self._indexed(SiteIndex.featured, on_newer, lambda: self._get_json(
            "/api/apps", lambda answer: featurable(self._parse_apps(answer)[0]),
            {"featured": 1, "limit": PAGE_SIZE, "lang": self.lang}, on_newer=on_newer))

    def home_picks(self, *, on_newer: Callable[[list[SiteApp]], None] | None = None) -> list[SiteApp]:
        """A few verified apps of the site's list, others each day (SiteIndex.picks); from the API, the editors' picks,
        else the popular apps, of the site's home page."""

        day = datetime.date.fromtimestamp(self.cache.clock()).isoformat()
        return self._indexed(lambda index: index.picks(day), on_newer,
                             lambda: self._get_json("/api/apps/homepage", self._parse_home, on_newer=on_newer))

    def _parse_home(self, home: object) -> list[SiteApp]:
        if not isinstance(home, Mapping):
            raise ApiError("bad-answer", "no home page")
        for key in ("editors_picks", "popular"):
            picks = home.get(key)
            apps = featurable([_parse_app(raw, self.lang) for raw in picks]) if isinstance(picks, list) else []
            if apps:
                return apps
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

    def site_apps(self) -> list[SiteApp]:
        """Every app of the site's list (INDEX_URL), for finding a catalog app's page on the site (reviews.site_slug);
        [] when only the API answers. Blocking; an offline error is raised."""

        return self._indexed(lambda index: [entry.app for entry in index._entries], None, lambda: [])

    def screenshot(self, url: str) -> bytes | None:
        """A screenshot's bytes, kept in memory only (never written to the cache); None when the address is not allowed
        or the picture does not come."""

        if not icon_url_ok(url):
            return None
        try:
            return self._fetch(url, MAX_SHOT_BYTES, self.icon_opener)
        except ApiError:
            return None


def site_app_of(app, lang: str) -> SiteApp:
    """An app of the Ubuntu archive (apt_apps.AptApp) as Find apps shows the site's apps."""

    return SiteApp(slug=f"apt-{app.package}", name=app.name(lang), short_desc=app.summary(lang),
                   description=app.description(lang), icon_url=app.icon_url if icon_url_ok(app.icon_url) else "",
                   flatpak_id="", download_url="", website_url=app.homepage, source_code_url="", license=app.license,
                   developer=app.developer, rating=None, review_count=0, category_slug="", category_name="",
                   featured=False, verified=False, apt_package=app.package, desktop_id=app.desktop_id,
                   icon_name=app.icon_name, screenshots=app.screenshots)


def _fold(text: str) -> str:
    text = unicodedata.normalize("NFD", text.casefold().replace("đ", "d"))
    return "".join(ch for ch in text if not unicodedata.combining(ch))


_WORDS = re.compile(r"[a-z0-9]+")


def catalog_matches(catalog: Catalog, query: str) -> list[App]:
    """The catalog's apps whose name, id or summary holds the query (INSIDE_MIN letters or more), ignoring case and
    accents, or whose name (its parts too: "WeChat"), id, summary or keywords have a word starting with each word of the
    query ("quan ly hoc sinh" finds Veyon; "word" does not find inside "1Password"). The app whose name is
    the query comes first ("chatgpt": ChatGPT, then the apps that say they work with it). Last come the apps for
    the keys that a Vietnamese keyboard may have made the query of ("zôm": Zoom, typed_keys.py), first the one whose whole
    name they are."""

    found = _catalog_answers(catalog, query)
    known = typed_keys.starts(
        word for app in catalog.apps.values()
        for text in (app.name, app.id, *name_parts(app.name), *(v for words in (app.keywords or {}).values() for v in words))
        if text.isascii() for word in _WORDS.findall(_fold(text)))
    for keys in typed_keys.queries(query, known):
        more = [app for app in _catalog_answers(catalog, keys) if app not in found or _fold(app.name) == keys]
        named = [app for app in more if _fold(app.name) == keys]
        found = named + [app for app in found if app not in named] + [app for app in more if app not in named]
    return found


def _catalog_answers(catalog: Catalog, query: str) -> list[App]:
    needle = " ".join(_fold(query.strip()).split())
    words = _WORDS.findall(needle)
    if not needle:
        return []
    named, found = [], []
    for app in catalog.apps.values():
        haystack = _fold(" ".join([app.name, app.id, *(str(v) for v in app.summary.values())]))
        if len(needle) >= INSIDE_MIN and needle in haystack:
            (named if _fold(app.name) == needle else found).append(app)
            continue
        more = [" ".join(v) for v in (app.keywords or {}).values()]
        have = _WORDS.findall(_fold(" ".join([haystack, *name_parts(app.name), *more])))
        if words and all(any(word_of.startswith(word) for word_of in have) for word in words):
            (named if _fold(app.name) == needle else found).append(app)
    return named + found


def merge_with_catalog(apps: list[SiteApp], catalog: Catalog, query: str) -> tuple[list[App], list[SiteApp]]:
    """The catalog's own matches first, then the site's apps without the ones the catalog already has."""

    rest = [app for app in apps if not catalog.app_for_site(app.flatpak_id, app.slug, app.app_center_id)]
    return catalog_matches(catalog, query), rest
