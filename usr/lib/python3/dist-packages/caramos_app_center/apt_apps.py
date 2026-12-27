"""Apps of the Ubuntu archive for Find apps: the desktop applications in the archive's AppStream data (DEP-11).

apt downloads, next to the package lists, one `*_dep11_Components-<arch>.yml.gz` file per archive part
(/var/lib/apt/lists, linked from /var/lib/app-info/yaml). Each lists the archive's applications with their names,
summaries and keywords in many languages, their icons and screenshots on the archive's media server (MediaBaseUrl), and
the package that installs them. This is what Linux Mint's Software Manager searches, so GParted, Timeshift or
VirtualBox are found here as there.

Reading the files takes seconds (2400 apps), so the result is kept in the App Center's cache folder and read again only
when apt changed a file. A short-lived process of its own reads them (python3 -m caramos_app_center.apt_apps): the
process that parses them keeps tens of MB it no longer uses (measured 2026-12-13: 23-38 MB after the apps were let go).
The cache is one file per language, and the App Center keeps in memory only what a search and a tile need, in that
language (with C and English): 4 MB for 1979 apps instead of 25-29 MB with every language and description. An app's page
reads its description, screenshots and links from the cache file when it opens (details).

Matching is done on the computer, ignoring case and accents. Packages that only pull in a Snap on Ubuntu (Firefox,
Chromium, Thunderbird) and packages the App Center catalog installs itself are left out.
Without GTK, so the tests can use it.
"""

from __future__ import annotations

import fcntl
import gzip
import html
import json
import os
import re
import subprocess
import sys
import tempfile
import unicodedata
from collections.abc import Iterable, Mapping
from dataclasses import asdict, dataclass, field, replace
from pathlib import Path

from . import typed_keys

YAML_DIRS = (Path("/var/lib/app-info/yaml"), Path("/var/lib/apt/lists"))
YAML_GLOB = "*_dep11_Components-*.yml.gz"
CACHE_FORMAT = 2
OLD_CACHES = ("apt-apps-1.json",)
LOCK_NAME = "apt-apps.lock"
# The process that reads the archive's files: minutes at most, even on an old computer.
BUILD_TIMEOUT = 600
# What an app's page needs and the list kept for searching does not.
DETAIL_FIELDS = ("descriptions", "homepage", "license", "developer", "screenshots")
MEDIA_HOSTS = ("appstream.ubuntu.com",)
# Ubuntu's packages that install a Snap instead of the app; CaramOS has no Snap.
SNAP_STAND_INS = frozenset({"firefox", "chromium-browser", "chromium", "thunderbird"})
PACKAGE_RE = re.compile(r"^[a-z0-9][a-z0-9+.-]{0,99}$")
DESKTOP_ID_RE = re.compile(r"^[A-Za-z0-9_.+-]{1,200}$")
MAX_RESULTS = 12
MAX_SCREENSHOTS = 4
TEXT_LIMIT = 4000
# Later parts win for the same package: the security and updates parts carry the newest data.
_PART_ORDER = ("backports", "noble_", "updates", "security")


@dataclass(frozen=True)
class AptApp:
    package: str
    desktop_id: str
    names: dict[str, str]
    summaries: dict[str, str]
    descriptions: dict[str, str]
    keywords: dict[str, list[str]]
    icon_url: str
    icon_name: str
    homepage: str
    license: str
    developer: str
    screenshots: tuple[str, ...]
    # Where details() reads the fields of DETAIL_FIELDS: the cache file and the place of this app's line in it.
    source: str = field(default="", compare=False)
    at: int = field(default=-1, compare=False)

    def text(self, field: Mapping[str, str], lang: str) -> str:
        lang = lang.split(".")[0].split("@")[0]
        for key in (lang, lang.split("_")[0], "C", "en"):
            if field.get(key):
                return field[key]
        return ""

    def name(self, lang: str) -> str:
        """The name in lang when it still holds the app's own name (GParted's Vietnamese name does), else the app's own
        name: Ubuntu's Vietnamese names are sometimes one plain word ("Máy" for GNOME Boxes)."""

        own = self.names.get("C") or self.text(self.names, "en")
        local = self.text(self.names, lang)
        if own and local and fold(own) not in fold(local):
            return own
        return local or own or self.package

    def summary(self, lang: str) -> str:
        return self.text(self.summaries, lang)

    def description(self, lang: str) -> str:
        return self.text(self.descriptions, lang)


def fold(text: str) -> str:
    text = unicodedata.normalize("NFD", text.casefold().replace("đ", "d"))
    return "".join(ch for ch in text if not unicodedata.combining(ch))


def _strings(value: object) -> dict[str, str]:
    if not isinstance(value, Mapping):
        return {}
    return {str(k): " ".join(str(v).split())[:TEXT_LIMIT] for k, v in value.items() if isinstance(v, str) and v.strip()}


_TAG = re.compile(r"<[^>]+>")
_BREAK = re.compile(r"</p>|<br\s*/?>|</li>", re.IGNORECASE)
_ITEM = re.compile(r"<li>", re.IGNORECASE)


def plain_text(markup: str) -> str:
    """AppStream's description markup (p, ul, ol, li, em, code) as plain paragraphs."""

    text = _ITEM.sub("• ", _BREAK.sub("\n", markup))
    text = html.unescape(_TAG.sub("", text))
    lines = [" ".join(line.split()) for line in text.splitlines()]
    return "\n".join(line for line in lines if line)[:TEXT_LIMIT]


def _https_media(base: str, path: object) -> str:
    if not isinstance(path, str) or not path or ".." in path or not base:
        return ""
    url = f"{base.rstrip('/')}/{path.lstrip('/')}"
    from urllib.parse import urlsplit

    parts = urlsplit(url)
    return url if parts.scheme == "https" and parts.hostname in MEDIA_HOSTS else ""


def _icon(raw: object, base: str) -> tuple[str, str]:
    if not isinstance(raw, Mapping):
        return "", ""
    url = ""
    remote = [r for r in raw.get("remote") or [] if isinstance(r, Mapping)]
    if remote:
        best = max(remote, key=lambda r: r.get("width") or 0)
        url = _https_media(base, best.get("url"))
    stock = raw.get("stock") if isinstance(raw.get("stock"), str) else ""
    return url, stock


def _screenshots(raw: object, base: str) -> tuple[str, ...]:
    found = []
    for shot in raw if isinstance(raw, list) else []:
        if not isinstance(shot, Mapping):
            continue
        source = shot.get("source-image")
        url = _https_media(base, source.get("url")) if isinstance(source, Mapping) else ""
        if url:
            found.append(url)
        if len(found) >= MAX_SCREENSHOTS:
            break
    return tuple(found)


def parse_component(doc: Mapping[str, object], base: str) -> AptApp | None:
    """One DEP-11 component, or None when it is not an application with a package."""

    if doc.get("Type") != "desktop-application":
        return None
    package = doc.get("Package")
    if not isinstance(package, str) or not PACKAGE_RE.fullmatch(package):
        return None
    names = _strings(doc.get("Name"))
    if not names:
        return None
    desktop_id = ""
    launchable = doc.get("Launchable")
    if isinstance(launchable, Mapping):
        ids = launchable.get("desktop-id")
        if isinstance(ids, list) and ids and isinstance(ids[0], str):
            desktop_id = ids[0]
    if not desktop_id and isinstance(doc.get("ID"), str) and str(doc["ID"]).endswith(".desktop"):
        desktop_id = str(doc["ID"])
    if not DESKTOP_ID_RE.fullmatch(desktop_id):
        desktop_id = ""
    keywords = {}
    raw_keywords = doc.get("Keywords")
    if isinstance(raw_keywords, Mapping):
        keywords = {str(k): [str(w) for w in v if isinstance(w, str)][:30]
                    for k, v in raw_keywords.items() if isinstance(v, list)}
    descriptions = {k: plain_text(v) for k, v in _strings(doc.get("Description")).items()}
    urls = doc.get("Url") if isinstance(doc.get("Url"), Mapping) else {}
    homepage = urls.get("homepage", "") if isinstance(urls.get("homepage"), str) else ""
    icon_url, icon_name = _icon(doc.get("Icon"), base)
    developer = doc.get("DeveloperName")
    developer = _strings(developer).get("C", "") if isinstance(developer, Mapping) else ""
    licence = doc.get("ProjectLicense") if isinstance(doc.get("ProjectLicense"), str) else ""
    return AptApp(package=package, desktop_id=desktop_id, names=names, summaries=_strings(doc.get("Summary")),
                  descriptions=descriptions, keywords=keywords, icon_url=icon_url, icon_name=icon_name,
                  homepage=homepage if homepage.startswith("https://") else "", license=str(licence)[:200],
                  developer=developer[:200], screenshots=_screenshots(doc.get("Screenshots"), base))


def _part_rank(path: Path) -> int:
    name = path.name
    for rank, marker in enumerate(_PART_ORDER):
        if marker in name:
            return rank
    return 1


def source_files(dirs: Iterable[Path] = YAML_DIRS) -> list[Path]:
    for directory in dirs:
        try:
            files = sorted(directory.glob(YAML_GLOB), key=lambda p: (_part_rank(p), p.name))
        except OSError:
            continue
        if files:
            return files
    return []


def read_file(path: Path) -> list[AptApp]:
    import yaml   # python3-yaml; the C loader when there is one

    loader = getattr(yaml, "CSafeLoader", yaml.SafeLoader)
    apps = []
    with gzip.open(path, "rt", encoding="utf-8") as handle:
        docs = yaml.load_all(handle, Loader=loader)
        header = next(docs, None) or {}
        base = header.get("MediaBaseUrl", "") if isinstance(header, Mapping) else ""
        for doc in docs:
            if isinstance(doc, Mapping):
                app = parse_component(doc, str(base or ""))
                if app is not None:
                    apps.append(app)
    return apps


def _signature(files: list[Path]) -> list[list]:
    signature = []
    for path in files:
        try:
            stat = path.stat()
        except OSError:
            continue
        signature.append([path.name, stat.st_size, int(stat.st_mtime)])
    return signature


def cache_name(lang: str) -> str:
    """The cache file of a language ("vi", "vi_VN.UTF-8" and "vi_VN" share one; "" keeps every language)."""

    return f"apt-apps-{CACHE_FORMAT}-{_base(lang) or 'all'}.jsonl"


def _base(lang: str) -> str:
    return lang.split(".")[0].split("@")[0].split("_")[0]


def _texts_of(lang: str):
    """The keys of names, summaries, descriptions and keywords that AptApp.text and matches read for lang."""

    base = _base(lang)
    if not base:
        return lambda _key: True
    return lambda key: key in ("C", "en") or _base(key) == base


def _cut(app: AptApp, keep) -> AptApp:
    return replace(app, names={k: v for k, v in app.names.items() if keep(k)},
                   summaries={k: v for k, v in app.summaries.items() if keep(k)},
                   descriptions={k: v for k, v in app.descriptions.items() if keep(k)},
                   keywords={k: v for k, v in app.keywords.items() if keep(k)})


def _read_cache(path: Path, signature: list[list]) -> list[AptApp] | None:
    """The searching list of the cache file, without its details; None when it is missing, broken or out of date.

    The file: a header line ({"format", "sources"}), a line with the list ({"apps": [...]}, each app with `at`, where
    its details line starts), then one line of details per app."""

    try:
        with path.open("rb") as handle:
            header = json.loads(handle.readline())
            if header.get("format") != CACHE_FORMAT or header.get("sources") != signature:
                return None
            listed = json.loads(handle.readline())
        source = str(path)
        return [AptApp(**{**raw, "descriptions": {}, "homepage": "", "license": "", "developer": "", "screenshots": (),
                          "source": source}) for raw in listed["apps"]]
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        return None


def build(cache_dir: Path, dirs: Iterable[Path] = YAML_DIRS, lang: str = "") -> None:
    """Read the archive's files into the cache file of lang, unless it is up to date (another process may have just
    written it: one at a time, by a lock in the cache folder). Called by the process load() starts."""

    dirs = list(dirs)
    cache_dir.mkdir(parents=True, exist_ok=True)
    with open(cache_dir / LOCK_NAME, "a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        files = source_files(dirs)
        signature = _signature(files)
        path = cache_dir / cache_name(lang)
        if _read_cache(path, signature) is not None:
            return
        by_package: dict[str, AptApp] = {}
        for part in files:
            try:
                for app in read_file(part):
                    by_package[app.package] = app
            except Exception:  # noqa: BLE001 - one unreadable part must not hide the others
                continue
        keep = _texts_of(lang)
        apps = [_cut(by_package[name], keep) for name in sorted(by_package)]
        _write_cache(path, signature, apps)
        for old in OLD_CACHES:
            try:
                (cache_dir / old).unlink()
            except OSError:
                pass


def _write_cache(path: Path, signature: list[list], apps: list[AptApp]) -> None:
    head = json.dumps({"format": CACHE_FORMAT, "sources": signature}, ensure_ascii=False).encode() + b"\n"
    details = [json.dumps({"package": app.package, **{name: getattr(app, name) for name in DETAIL_FIELDS}},
                          ensure_ascii=False).encode() + b"\n" for app in apps]

    def listed(at: list[int]) -> bytes:
        return json.dumps({"apps": [{**{k: v for k, v in asdict(app).items()
                                        if k not in DETAIL_FIELDS and k not in ("source", "at")}, "at": place}
                                    for app, place in zip(apps, at)]}, ensure_ascii=False).encode() + b"\n"

    # The list says where each details line starts, and its own length moves them: placed again until they stay
    # (the second round has the numbers' real widths; a third only when a number got wider).
    at = [0] * len(apps)
    for _ in range(3):
        start = len(head) + len(listed(at))
        places = []
        for line in details:
            places.append(start)
            start += len(line)
        if places == at:
            break
        at = places
    fd, staging = tempfile.mkstemp(prefix=".apt-apps.", dir=path.parent)
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(head + listed(at) + b"".join(details))
        os.replace(staging, path)
    except OSError:
        try:
            os.unlink(staging)
        except OSError:
            pass


def _build_apart(cache_dir: Path, dirs: list[Path], lang: str) -> bool:
    """build() in a process of its own; False when that process could not run or failed."""

    package_root = str(Path(__file__).resolve().parent.parent)
    env = dict(os.environ)
    env["PYTHONPATH"] = os.pathsep.join(filter(None, [package_root, env.get("PYTHONPATH", "")]))
    command = [sys.executable, "-m", "caramos_app_center.apt_apps", str(cache_dir), lang, *map(str, dirs)]
    try:
        return subprocess.run(command, env=env, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                              stderr=subprocess.DEVNULL, timeout=BUILD_TIMEOUT, check=False).returncode == 0
    except (OSError, subprocess.SubprocessError):
        return False


def load(cache_dir: Path, dirs: Iterable[Path] = YAML_DIRS, lang: str = "") -> list[AptApp]:
    """Every application of the archive, one per package, with the texts of lang only ("" for every language) and
    without the fields an app's page reads with details(); from the cache while apt changed no file."""

    dirs = list(dirs)
    signature = _signature(source_files(dirs))
    if not signature:
        return []
    path = cache_dir / cache_name(lang)
    apps = _read_cache(path, signature)
    if apps is None:
        if not _build_apart(cache_dir, dirs, lang):
            try:
                build(cache_dir, dirs, lang)   # a process could not be started: here, then
            except OSError:
                pass
        apps = _read_cache(path, signature)
    return apps or []


def details(app: AptApp) -> AptApp:
    """The app with its description, screenshots and links, read from its line in the cache file; the app as it was
    when the line cannot be read (the cache was written again meanwhile)."""

    if not app.source or app.at < 0:
        return app
    try:
        with open(app.source, "rb") as handle:
            handle.seek(app.at)
            raw = json.loads(handle.readline())
        if raw.get("package") != app.package:
            return app
        return replace(app, descriptions=dict(raw["descriptions"]), homepage=str(raw["homepage"]),
                       license=str(raw["license"]), developer=str(raw["developer"]),
                       screenshots=tuple(raw["screenshots"]))
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        return app


_WORD = re.compile(r"[a-z0-9]+")


def _starts_words(words: list[str], text: str) -> bool:
    """Every query word starts a word of text: "may ao" finds "máy ảo", not "giao diện"."""

    have = _WORD.findall(text)
    return all(any(word_of.startswith(word) for word_of in have) for word in words)


def matches(apps: Iterable[AptApp], query: str, lang: str, *, skip: frozenset[str] = frozenset(),
            limit: int = MAX_RESULTS) -> list[AptApp]:
    """The apps whose name, package, keywords or summary hold every word of the query, ignoring case and accents;
    names first, and last the apps for the keys that a Vietnamese keyboard may have made the query of (typed_keys.py).
    skip: packages the catalog installs itself."""

    apps = [app for app in apps if app.package not in SNAP_STAND_INS and app.package not in skip]
    found = _answers(apps, query, lang)
    if _WORD.search(fold(query)):
        known = typed_keys.starts(word for app in apps
                                  for word in _WORD.findall(fold(f"{app.name(lang)} {app.text(app.names, 'C')} {app.package}")))
        for keys in typed_keys.queries(query, known):
            found += [app for app in _answers(apps, keys, lang) if app not in found]
    return found[:limit]


def _answers(apps: Iterable[AptApp], query: str, lang: str) -> list[AptApp]:
    words = _WORD.findall(fold(query))
    if not words:
        return []
    ranked = []
    for app in apps:
        name = fold(" ".join({app.name(lang), app.text(app.names, "C")}))
        other = fold(" ".join([app.package, *app.keywords.get("C", []),
                               *app.keywords.get(lang.split("_")[0], [])]))
        summary = fold(" ".join({app.summary(lang), app.text(app.summaries, "C")}))
        if not _starts_words(words, f"{name} {other} {summary}"):
            continue
        whole = " ".join(words)
        if name.startswith(whole):
            rank = 0
        elif _starts_words(words, name):
            rank = 1
        elif _starts_words(words, f"{name} {other}"):
            rank = 2
        else:
            rank = 3
        ranked.append((rank, len(name), app.package, app))
    ranked.sort(key=lambda item: item[:3])
    return [item[3] for item in ranked]


if __name__ == "__main__":
    # python3 -m caramos_app_center.apt_apps CACHE_DIR LANG [DIR...]: what load() runs apart.
    build(Path(sys.argv[1]), [Path(d) for d in sys.argv[3:]] or YAML_DIRS, sys.argv[2])
