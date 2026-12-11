"""Apps of the Ubuntu archive for Find apps: the desktop applications in the archive's AppStream data (DEP-11).

apt downloads, next to the package lists, one `*_dep11_Components-<arch>.yml.gz` file per archive part
(/var/lib/apt/lists, linked from /var/lib/app-info/yaml). Each lists the archive's applications with their names,
summaries and keywords in many languages, their icons and screenshots on the archive's media server (MediaBaseUrl), and
the package that installs them. This is what Linux Mint's Software Manager searches, so GParted, Timeshift or
VirtualBox are found here as there.

Reading the files takes seconds (2400 apps), so the result is kept in the App Center's cache folder and read again only
when apt changed a file. Matching is done on the computer, ignoring case and accents. Packages that only pull in a Snap
on Ubuntu (Firefox, Chromium, Thunderbird) and packages the App Center catalog installs itself are left out.
Without GTK, so the tests can use it.
"""

from __future__ import annotations

import gzip
import html
import json
import os
import re
import tempfile
import unicodedata
from collections.abc import Iterable, Mapping
from dataclasses import asdict, dataclass
from pathlib import Path

YAML_DIRS = (Path("/var/lib/app-info/yaml"), Path("/var/lib/apt/lists"))
YAML_GLOB = "*_dep11_Components-*.yml.gz"
CACHE_NAME = "apt-apps-1.json"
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


def load(cache_dir: Path, dirs: Iterable[Path] = YAML_DIRS) -> list[AptApp]:
    """Every application of the archive, one per package; from the cache while apt changed no file."""

    files = source_files(dirs)
    signature = _signature(files)
    cache = cache_dir / CACHE_NAME
    try:
        saved = json.loads(cache.read_text(encoding="utf-8"))
        if saved.get("sources") == signature:
            return [AptApp(**{**raw, "screenshots": tuple(raw["screenshots"])}) for raw in saved["apps"]]
    except (OSError, ValueError, KeyError, TypeError):
        pass
    by_package: dict[str, AptApp] = {}
    for path in files:
        try:
            for app in read_file(path):
                by_package[app.package] = app
        except Exception:  # noqa: BLE001 - one unreadable part must not hide the others
            continue
    apps = [by_package[name] for name in sorted(by_package)]
    try:
        cache_dir.mkdir(parents=True, exist_ok=True)
        fd, staging = tempfile.mkstemp(prefix=".apt-apps.", dir=cache_dir)
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            json.dump({"sources": signature, "apps": [asdict(app) for app in apps]}, handle, ensure_ascii=False)
        os.replace(staging, cache)
    except OSError:
        pass
    return apps


_WORD = re.compile(r"[a-z0-9]+")


def _starts_words(words: list[str], text: str) -> bool:
    """Every query word starts a word of text: "may ao" finds "máy ảo", not "giao diện"."""

    have = _WORD.findall(text)
    return all(any(word_of.startswith(word) for word_of in have) for word in words)


def matches(apps: Iterable[AptApp], query: str, lang: str, *, skip: frozenset[str] = frozenset(),
            limit: int = MAX_RESULTS) -> list[AptApp]:
    """The apps whose name, package, keywords or summary hold every word of the query, ignoring case and accents;
    names first. skip: packages the catalog installs itself."""

    words = _WORD.findall(fold(query))
    if not words:
        return []
    ranked = []
    for app in apps:
        if app.package in SNAP_STAND_INS or app.package in skip:
            continue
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
    return [item[3] for item in ranked[:limit]]
