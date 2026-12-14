"""The helper's side of installer files a person opened (local_files.py, ui/filepage.py), as root.

    deb-install <file> <sha256> new|same|upgrade|downgrade
    appimage-install <file> <sha256> <file-id>
    appimage-remove <file-id>

The file is opened as the person who asked (PKEXEC_UID), so the helper reads nothing they could not read themselves,
and copied into a folder of root's, where its sha256 must be the one the page showed: what is installed is exactly the
file the person looked at, whatever happens to the original meanwhile. A .deb is then installed by apt-get from that
copy, which also brings what it needs from the software sources; an AppImage goes where the appimage recipes put
theirs (/opt/caramos-apps/<file-id>, file-<name>), with a menu entry, its icon and, for an Electron app, the AppArmor
profile the recipes write (recipe_kinds/install.py). Nothing of the file runs here but the package's own scripts that
apt-get runs, as for any package.

The menu entry and state file carry MARK=<file-id>, so removal takes only what this module wrote. Without GTK.
"""

from __future__ import annotations

import contextlib
import json
import os
import shutil
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path

from . import local_files
from .recipe_kinds.install import APPARMOR_PROFILE
from .recipe_kinds.spec import APPARMOR_DIR, APPS_DIR, LAUNCHER_DIR
from .recipe_kinds.system import MARK, desktop_quote, is_ours, remove_path, write_file

WORK_DIR = Path("/var/cache/caramos-app-center/files")
STATE_DIR = Path("/var/lib/caramos-app-center/files")
MAX_PATH = 4096
RELATIONS = (local_files.DEB_NEW, local_files.DEB_SAME, local_files.DEB_UPGRADE, local_files.DEB_DOWNGRADE)
FUSE2_PACKAGE = "libfuse2t64"
DEFAULT_ICON = "application-x-executable"


class FileInstallError(RuntimeError):
    """A refusal the window explains (code: "changed", "file-unreadable", "not-ours", "architecture")."""

    def __init__(self, message: str, code: str) -> None:
        super().__init__(message)
        self.code = code


def is_file_path(value: object) -> bool:
    """An absolute, plain path (no .., no // , no line break), as the window sends it."""

    return isinstance(value, str) and value.startswith("/") and 1 < len(value) <= MAX_PATH \
        and os.path.normpath(value) == value and not any(char in value for char in "\x00\n\r")


def is_sha256(value: object) -> bool:
    return isinstance(value, str) and bool(local_files.SHA256_RE.fullmatch(value))


def is_file_id(value: object) -> bool:
    return isinstance(value, str) and bool(local_files.FILE_ID_RE.fullmatch(value))


@contextlib.contextmanager
def as_caller(environ=os.environ) -> Iterator[None]:
    """The effective user and group of the person pkexec ran the helper for (PKEXEC_UID), for opening their file; root
    again afterwards. Without PKEXEC_UID (sudo, tests), as it runs."""

    uid = environ.get("PKEXEC_UID", "")
    if not uid.isdigit() or os.geteuid() != 0 or int(uid) == 0:
        yield
        return
    import pwd

    try:
        gid = pwd.getpwuid(int(uid)).pw_gid
    except KeyError:
        gid = 65534
    groups = os.getgroups()
    os.setgroups([gid])
    os.setegid(gid)
    os.seteuid(int(uid))
    try:
        yield
    finally:
        os.seteuid(0)
        os.setegid(0)
        os.setgroups(groups)


def take_copy(path: str, sha256: str, suffix: str, work_dir: Path = WORK_DIR,
              opener: Callable[[str], int] | None = None) -> Path:
    """The file copied into work_dir as <sha256><suffix> (0644, so apt's _apt user reads it), if its sha256 is the
    given one. Opened without following a link at its last part, as the person who asked."""

    work_dir.mkdir(mode=0o755, parents=True, exist_ok=True)
    os.chmod(work_dir, 0o755)
    for old in work_dir.iterdir():   # what a killed run left
        remove_path(old)
    if opener is None:
        def opener(name: str) -> int:
            with as_caller():
                return os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC)
    try:
        descriptor = opener(path)
    except OSError as exc:
        raise FileInstallError(f"cannot open {path}: {exc.strerror}", "file-unreadable") from exc
    target = work_dir / f"{sha256}{suffix}"
    import hashlib
    import stat

    digest = hashlib.sha256()
    try:
        info = os.fstat(descriptor)
        if not stat.S_ISREG(info.st_mode) or info.st_size > local_files.MAX_FILE_BYTES:
            raise FileInstallError(f"{path} is not a plain file", "file-unreadable")
        with os.fdopen(descriptor, "rb", closefd=True) as source, open(target, "wb") as copy:
            descriptor = -1
            for block in iter(lambda: source.read(1024 * 1024), b""):
                digest.update(block)
                copy.write(block)
        os.chmod(target, 0o644)
    finally:
        if descriptor >= 0:
            os.close(descriptor)
    if digest.hexdigest() != sha256:
        target.unlink(missing_ok=True)
        raise FileInstallError("the file changed after the App Center read it", "changed")
    return target


def drop_copy(path: Path) -> None:
    with contextlib.suppress(OSError):
        path.unlink()


# --- AppImage ------------------------------------------------------------------------------------------------------

@dataclass(frozen=True)
class Placement:
    """Where an AppImage of file_id goes, under root (tests use a temporary one)."""

    file_id: str
    root: Path = Path("/")

    def at(self, absolute: Path) -> Path:
        return self.root / str(absolute).lstrip("/")

    @property
    def app_dir(self) -> Path:
        return APPS_DIR / self.file_id

    @property
    def image(self) -> Path:
        return self.app_dir / f"{self.file_id.removeprefix(local_files.FILE_ID_PREFIX)}.AppImage"

    @property
    def launcher(self) -> Path:
        return LAUNCHER_DIR / f"caramos-{self.file_id}.desktop"

    @property
    def apparmor(self) -> Path:
        return APPARMOR_DIR / f"caramos-{self.file_id}"

    @property
    def state(self) -> Path:
        return STATE_DIR / f"{self.file_id}.json"


def launcher_text(image: local_files.AppImageFile, place: Placement, icon: str) -> str:
    """The menu entry of an installed AppImage: its own name, comment and categories, cleaned
    (local_files.parse_desktop), and its own Exec arguments after the installed file."""

    exec_line = " ".join([desktop_quote(str(place.image)), *image.exec_args])
    lines = ["[Desktop Entry]", "Type=Application", f"Name={image.name}"]
    if image.comment:
        lines.append(f"Comment={image.comment}")
    lines += [f"Exec={exec_line}", f"Icon={icon}", "Terminal=false",
              f"Categories={';'.join(image.categories or ('Utility',))};"]
    if image.wm_class:
        lines.append(f"StartupWMClass={image.wm_class}")
    lines += ["StartupNotify=true", f"{MARK}={place.file_id}"]
    return "\n".join(lines) + "\n"


def read_state(place: Placement) -> dict:
    try:
        data = json.loads(place.at(place.state).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) and data.get("file_id") == place.file_id else {}


def installed_files(root: Path = Path("/")) -> dict[str, dict]:
    """The AppImages installed from files: file id -> its state (name, version, sha256, installed)."""

    found = {}
    try:
        names = sorted((root / str(STATE_DIR).lstrip("/")).glob("file-*.json"))
    except OSError:
        return {}
    for path in names:
        file_id = path.stem
        if is_file_id(file_id):
            state = read_state(Placement(file_id, root))
            if state:
                found[file_id] = state
    return found


def _check_place(place: Placement) -> None:
    """The app's folder may exist only as the one an earlier install of the same file id made."""

    folder = place.at(place.app_dir)
    for path in (place.at(APPS_DIR), folder):
        if path.is_symlink() or (path.exists() and not path.is_dir()):
            raise FileInstallError(f"{path} is not a folder", "not-ours")
    if folder.exists() and not read_state(place):
        raise FileInstallError(f"{place.app_dir} holds an app the App Center did not install from a file", "not-ours")
    launcher = place.at(place.launcher)
    if (launcher.exists() or launcher.is_symlink()) and not is_ours(launcher):
        raise FileInstallError(f"{place.launcher} is there already and is not the App Center's", "not-ours")


def apparmor_enabled(root: Path) -> bool:
    return root == Path("/") and Path("/sys/kernel/security/apparmor/profiles").exists() \
        and shutil.which("apparmor_parser") is not None


def install_appimage(copy: Path, image: local_files.AppImageFile, place: Placement, *, sha256: str,
                     run: Callable[[list[str]], int], say: Callable[[str], None],
                     now: Callable[[], float] = lambda: datetime.now(timezone.utc).timestamp()) -> None:
    """Moves the checked copy into its folder and writes its icon, menu entry, AppArmor profile (Electron) and state."""

    _check_place(place)
    folder = place.at(place.app_dir)
    for path in (place.at(APPS_DIR), folder):
        path.mkdir(mode=0o755, parents=True, exist_ok=True)
        os.chmod(path, 0o755)
    target = place.at(place.image)
    partial = target.with_name(f".{target.name}.new")
    shutil.move(str(copy), partial)
    if os.geteuid() == 0:
        os.chown(partial, 0, 0)
    os.chmod(partial, 0o755)
    os.replace(partial, target)   # a running copy keeps its old file
    say(f"Put {image.file_name} in {place.image}")
    icon = DEFAULT_ICON
    for old in folder.glob("icon.*"):
        old.unlink()
    if image.icon_data and image.icon_type in ("png", "svg"):
        icon_file = place.app_dir / f"icon.{image.icon_type}"
        write_file(place.at(icon_file), image.icon_data)
        icon = str(icon_file)
    profile = place.at(place.apparmor)
    if image.electron:
        write_file(profile, APPARMOR_PROFILE.format(mark=MARK, recipe=place.file_id, name=image.name,
                                                    path=str(place.image)))
        if apparmor_enabled(place.root) and run(["apparmor_parser", "--replace", "--write-cache", str(profile)]) != 0:
            raise RuntimeError("AppArmor did not take the profile that lets the app start")
        say("Wrote the AppArmor profile its sandbox needs to start (Electron)")
    elif is_ours(profile):
        if apparmor_enabled(place.root):
            run(["apparmor_parser", "--remove", str(profile)])
        profile.unlink()
    write_file(place.at(place.launcher), launcher_text(image, place, icon))
    refresh_menu(place.root, run)
    state = {"file_id": place.file_id, "name": image.name, "version": image.version,
             "sha256": sha256, "file_name": image.file_name, "electron": image.electron,
             "installed": datetime.fromtimestamp(now(), timezone.utc).isoformat(timespec="seconds")}
    write_file(place.at(place.state), json.dumps(state, indent=1, sort_keys=True) + "\n")


def remove_appimage(place: Placement, *, run: Callable[[list[str]], int], say: Callable[[str], None]) -> None:
    """Takes away what install_appimage wrote: the folder only when its state file is there, the menu entry and the
    AppArmor profile only when they carry MARK."""

    state = read_state(place)
    launcher = place.at(place.launcher)
    if not state and not is_ours(launcher):
        raise FileInstallError(f"{place.file_id} was not installed from a file by the App Center", "not-installed")
    profile = place.at(place.apparmor)
    if is_ours(profile):
        if apparmor_enabled(place.root):
            run(["apparmor_parser", "--remove", str(profile)])
        profile.unlink()
    if is_ours(launcher):
        launcher.unlink()
        refresh_menu(place.root, run)
    folder = place.at(place.app_dir)
    if state and not folder.is_symlink() and remove_path(folder):
        say(f"Deleted {place.app_dir}")
    place.at(place.state).unlink(missing_ok=True)
    with contextlib.suppress(OSError):
        place.at(APPS_DIR).rmdir()   # /opt/caramos-apps goes with the last app in it


def refresh_menu(root: Path, run: Callable[[list[str]], int]) -> None:
    if root == Path("/") and shutil.which("update-desktop-database"):
        run(["update-desktop-database", "-q", str(LAUNCHER_DIR)])
