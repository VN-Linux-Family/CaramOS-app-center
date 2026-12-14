"""Installer files a person downloaded and double-clicked: a Debian package (.deb) or an AppImage
(caramos-app-center-file.desktop, ui/filepage.py).

What the App Center shows about such a file is read from the file without running any of it:
    .deb        dpkg-deb reads its control fields; its files are read as a tar stream for the menu entry, the icon, and
                whether it adds a software source of its own (a file in /etc/apt/sources.list.d, a daily cron job, or a
                maintainer script that writes one, as Google Chrome's does). apt-get -s says what else it would
                install.
    AppImage    the ELF runtime is only measured, never run: the squashfs image that follows it is read with
                unsquashfs (-lls, -cat) for its .desktop file, its icon and whether it is an Electron app.

The helper installs from its own root-owned copy of the file, checked against the sha256 the page showed
(local_install.py), so what is installed is exactly what the person saw. Without GTK, so the tests and the helper use it.
"""

from __future__ import annotations

import configparser
import hashlib
import io
import os
import re
import struct
import subprocess
import tarfile
import unicodedata
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass, field
from pathlib import Path

DEB_MAGIC = b"!<arch>\ndebian-binary"
ELF_MAGIC = b"\x7fELF"
SQUASHFS_MAGIC = b"hsqs"
APPIMAGE_MIN_BYTES = 1024 * 1024
MAX_FILE_BYTES = 8 * 1024 * 1024 * 1024
MAX_ICON_BYTES = 1024 * 1024
MAX_DESKTOP_BYTES = 64 * 1024
MAX_ICON_CANDIDATES = 400
MAX_SCRIPT_BYTES = 512 * 1024
READ_TIMEOUT = 120
SIMULATE_TIMEOUT = 180
# The names a deb's files may carry that add a software source to apt: a sources file, or the daily job Google's and
# Microsoft's packages install to write one (and their key) again.
SOURCE_PATHS = ("etc/apt/sources.list.d/", "etc/cron.daily/")
SOURCE_SCRIPT_WORDS = (b"sources.list.d", b"/etc/apt/sources.list", b"add-apt-repository", b"apt-add-repository")
MAINTAINER_SCRIPTS = ("preinst", "postinst")
# What the App Center calls the files it installs from an AppImage: /opt/caramos-apps/file-<name> (recipes use their
# catalog id there, and no catalog id starts with "file-", tests/test_local_files.py).
FILE_ID_PREFIX = "file-"
FILE_ID_RE = re.compile(r"^file-[a-z0-9][a-z0-9-]{0,40}$")
SHA256_RE = re.compile(r"^[0-9a-f]{64}$")
_EMAIL = re.compile(r"\s*<[^>]*>\s*")
_VERSION_IN_NAME = re.compile(r"[-_ ]v?(\d+(?:\.\d+)+(?:[-+~]\d[0-9A-Za-z.]*)?)(?=[-_.]|$)")
_PLAIN_VERSION = re.compile(r"^v?\d+(\.\d+)+")
# Exec arguments of an AppImage's own .desktop file that the menu entry keeps: field codes and plain options
# (Electron apps ship --no-sandbox). Anything else is dropped.
_EXEC_ARG = re.compile(r"^(%[fFuU]|--?[A-Za-z0-9][A-Za-z0-9-]{0,40}(=[A-Za-z0-9._,:-]{0,60})?)$")
_DESKTOP_TEXT = re.compile(r"^[^\x00-\x1f;\\]{1,120}$")
_WM_CLASS = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._ -]{0,80}$")
_CATEGORY = re.compile(r"^[A-Za-z][A-Za-z0-9-]{0,40}$")
_ICON_SIZE = re.compile(r"/(\d+)x\d+/")

Runner = Callable[[list[str]], "tuple[int, bytes]"]


class FileError(Exception):
    """The file cannot be read as what it says it is. kind: "missing", "broken" or "unknown"."""

    def __init__(self, kind: str, message: str) -> None:
        super().__init__(message)
        self.kind = kind


def run_command(args: list[str], timeout: int = READ_TIMEOUT) -> tuple[int, bytes]:
    """stdout of a command (C locale, no input); -1 when it could not run or took too long."""

    env = {"PATH": "/usr/sbin:/usr/bin:/sbin:/bin", "LANG": "C.UTF-8", "LC_ALL": "C.UTF-8"}
    try:
        done = subprocess.run(args, check=False, capture_output=True, env=env, stdin=subprocess.DEVNULL, timeout=timeout)
    except (OSError, subprocess.TimeoutExpired):
        return -1, b""
    return done.returncode, done.stdout


# --- Which kind of file ------------------------------------------------------------------------------------------

def kind_of(path: str | os.PathLike) -> str:
    """"deb", "appimage" or "" by the file's first bytes (the name may lie: a browser saves "file(1).deb")."""

    try:
        with open(path, "rb") as handle:
            head = handle.read(24)
    except OSError:
        return ""
    if head.startswith(DEB_MAGIC):
        return "deb"
    if head[:4] == ELF_MAGIC and head[8:10] == b"AI" and head[10:11] in (b"\x01", b"\x02"):
        return "appimage"
    return ""


def sha256_of(path: str | os.PathLike) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as handle:
        for block in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def display_name_of(maintainer: str) -> str:
    """"Google Inc. <linux-packages-keymaster@google.com>" as "Google Inc."."""

    return _EMAIL.sub(" ", maintainer).strip().strip(",") or maintainer.strip()


def version_from_file_name(name: str) -> str:
    """tabby-1.0.238-linux-x64.AppImage gives 1.0.238; "" when the name has none."""

    stem = re.sub(r"\.(appimage|deb)$", "", name, flags=re.IGNORECASE)
    match = _VERSION_IN_NAME.search(stem)
    return match.group(1) if match else ""


def slug_of(*names: str) -> str:
    """A name for /opt/caramos-apps/file-<slug>: the first of names that has letters or digits, in lower case ASCII."""

    for name in names:
        folded = unicodedata.normalize("NFKD", name.replace("đ", "d").replace("Đ", "D"))
        ascii_name = "".join(char for char in folded if ord(char) < 128).lower()
        slug = re.sub(r"[^a-z0-9]+", "-", ascii_name).strip("-")[:40].strip("-")
        if slug:
            return slug
    return "app"


def name_key(name: str) -> str:
    """Letters and digits only, lower case, without accents: "draw.io" and "Draw IO" are the same app."""

    folded = unicodedata.normalize("NFKD", name.casefold().replace("đ", "d"))
    return "".join(char for char in folded if char.isalnum() and ord(char) < 128)


# --- .desktop files ----------------------------------------------------------------------------------------------

@dataclass(frozen=True)
class DesktopInfo:
    name: str = ""
    name_vi: str = ""
    comment: str = ""
    comment_vi: str = ""
    icon: str = ""
    exec_args: tuple[str, ...] = ()
    categories: tuple[str, ...] = ()
    wm_class: str = ""
    version: str = ""
    no_display: bool = False


def _clean_text(value: str) -> str:
    value = " ".join(value.split())
    return value if _DESKTOP_TEXT.fullmatch(value) else ""


def parse_desktop(data: bytes) -> DesktopInfo:
    """The parts of a .desktop file the App Center uses, cleaned: nothing that could break a menu entry written from
    it (no line break, no ;, no backslash)."""

    parser = configparser.ConfigParser(interpolation=None, strict=False, delimiters=("=",), comment_prefixes=("#",))
    parser.optionxform = str  # keys are case-sensitive: Name[vi]
    try:
        parser.read_string(data[:MAX_DESKTOP_BYTES].decode("utf-8", errors="replace"))
        entry = parser["Desktop Entry"]
    except (configparser.Error, KeyError):
        return DesktopInfo()
    words = entry.get("Exec", "").split()
    args: list[str] = []
    for word in words[1:]:   # up to the first word that is not a plain option or a field code
        if not _EXEC_ARG.fullmatch(word):
            break
        args.append(word)
    categories = tuple(c for c in entry.get("Categories", "").split(";") if _CATEGORY.fullmatch(c))
    wm_class = entry.get("StartupWMClass", "").strip()
    icon = entry.get("Icon", "").strip()
    return DesktopInfo(name=_clean_text(entry.get("Name", "")), name_vi=_clean_text(entry.get("Name[vi]", "")),
                       comment=_clean_text(entry.get("Comment", "")),
                       comment_vi=_clean_text(entry.get("Comment[vi]", "")),
                       icon=icon if re.fullmatch(r"[A-Za-z0-9._/-]{1,200}", icon) else "",
                       exec_args=tuple(args), categories=categories[:6],
                       wm_class=wm_class if _WM_CLASS.fullmatch(wm_class) else "",
                       version=_clean_text(entry.get("X-AppImage-Version", ""))[:40],
                       no_display=entry.get("NoDisplay", "").strip().lower() == "true")


def icon_kind(data: bytes) -> str:
    """"png" or "svg" when data is a picture of that kind, else ""."""

    if data.startswith(b"\x89PNG\r\n\x1a\n"):
        return "png"
    head = data[:512].lstrip().lower()
    if head.startswith(b"<svg") or (head.startswith(b"<?xml") and b"<svg" in data[:4096].lower()):
        return "svg"
    return ""


def _icon_rank(path: str) -> tuple[int, int]:
    """Prefer a picture of about 128 to 256 pixels, then SVG, then the biggest one."""

    if path.endswith(".svg"):
        return (1, 0)
    match = _ICON_SIZE.search(path)
    size = int(match.group(1)) if match else 64
    return (2 if 128 <= size <= 256 else 0, size if size <= 512 else 0)


def pick_icon(icon: str, candidates: Iterable[str]) -> str:
    """The path among candidates that is the picture of the .desktop file's Icon= (a name of the theme, or a path)."""

    if not icon:
        return ""
    name = icon.rsplit("/", 1)[-1]
    stem = re.sub(r"\.(png|svg|xpm)$", "", name)
    found = [path for path in candidates
             if path.rsplit("/", 1)[-1] in (f"{stem}.png", f"{stem}.svg") or path.lstrip("./") == icon.lstrip("/")]
    return max(found, key=_icon_rank, default="")


# --- .deb --------------------------------------------------------------------------------------------------------

@dataclass(frozen=True)
class DebFile:
    path: str
    file_name: str
    size: int
    sha256: str
    package: str
    version: str
    architecture: str
    maker: str = ""
    homepage: str = ""
    summary: str = ""
    description: str = ""
    installed_kb: int = 0
    name: str = ""            # the name its menu entry gives the app, else ""
    comment: str = ""
    icon_data: bytes = field(default=b"", repr=False)
    icon_type: str = ""       # "png" or "svg"
    adds_source: bool = False
    has_launcher: bool = False
    launchers: tuple[str, ...] = ()   # its menu entries, as desktop ids ("google-chrome.desktop")

    @property
    def title(self) -> str:
        return self.name or self.package


def parse_control(text: str) -> dict[str, str]:
    """dpkg-deb --field's output: Field: value, with continuation lines (" ." an empty line) joined by newlines."""

    fields: dict[str, str] = {}
    key = ""
    for line in text.splitlines():
        if line[:1] in (" ", "\t") and key:
            part = line.strip()
            fields[key] += "\n" + ("" if part == "." else part)
        elif ":" in line:
            key, _colon, value = line.partition(":")
            key = key.strip()
            fields[key] = value.strip()
    return fields


def _description(raw: str) -> tuple[str, str]:
    first, _newline, rest = raw.partition("\n")
    long_text = "\n".join(line for line in rest.splitlines()).strip()
    if long_text in ("(none)", "none"):
        long_text = ""
    summary = first.strip()
    return ("" if summary in ("(none)", "none") else summary), long_text


def scripts_add_source(control_tar: bytes) -> bool:
    """Whether a maintainer script of the package writes a software source of its own."""

    try:
        with tarfile.open(fileobj=io.BytesIO(control_tar), mode="r:*") as tar:
            for member in tar:
                if member.isfile() and member.name.lstrip("./") in MAINTAINER_SCRIPTS:
                    handle = tar.extractfile(member)
                    data = handle.read(MAX_SCRIPT_BYTES) if handle is not None else b""
                    if any(word in data for word in SOURCE_SCRIPT_WORDS):
                        return True
    except (tarfile.TarError, OSError, EOFError):
        return False
    return False


@dataclass
class _DataScan:
    desktops: list[bytes] = field(default_factory=list)
    desktop_ids: list[str] = field(default_factory=list)
    icons: dict[str, bytes] = field(default_factory=dict)
    adds_source: bool = False


def scan_data(stream, limit_icons: int = MAX_ICON_CANDIDATES) -> _DataScan:
    """One pass over the package's files (a tar stream): its menu entries, the pictures an entry may name, and the
    files that add a software source."""

    found = _DataScan()
    try:
        with tarfile.open(fileobj=stream, mode="r|*") as tar:
            for member in tar:
                name = member.name.lstrip("./")
                if any(name.startswith(prefix) and name != prefix.rstrip("/") for prefix in SOURCE_PATHS) \
                        and not member.isdir():
                    found.adds_source = True
                if not member.isfile() or member.size > MAX_ICON_BYTES:
                    continue
                if name.startswith("usr/share/applications/") and name.endswith(".desktop"):
                    handle = tar.extractfile(member)
                    if handle is not None:
                        found.desktops.append(handle.read(MAX_DESKTOP_BYTES))
                        found.desktop_ids.append(name.removeprefix("usr/share/applications/").replace("/", "-"))
                elif name.startswith(("usr/share/icons/", "usr/share/pixmaps/", "opt/")) \
                        and name.endswith((".png", ".svg")) and len(found.icons) < limit_icons:
                    handle = tar.extractfile(member)
                    if handle is not None:
                        found.icons[name] = handle.read(MAX_ICON_BYTES)
    except (tarfile.TarError, OSError, EOFError):
        pass
    return found


def no_data(_path: str) -> _DataScan:
    """read_deb without reading the package's files (the helper needs only the control fields)."""

    return _DataScan()


def _stream_data(path: str) -> _DataScan:
    try:
        process = subprocess.Popen(["dpkg-deb", "--fsys-tarfile", path], stdout=subprocess.PIPE,
                                   stderr=subprocess.DEVNULL, stdin=subprocess.DEVNULL)
    except OSError:
        return _DataScan()
    try:
        assert process.stdout is not None
        return scan_data(process.stdout)
    finally:
        if process.stdout is not None:
            process.stdout.close()
        process.kill()
        process.wait()


def ar_complete(path: str) -> bool:
    """Whether the .deb (an ar archive) holds every member its headers announce: a download cut short does not, though
    dpkg-deb still reads the control fields at its start."""

    try:
        with open(path, "rb") as handle:
            if handle.read(8) != b"!<arch>\n":
                return False
            end = os.fstat(handle.fileno()).st_size
            position, members = 8, 0
            while position < end:
                handle.seek(position)
                header = handle.read(60)
                if len(header) != 60 or header[58:60] != b"`\n":
                    return False
                size = int(header[48:58].decode("ascii").strip() or "-1")
                if size < 0:
                    return False
                position += 60 + size + (size % 2)
                members += 1
            return members >= 3 and position - (size % 2) <= end
    except (OSError, ValueError):
        return False


def read_deb(path: str | os.PathLike, run: Runner = run_command,
             data: Callable[[str], _DataScan] = _stream_data) -> DebFile:
    """What a .deb says about itself. A FileError when dpkg-deb cannot read it (a download cut short)."""

    path = os.fspath(path)
    try:
        size = os.stat(path).st_size
    except OSError as exc:
        raise FileError("missing", str(exc)) from exc
    if kind_of(path) != "deb" or not ar_complete(path):
        raise FileError("broken", "not a whole Debian package")
    code, out = run(["dpkg-deb", "--field", path])
    fields = parse_control(out.decode("utf-8", errors="replace")) if code == 0 else {}
    package, version = fields.get("Package", ""), fields.get("Version", "")
    if not package or not version or not re.fullmatch(r"[a-z0-9][a-z0-9+.-]+", package):
        raise FileError("broken", "dpkg-deb could not read its control fields")
    code, control = run(["dpkg-deb", "--ctrl-tarfile", path])
    adds = scripts_add_source(control) if code == 0 else False
    scan = data(path)
    summary, description = _description(fields.get("Description", ""))
    try:
        installed_kb = int(fields.get("Installed-Size", "0") or 0)
    except ValueError:
        installed_kb = 0
    desktops = [parse_desktop(raw) for raw in scan.desktops]
    shown = [info for info in desktops if info.name and not info.no_display]
    ids = tuple(desktop_id for desktop_id, info in zip(scan.desktop_ids, desktops) if info.name and not info.no_display)
    main = shown[0] if shown else (desktops[0] if desktops else DesktopInfo())
    icon_path = pick_icon(main.icon, scan.icons)
    icon_data = scan.icons.get(icon_path, b"")
    icon_type = icon_kind(icon_data)
    return DebFile(path=path, file_name=os.path.basename(path), size=size, sha256=sha256_of(path), package=package,
                   version=version, architecture=fields.get("Architecture", ""),
                   maker=display_name_of(fields.get("Vendor") or fields.get("Maintainer", "")),
                   homepage=fields.get("Homepage", "") if fields.get("Homepage", "").startswith("https://") else "",
                   summary=summary, description=description, installed_kb=installed_kb,
                   name=main.name, comment=main.comment_vi or main.comment,
                   icon_data=icon_data if icon_type else b"", icon_type=icon_type,
                   adds_source=adds or scan.adds_source, has_launcher=bool(shown), launchers=ids)


# What the computer has of it

DEB_NEW, DEB_SAME, DEB_UPGRADE, DEB_DOWNGRADE = "new", "same", "upgrade", "downgrade"


@dataclass(frozen=True)
class DebPlan:
    """What installing the .deb would do here. relation: DEB_NEW (not installed), DEB_SAME (this version is installed),
    DEB_UPGRADE (an older one is), DEB_DOWNGRADE (a newer one is). problem: "" or "architecture" (made for another kind
    of processor), "unmet" (apt cannot find what it needs) or "would-remove" (it needs other software removed)."""

    installed_version: str
    relation: str
    extra: tuple[str, ...] = ()
    problem: str = ""
    details: str = ""


def native_architectures(run: Runner = run_command) -> set[str]:
    found = {"all"}
    for args in (["dpkg", "--print-architecture"], ["dpkg", "--print-foreign-architectures"]):
        code, out = run(args)
        if code == 0:
            found.update(out.decode().split())
    return found


def installed_version(package: str, run: Runner = run_command) -> str:
    code, out = run(["dpkg-query", "--show", "--showformat=${db:Status-Status}\t${Version}", "--", package])
    if code != 0:
        return ""
    status, _tab, version = out.decode("utf-8", errors="replace").partition("\t")
    return version.strip() if status.strip() == "installed" else ""


def compare_versions(a: str, b: str, run: Runner = run_command) -> int:
    """-1, 0 or 1 as Debian orders versions (dpkg --compare-versions)."""

    if a == b:
        return 0
    code, _out = run(["dpkg", "--compare-versions", a, "lt", b])
    return -1 if code == 0 else 1


def relation_of(file_version: str, installed: str, run: Runner = run_command) -> str:
    if not installed:
        return DEB_NEW
    order = compare_versions(file_version, installed, run)
    return DEB_SAME if order == 0 else DEB_UPGRADE if order > 0 else DEB_DOWNGRADE


def install_flags(relation: str) -> list[str]:
    """apt-get install's options for the person's choice: Cài lại, Hạ xuống, or a plain install or upgrade."""

    if relation == DEB_SAME:
        return ["--reinstall"]
    if relation == DEB_DOWNGRADE:
        return ["--allow-downgrades"]
    return []


_INST = re.compile(r"^Inst (\S+)", re.MULTILINE)
_REMV = re.compile(r"^Remv (\S+)", re.MULTILINE)


def simulate_command(path: str, relation: str) -> list[str]:
    return ["apt-get", "-s", "-o", "Debug::NoLocking=1", "-o", "APT::Get::AutomaticRemove=false", "install",
            "--no-remove", *install_flags(relation), "--", path]


def plan_deb(deb: DebFile, run: Runner = run_command, simulate: Runner | None = None) -> DebPlan:
    """In a worker thread: the version on the computer, and what apt-get would install beside the file."""

    installed = installed_version(deb.package, run)
    relation = relation_of(deb.version, installed, run)
    if deb.architecture not in native_architectures(run):
        return DebPlan(installed, relation, problem="architecture")
    path = deb.path if deb.path.startswith("/") else os.path.abspath(deb.path)
    simulated = (simulate or (lambda args: run_command(args, SIMULATE_TIMEOUT)))(simulate_command(path, relation))
    code, out = simulated
    text = out.decode("utf-8", errors="replace")
    if code != 0:
        return DebPlan(installed, relation, problem="unmet", details=text.strip()[-2000:])
    if _REMV.search(text):
        return DebPlan(installed, relation, problem="would-remove", details=text.strip()[-2000:])
    extra = tuple(name.split(":")[0] for name in _INST.findall(text) if name.split(":")[0] != deb.package)
    return DebPlan(installed, relation, extra=extra)


# --- AppImage ----------------------------------------------------------------------------------------------------

@dataclass(frozen=True)
class AppImageFile:
    path: str
    file_name: str
    size: int
    sha256: str
    offset: int
    name: str
    version: str = ""
    comment: str = ""
    desktop_id: str = ""      # its .desktop file's name without .desktop ("tabby", "com.example.App")
    icon_data: bytes = field(default=b"", repr=False)
    icon_type: str = ""
    exec_args: tuple[str, ...] = ()
    categories: tuple[str, ...] = ()
    wm_class: str = ""
    electron: bool = False    # carries Chrome's sandbox helper: Ubuntu 24.04 lets it start only with an AppArmor profile
    needs_fuse2: bool = False  # its runtime is the older one that loads libfuse.so.2

    @property
    def file_id(self) -> str:
        """Where "Cài vào máy" puts it: /opt/caramos-apps/<file_id>."""

        return FILE_ID_PREFIX + slug_of(self.desktop_id.rsplit(".", 1)[-1] if "." in self.desktop_id else
                                        self.desktop_id, self.name, self.file_name.split(".")[0])


def squashfs_offset(path: str | os.PathLike) -> tuple[int, bytes]:
    """Where the squashfs image starts (the end of the ELF runtime: its section headers come last), and the runtime's
    bytes. A FileError when the file is not a type 2 AppImage."""

    try:
        with open(path, "rb") as handle:
            head = handle.read(64)
            size = os.fstat(handle.fileno()).st_size
            if head[:4] != ELF_MAGIC or head[8:11] != b"AI\x02" or size < APPIMAGE_MIN_BYTES:
                raise FileError("broken", "not a type 2 AppImage")
            if head[4] == 2:   # 64-bit
                order = "<" if head[5] == 1 else ">"
                shoff = struct.unpack_from(order + "Q", head, 0x28)[0]
                shentsize, shnum = struct.unpack_from(order + "HH", head, 0x3A)
            else:
                order = "<" if head[5] == 1 else ">"
                shoff = struct.unpack_from(order + "I", head, 0x20)[0]
                shentsize, shnum = struct.unpack_from(order + "HH", head, 0x2E)
            offset = shoff + shentsize * shnum
            if not 0 < offset < min(size, 64 * 1024 * 1024):
                raise FileError("broken", "the AppImage runtime has no end")
            handle.seek(offset)
            if handle.read(4) != SQUASHFS_MAGIC:
                raise FileError("broken", "no squashfs image after the runtime")
            handle.seek(0)
            runtime = handle.read(offset)
    except OSError as exc:
        raise FileError("missing", str(exc)) from exc
    except struct.error as exc:
        raise FileError("broken", str(exc)) from exc
    return offset, runtime


_LLS = re.compile(r"^(\S{10})\s+\S+\s+\d+\s+\S+\s+\S+\s+squashfs-root/(.*)$")


def parse_listing(text: str) -> dict[str, tuple[str, str]]:
    """unsquashfs -lls: path inside the image -> (type letter, link target or "")."""

    entries: dict[str, tuple[str, str]] = {}
    for line in text.splitlines():
        match = _LLS.match(line)
        if not match:
            continue
        mode, rest = match.groups()
        kind = mode[0]
        target = ""
        if kind == "l" and " -> " in rest:
            rest, _arrow, target = rest.partition(" -> ")
        entries[rest] = (kind, target)
    return entries


def resolve(entries: Mapping[str, tuple[str, str]], path: str, hops: int = 8) -> str:
    """A path inside the image with its links followed, inside the image only; "" when it leads nowhere."""

    for _ in range(hops):
        kind, target = entries.get(path, ("", ""))
        if kind != "l":
            return path if kind == "-" else ""
        base = "" if target.startswith("/") else path.rpartition("/")[0]
        parts: list[str] = []
        for part in f"{base}/{target}".split("/"):
            if part in ("", "."):
                continue
            if part == "..":
                if parts:
                    parts.pop()
                continue
            parts.append(part)
        path = "/".join(parts)
    return ""


class SquashReader:
    """unsquashfs on the image inside an AppImage: its file list, and one file's bytes at a time. Nothing is written to
    the disk and nothing of the AppImage runs."""

    def __init__(self, path: str, offset: int, run: Runner = run_command) -> None:
        self.path = path
        self.offset = offset
        self.run = run

    def listing(self) -> dict[str, tuple[str, str]]:
        code, out = self.run(["unsquashfs", "-o", str(self.offset), "-lls", "-no-progress", self.path])
        if code != 0:
            raise FileError("broken", "unsquashfs could not read the AppImage")
        return parse_listing(out.decode("utf-8", errors="replace"))

    def cat(self, inner: str) -> bytes:
        code, out = self.run(["unsquashfs", "-o", str(self.offset), "-no-progress", "-cat", self.path, inner])
        return out if code == 0 else b""


def read_appimage(path: str | os.PathLike, run: Runner = run_command, with_sha: bool = True) -> AppImageFile:
    """What an AppImage says about itself, from its squashfs image. A FileError when it is not one."""

    path = os.fspath(path)
    try:
        size = os.stat(path).st_size
    except OSError as exc:
        raise FileError("missing", str(exc)) from exc
    offset, runtime = squashfs_offset(path)
    reader = SquashReader(path, offset, run)
    entries = reader.listing()
    if not entries:
        raise FileError("broken", "the AppImage holds no files")
    top = sorted(name for name in entries if "/" not in name and name.endswith(".desktop"))
    desktop = DesktopInfo()
    desktop_id = ""
    for name in top:
        real = resolve(entries, name)
        if real:
            desktop = parse_desktop(reader.cat(real)[:MAX_DESKTOP_BYTES])
            desktop_id = name.removesuffix(".desktop")
            break
    icons = [name for name in entries if name.endswith((".png", ".svg")) and entries[name][0] in "-l"]
    candidates = [name for name in (pick_icon(desktop.icon, [n for n in icons if "/" not in n]),
                                    ".DirIcon", pick_icon(desktop.icon, icons)) if name]
    icon_data, icon_type = b"", ""
    for candidate in candidates:
        real = resolve(entries, candidate)
        data = reader.cat(real) if real else b""
        if data and len(data) <= MAX_ICON_BYTES and icon_kind(data):
            icon_data, icon_type = data, icon_kind(data)
            break
    file_name = os.path.basename(path)
    name = desktop.name or re.sub(r"[-_.].*$", "", file_name) or file_name
    electron = any(key == "chrome-sandbox" or key.endswith("/chrome-sandbox") for key in entries)
    return AppImageFile(path=path, file_name=file_name, size=size, sha256=sha256_of(path) if with_sha else "",
                        offset=offset, name=name, version=_appimage_version(desktop.version, file_name),
                        comment=desktop.comment_vi or desktop.comment, desktop_id=desktop_id, icon_data=icon_data,
                        icon_type=icon_type, exec_args=desktop.exec_args, categories=desktop.categories,
                        wm_class=desktop.wm_class, electron=electron, needs_fuse2=b"libfuse.so.2" in runtime)


def _appimage_version(desktop_version: str, file_name: str) -> str:
    """X-AppImage-Version when it reads as a version (ClickUp's is a build id), else the one in the file name."""

    if _PLAIN_VERSION.match(desktop_version):
        return desktop_version.removeprefix("v")
    return version_from_file_name(file_name) or desktop_version


def run_arguments(image: AppImageFile) -> list[str]:
    """The arguments "Chạy thử" runs it with: its own (no file field codes), and --no-sandbox for an Electron app that
    asks for none, as nothing lets its sandbox start from the Downloads folder on Ubuntu 24.04."""

    args = [arg for arg in image.exec_args if not arg.startswith("%")]
    if image.electron and "--no-sandbox" not in args:
        args.append("--no-sandbox")
    return args


# --- The catalog's own version of the same app ----------------------------------------------------------------

def catalog_twin(catalog, *, package: str = "", names: Iterable[str] = (), flathub_ids: Iterable[str] = (),
                 ids: Iterable[str] = ()):
    """The catalog's app for the same software as the file: by its package name (the deb a recipe installs, an
    Ubuntu app's packages), its Flathub id, a catalog id, or its name. None when the catalog has none."""

    apps = list(catalog.apps.values())
    if package:
        for app in apps:
            if (app.detect or {}).get("deb") == package or (app.method == "apt" and package in app.apt_packages):
                return app
    for flathub_id in flathub_ids:
        app = catalog.app_for_flathub_id(flathub_id)
        if app is not None:
            return app
    for app_id in ids:
        if app_id in catalog.apps:
            return catalog.apps[app_id]
    keys = {name_key(name) for name in (*names, package) if name_key(name)}
    for app in apps:
        if name_key(app.name) in keys:
            return app
    return None


def deb_twin(catalog, deb: DebFile):
    return catalog_twin(catalog, package=deb.package, names=(deb.name,), ids=(deb.package,))


def appimage_twin(catalog, image: AppImageFile):
    desktop = image.desktop_id
    flathub = (desktop,) if desktop.count(".") >= 2 else ()
    return catalog_twin(catalog, names=(image.name,), flathub_ids=flathub,
                        ids=(slug_of(desktop), slug_of(image.name)) if desktop else (slug_of(image.name),))
