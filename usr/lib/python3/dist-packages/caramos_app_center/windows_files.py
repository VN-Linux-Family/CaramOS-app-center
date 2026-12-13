"""Windows installers (.exe, .msi) opened on CaramOS: what they are, and what to use instead.

Double-clicking a Windows installer opens the App Center (caramos-app-center-windows.desktop). It reads the name the
installer carries in its version information, without running anything, and looks it up in the list of Linux
alternatives that the VNLF app site keeps with its community (GET /api/alternatives/export, cached for a day, with a copy
in the package for computers without a network). Apps the App Center installs itself are offered on their own cards: it
installs them its own way (Zalo, Chrome, WPS...).

When the site knows nothing about the installer, the user can ask the community: POST /api/installers/report sends the
file name and the names written inside the file, and an optional sentence about what it is for. Nothing is sent unless
the user presses the button, or ticked "always send" (off by default), which also reports installers that were found so
that the site's history shows what people open.

The name rules are a copy of the site's backend/src/lib/names.ts; tests/test_windows_files.py keeps its cases.
Without GTK, so the tests can use it.
"""

from __future__ import annotations

import json
import os
import re
import struct
import tempfile
import time
import unicodedata
import urllib.error
import urllib.request
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass, field
from pathlib import Path

from .links import is_flathub_id

API = "https://apps-api.vietnamlinuxfamily.net/api"
SITE = "https://apps.vietnamlinuxfamily.net"
EXPORT_URL = f"{API}/alternatives/export"
REPORT_URL = f"{API}/installers/report"
TIMEOUT = 20
MAX_EXPORT_BYTES = 8 * 1024 * 1024
MAX_ANSWER_BYTES = 64 * 1024
CACHE_SECONDS = 24 * 60 * 60
EXPORT_FORMAT = 1

INSTALLER_SUFFIXES = (".exe", ".msi", ".msix", ".msixbundle", ".appx", ".appxbundle")

# --- Names (a copy of the site's names.ts) -------------------------------------------------------------------------

_D_LETTERS = {chr(0x111): "d", chr(0x110): "d"}  # đ Đ
_KEY_DROP = re.compile(r"[^a-z0-9+#]")
INSTALLER_WORDS = re.compile(r"64-bit|32-bit|64bit|32bit|x86_64|x64|x86|win64|win32|amd64|arm64|setup|installer|install|"
                             r"full|portable")
INSTALLER_EXT = re.compile(r"\.(exe|msi|msix|msixbundle|appx|appxbundle)$", re.IGNORECASE)
VERSION_TOKEN = re.compile(r"^v?\d")
MAX_TOKENS = 8


def _fold_accents(text: str) -> str:
    decomposed = unicodedata.normalize("NFKD", text)
    kept = "".join(char for char in decomposed if not 0x300 <= ord(char) <= 0x36F)
    return "".join(_D_LETTERS.get(char, char) for char in kept)


def name_key(text: str) -> str:
    """"Microsoft Office" -> "microsoftoffice", "Notepad++" -> "notepad++", "Cốc Cốc" -> "coccoc"."""

    return _KEY_DROP.sub("", _fold_accents(text).lower())


def _tokens(text: str) -> list[str]:
    """Words of a name, with letters and digits apart: "idman642build25" -> idman 642 build 25."""

    cleaned = _fold_accents(text).lower()
    cleaned = re.sub(r"\(.*?\)|\[.*?\]", " ", cleaned)
    cleaned = INSTALLER_WORDS.sub(" ", cleaned)
    cleaned = re.sub(r"([a-z+#])(\d)", r"\1 \2", cleaned)
    cleaned = re.sub(r"(\d)([a-z])", r"\1 \2", cleaned)
    return [word for word in re.split(r"[^a-z0-9+#]+", cleaned) if word][:MAX_TOKENS]


def _unique(items: Iterable[str]) -> list[str]:
    return list(dict.fromkeys(items))


def lookup_keys(text: str) -> list[str]:
    """Keys for one installer name, most specific first: "ZaloSetup-24.9.1.exe" -> zalo2491, zalo249, zalo24, zalo."""

    words = _tokens(INSTALLER_EXT.sub("", text))
    keys = ["".join(words[:count]) for count in range(len(words), 0, -1)]
    return [key for key in _unique(keys) if len(key) >= 2]


def installer_keys(file_name: str, product_name: str | None = None) -> list[str]:
    """The product name's keys first (from the file's version information), then the file name's."""

    keys = lookup_keys(product_name) if product_name else []
    return _unique(keys + lookup_keys(file_name))


def group_key(text: str) -> str:
    """The words before the first version number: "ZaloSetup-24.9.1.exe" -> "zalo"."""

    kept: list[str] = []
    for word in _tokens(INSTALLER_EXT.sub("", text)):
        if kept and VERSION_TOKEN.match(word):
            break
        kept.append(word)
    return "".join(kept)


def is_installer_name(name: str) -> bool:
    return name.lower().endswith(INSTALLER_SUFFIXES)


# --- What is inside the file ---------------------------------------------------------------------------------------

MAX_VERSION_BYTES = 64 * 1024
MAX_DIRECTORY_ENTRIES = 64
RT_VERSION = 16


class _Reader:
    """Bounded reads from a file: every offset is checked, nothing is read past the file or a size limit."""

    def __init__(self, handle, size: int) -> None:
        self.handle = handle
        self.size = size

    def read(self, offset: int, length: int) -> bytes:
        if offset < 0 or length < 0 or offset + length > self.size:
            raise ValueError("outside the file")
        self.handle.seek(offset)
        data = self.handle.read(length)
        if len(data) != length:
            raise ValueError("short read")
        return data

    def unpack(self, fmt: str, offset: int) -> tuple:
        return struct.unpack(fmt, self.read(offset, struct.calcsize(fmt)))


def _version_resource(reader: _Reader) -> bytes | None:
    """The VS_VERSIONINFO data of a PE file (an .exe), or None."""

    if reader.read(0, 2) != b"MZ":
        return None
    (pe_offset,) = reader.unpack("<I", 0x3C)
    if reader.read(pe_offset, 4) != b"PE\0\0":
        return None
    _machine, sections, _stamp, _symbols, _count, optional_size, _flags = reader.unpack("<HHIIIHH", pe_offset + 4)
    optional = pe_offset + 24
    (magic,) = reader.unpack("<H", optional)
    if magic == 0x10B:
        directories, count_at = optional + 96, optional + 92
    elif magic == 0x20B:
        directories, count_at = optional + 112, optional + 108
    else:
        return None
    (count,) = reader.unpack("<I", count_at)
    if count <= 2:
        return None
    resource_rva, _resource_size = reader.unpack("<II", directories + 2 * 8)
    if not resource_rva:
        return None

    table = optional + optional_size
    section_list = []
    for index in range(min(sections, 96)):
        header = reader.read(table + index * 40, 40)
        virtual_size, virtual_address, raw_size, raw_pointer = struct.unpack("<IIII", header[8:24])
        section_list.append((virtual_address, max(virtual_size, raw_size), raw_pointer, raw_size))

    def file_offset(rva: int) -> int:
        for virtual_address, span, raw_pointer, raw_size in section_list:
            if virtual_address <= rva < virtual_address + span and rva - virtual_address < raw_size:
                return raw_pointer + rva - virtual_address
        raise ValueError("address outside the sections")

    base = file_offset(resource_rva)

    def entries(directory: int) -> list[tuple[int, int]]:
        named, numbered = reader.unpack("<HH", base + directory + 12)
        found = []
        for index in range(min(named + numbered, MAX_DIRECTORY_ENTRIES)):
            name, target = reader.unpack("<II", base + directory + 16 + index * 8)
            found.append((name, target))
        return found

    # Type 16 (version) -> its first name -> its first language -> the data.
    level = [target for name, target in entries(0) if not name & 0x80000000 and name == RT_VERSION]
    for _depth in range(2):
        if not level or not level[0] & 0x80000000:
            return None
        listed = entries(level[0] & 0x7FFFFFFF)
        level = [target for _name, target in listed]
    if not level or level[0] & 0x80000000:
        return None
    data_rva, data_size, _codepage, _reserved = reader.unpack("<IIII", base + level[0])
    if not 0 < data_size <= MAX_VERSION_BYTES:
        return None
    return reader.read(file_offset(data_rva), data_size)


def _align(value: int) -> int:
    return (value + 3) & ~3


def _utf16_until_nul(data: bytes, start: int, end: int) -> tuple[str, int]:
    """The UTF-16 text from start up to its NUL (or end), and the offset after the NUL."""

    position = start
    while position + 1 < end and data[position:position + 2] != b"\0\0":
        position += 2
    return data[start:position].decode("utf-16-le", "replace"), position + 2


def _version_strings(data: bytes) -> dict[str, str]:
    """The StringFileInfo strings of a VS_VERSIONINFO block: ProductName, CompanyName, FileDescription..."""

    found: dict[str, str] = {}

    def block(offset: int, end: int, depth: int) -> int:
        if offset + 6 > end:
            raise ValueError("block too short")
        length, value_length, kind = struct.unpack_from("<HHH", data, offset)
        if length < 6 or offset + length > end:
            raise ValueError("bad block length")
        stop = offset + length
        key, position = _utf16_until_nul(data, offset + 6, stop)
        position = _align(position)
        if depth == 3:
            # A String: its value runs to the end of the block (wValueLength is not reliable across tools).
            value, _after = _utf16_until_nul(data, position, stop)
            if key and key not in found:
                found[key] = value
            return stop
        if depth == 0:
            position = _align(position + value_length)  # VS_FIXEDFILEINFO
        elif kind == 1 and value_length:
            position = _align(position + value_length * 2)
        if depth == 1 and key != "StringFileInfo":
            return stop  # VarFileInfo
        while position + 6 <= stop and depth < 3:
            if struct.unpack_from("<H", data, position)[0] == 0:
                break  # padding some tools leave at the end
            position = _align(block(position, stop, depth + 1))
        return stop

    block(0, len(data), 0)
    return found


def _clean(text: str | None, limit: int = 120) -> str:
    if not text:
        return ""
    text = " ".join(text.split())  # tabs and line breaks become spaces first
    text = "".join(char for char in text if char.isprintable())[:limit]
    return text if any(char.isalnum() for char in text) else ""


@dataclass(frozen=True)
class WindowsFile:
    path: str
    file_name: str
    product_name: str = ""
    vendor: str = ""
    description: str = ""

    @property
    def keys(self) -> list[str]:
        keys = installer_keys(self.file_name, self.product_name or None)
        if not keys and self.description:
            keys = lookup_keys(self.description)
        return keys

    @property
    def title(self) -> str:
        """The name to show: the product name the file gives, or its file name."""

        return self.product_name or self.description or self.file_name


def inspect_file(path: str | os.PathLike) -> WindowsFile:
    """What the file says about itself. Only reads it; anything unexpected gives just the file name."""

    path = os.fspath(path)
    name = os.path.basename(path)
    strings: dict[str, str] = {}
    try:
        with open(path, "rb") as handle:
            size = os.fstat(handle.fileno()).st_size
            data = _version_resource(_Reader(handle, size))
        if data:
            strings = _version_strings(data)
    except (OSError, ValueError, struct.error, UnicodeError):
        strings = {}
    product = _clean(strings.get("ProductName"))
    description = _clean(strings.get("FileDescription"))
    return WindowsFile(path=path, file_name=name, product_name=product, vendor=_clean(strings.get("CompanyName")),
                       description=description)


# --- The site's list of alternatives -------------------------------------------------------------------------------

@dataclass(frozen=True)
class Alternative:
    slug: str
    name: str
    flatpak_id: str
    same: bool


@dataclass(frozen=True)
class Software:
    slug: str
    name: str
    alternatives: tuple[Alternative, ...] = ()

    @property
    def url(self) -> str:
        return f"{SITE}/alternatives/{self.slug}"


@dataclass
class Alternatives:
    software: dict[str, Software] = field(default_factory=dict)
    keys: dict[str, str] = field(default_factory=dict)  # name key -> software slug
    generated_at: str = ""

    def find(self, windows_file: WindowsFile) -> Software | None:
        for key in windows_file.keys:
            slug = self.keys.get(key)
            if slug:
                return self.software[slug]
        return None


class ExportError(ValueError):
    """The list is not in a form this App Center reads."""


SLUG_RE = re.compile(r"^[a-z0-9][a-z0-9-]{0,79}$")
KEY_RE = re.compile(r"^[a-z0-9+#]{2,80}$")


def _text(value: object, limit: int = 120) -> str:
    return " ".join(value.split())[:limit] if isinstance(value, str) else ""


def parse_export(data: object) -> Alternatives:
    if not isinstance(data, Mapping) or data.get("format") != EXPORT_FORMAT \
            or not isinstance(data.get("software"), list):
        raise ExportError("not format 1")
    result = Alternatives(generated_at=_text(data.get("generated_at"), 40))
    for item in data["software"]:
        if not isinstance(item, Mapping):
            continue
        slug, name = item.get("slug"), _text(item.get("name"))
        if not isinstance(slug, str) or not SLUG_RE.fullmatch(slug) or not name or slug in result.software:
            continue
        alternatives = []
        for alt in item.get("alternatives") or []:
            if not isinstance(alt, Mapping):
                continue
            flatpak_id = alt.get("flatpak_id")
            alternatives.append(Alternative(slug=_text(alt.get("slug"), 255), name=_text(alt.get("name")),
                                            flatpak_id=flatpak_id if is_flathub_id(flatpak_id) else "",
                                            same=alt.get("is_same") is True))
        result.software[slug] = Software(slug=slug, name=name, alternatives=tuple(alternatives[:10]))
        for key in item.get("keys") or []:
            if isinstance(key, str) and KEY_RE.fullmatch(key):
                result.keys.setdefault(key, slug)
    if not result.software:
        raise ExportError("empty list")
    return result


def _get(url: str, limit: int) -> bytes:
    request = urllib.request.Request(url, headers={"Accept": "application/json", "User-Agent": "caramos-app-center"})
    with urllib.request.urlopen(request, timeout=TIMEOUT) as response:
        data = response.read(limit + 1)
    if len(data) > limit:
        raise ExportError("answer too large")
    return data


def cache_dir(environ: Mapping[str, str] | None = None) -> Path:
    env = os.environ if environ is None else environ
    base = env.get("XDG_CACHE_HOME") or str(Path(env.get("HOME", "~")).expanduser() / ".cache")
    return Path(base) / "caramos-app-center"


def load_alternatives(bundled: Path, cache: Path | None = None, fetch: Callable[[str, int], bytes] = _get,
                      now: Callable[[], float] = time.time) -> Alternatives:
    """The site's list: a cached copy younger than a day, else a fresh one (kept in the cache), else any cached copy,
    else the copy in the package. Raises ExportError only when none of them can be read."""

    cache_file = (cache or cache_dir()) / "alternatives.json"

    def read(path: Path) -> Alternatives | None:
        try:
            return parse_export(json.loads(path.read_bytes()))
        except (OSError, ValueError):
            return None

    cached = None
    try:
        fresh = now() - cache_file.stat().st_mtime < CACHE_SECONDS
    except OSError:
        fresh = False
    if fresh:
        cached = read(cache_file)
        if cached is not None:
            return cached
    try:
        raw = fetch(EXPORT_URL, MAX_EXPORT_BYTES)
        result = parse_export(json.loads(raw))
    except (OSError, ValueError, urllib.error.URLError):
        result = None
    if result is not None:
        try:
            cache_file.parent.mkdir(parents=True, exist_ok=True)
            with tempfile.NamedTemporaryFile("wb", dir=cache_file.parent, delete=False) as temporary:
                temporary.write(raw)
            os.replace(temporary.name, cache_file)
        except OSError:
            pass
        return result
    for candidate in (cached, read(cache_file), read(bundled)):
        if candidate is not None:
            return candidate
    raise ExportError("no list of alternatives")


# --- What the App Center offers for a program ----------------------------------------------------------------------

# Windows programs whose own Linux version, or best stand-in, the App Center installs itself although the site lists no
# Flathub app for it: Zalo (the site has no Linux alternative), Cốc Cốc (the App Center installs Cốc Cốc for Linux).
CATALOG_FOR_SOFTWARE = {
    "zalo": ("zalo-full",),
    "coc-coc": ("coccoc",),
}
# Catalog apps that do the program's job without being its Linux version: its Windows app through Wine, a community build.
STAND_IN_SOURCES = ("wine", "community")
# Vietnamese typing tools: CaramOS already types Vietnamese with Lotus (Fcitx5), so there is nothing to install.
VIETNAMESE_INPUT = frozenset({"unikey", "evkey", "openkey", "vietkey", "gotiengviet"})


@dataclass(frozen=True)
class Suggestion:
    """catalog_id: an app the App Center offers on its own card; flatpak_id: any other Flathub app; same: it is the
    same program for Linux."""

    name: str
    catalog_id: str = ""
    flatpak_id: str = ""
    same: bool = False


def suggestions(software: Software, catalog_flatpaks: Mapping[str, str],
                catalog_ids: Iterable[str] | Mapping[str, object]) -> list[Suggestion]:
    """The program's own Linux version in the App Center first, then the App Center's other apps (in the site's order),
    then other Flathub apps; one entry per app.

    The own version: CATALOG_FOR_SOFTWARE, or the catalog app with the site's slug as its id (line, teamviewer,
    notion...: the site lists only other programs for them, so LineInst.exe offered Telegram and Signal before the
    App Center's own LINE). catalog_flatpaks: Flathub id -> catalog app id, for the apps the catalog installs (by
    Flatpak or its own way); the site may write a Flathub id in other case (org.mozilla.thunderbird). catalog_ids: the
    catalog's ids, or its apps by id (catalog.apps), which also tell a stand-in (STAND_IN_SOURCES)."""

    known = set(catalog_ids)
    by_flatpak = {flatpak_id.lower(): catalog_id for flatpak_id, catalog_id in catalog_flatpaks.items()}
    result: list[Suggestion] = []
    seen: set[str] = set()
    apps = catalog_ids if isinstance(catalog_ids, Mapping) else {}
    for catalog_id in CATALOG_FOR_SOFTWARE.get(software.slug, ()):
        if catalog_id in known and catalog_id not in seen:
            result.append(Suggestion(name="", catalog_id=catalog_id, same=True))
            seen.add(catalog_id)
    if software.slug in known and software.slug not in seen:
        # LINE's Windows app through Wine, a community OneDrive client: first, but not "made for Linux".
        stand_in = getattr(apps.get(software.slug), "source", "") in STAND_IN_SOURCES
        result.append(Suggestion(name="", catalog_id=software.slug, same=not stand_in))
        seen.add(software.slug)
    others: list[Suggestion] = []
    for alt in software.alternatives:
        if not alt.flatpak_id:
            continue
        catalog_id = by_flatpak.get(alt.flatpak_id.lower(), "")
        if catalog_id:
            if catalog_id not in seen:
                result.append(Suggestion(name=alt.name, catalog_id=catalog_id, flatpak_id=alt.flatpak_id,
                                         same=alt.same))
                seen.add(catalog_id)
        elif alt.flatpak_id not in seen:
            others.append(Suggestion(name=alt.name, flatpak_id=alt.flatpak_id, same=alt.same))
            seen.add(alt.flatpak_id)
    return result + others


def catalog_flatpak_ids(catalog) -> dict[str, str]:
    """Flathub id -> catalog app id, for the apps the catalog installs from Flathub or its own way (flathub_alias)."""

    return {app.flatpak_id or app.flathub_alias: app.id for app in catalog.apps.values()
            if app.flatpak_id or app.flathub_alias}


def types_vietnamese(software: Software | None) -> bool:
    return software is not None and software.slug in VIETNAMESE_INPUT



@dataclass(frozen=True)
class Look:
    """What the App Center knows about a Windows file: installer is False for any other Windows file (.dll, .scr...),
    which is not something to install; software is None when the site's list does not know the program."""

    windows_file: WindowsFile
    installer: bool
    software: Software | None = None
    suggestions: tuple[Suggestion, ...] = ()

    @property
    def vietnamese_input(self) -> bool:
        return types_vietnamese(self.software)


def look_at(windows_file: WindowsFile, alternatives: Alternatives | None, catalog_flatpaks: Mapping[str, str],
            catalog_ids: Iterable[str]) -> Look:
    if not is_installer_name(windows_file.file_name):
        return Look(windows_file, installer=False)
    software = alternatives.find(windows_file) if alternatives is not None else None
    if software is None:
        return Look(windows_file, installer=True)
    return Look(windows_file, installer=True, software=software,
                suggestions=tuple(suggestions(software, catalog_flatpaks, catalog_ids)))

# --- Asking the community ------------------------------------------------------------------------------------------

class ReportError(Exception):
    """kind: "network" (no answer), "rate-limited" (too many reports today) or "refused" (the site said no)."""

    def __init__(self, kind: str, message: str = "") -> None:
        super().__init__(message or kind)
        self.kind = kind


@dataclass(frozen=True)
class ReportAnswer:
    """matched: the site knows the program (its page); otherwise request: the community help page for it."""

    url: str
    matched: bool
    status: str = ""


def report_body(kind: str, windows_file: WindowsFile, software: Software | None = None, use: str = "") -> dict:
    """Exactly what is sent: the kind of report, the file name (no folder), the names written inside the file, the
    program the computer matched, and the user's own sentence."""

    if kind not in ("asked", "opened"):
        raise ValueError(kind)
    body = {"kind": kind, "file_name": windows_file.file_name[:260]}
    if windows_file.product_name:
        body["product_name"] = windows_file.product_name[:200]
    if windows_file.vendor:
        body["vendor"] = windows_file.vendor[:200]
    if software is not None:
        body["software"] = software.slug
    use = " ".join(use.split())[:400]
    if use:
        body["use"] = use
    return body


def _post(url: str, body: dict) -> object:
    request = urllib.request.Request(url, data=json.dumps(body).encode(), method="POST",
                                     headers={"Content-Type": "application/json", "Accept": "application/json",
                                              "User-Agent": "caramos-app-center"})
    try:
        with urllib.request.urlopen(request, timeout=TIMEOUT) as response:
            data = response.read(MAX_ANSWER_BYTES + 1)
    except urllib.error.HTTPError as exc:
        raise ReportError("rate-limited" if exc.code == 429 else "refused", f"HTTP {exc.code}") from exc
    except (urllib.error.URLError, OSError) as exc:
        raise ReportError("network", str(exc)) from exc
    try:
        return json.loads(data[:MAX_ANSWER_BYTES])
    except ValueError as exc:
        raise ReportError("refused", "not JSON") from exc


def _site_url(value: object) -> str:
    return value if isinstance(value, str) and value.startswith(SITE + "/") and len(value) < 300 else ""


def send_report(kind: str, windows_file: WindowsFile, software: Software | None = None, use: str = "",
                post: Callable[[str, dict], object] = _post) -> ReportAnswer:
    answer = post(REPORT_URL, report_body(kind, windows_file, software, use))
    if isinstance(answer, Mapping):
        matched, request = answer.get("matched"), answer.get("request")
        if isinstance(matched, Mapping) and _site_url(matched.get("url")):
            return ReportAnswer(url=matched["url"], matched=True)
        if isinstance(request, Mapping) and _site_url(request.get("url")):
            return ReportAnswer(url=request["url"], matched=False, status=_text(request.get("status"), 20))
    raise ReportError("refused", "unexpected answer")


# --- The user's choice ---------------------------------------------------------------------------------------------

def settings_file(environ: Mapping[str, str] | None = None) -> Path:
    env = os.environ if environ is None else environ
    base = env.get("XDG_CONFIG_HOME") or str(Path(env.get("HOME", "~")).expanduser() / ".config")
    return Path(base) / "caramos-app-center" / "windows-files.json"


def always_send(path: Path | None = None) -> bool:
    try:
        data = json.loads((path or settings_file()).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return False
    return isinstance(data, Mapping) and data.get("always_send") is True


def set_always_send(value: bool, path: Path | None = None) -> None:
    target = path or settings_file()
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(json.dumps({"always_send": bool(value)}) + "\n", encoding="utf-8")
