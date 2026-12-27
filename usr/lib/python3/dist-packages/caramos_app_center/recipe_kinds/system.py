"""The steps the recipe kinds share, as root: run a command, download, check a key, write and delete files, the menu
entry, the state file, apt's sources. Everything goes through a Context, so the tests run the kinds in a folder of their
own with fake commands and a fake network (Context.root, Context.runner, Context.fetch, Context.fetch_file).

Lines on stdout go to the App Center's log; "PROGRESS <0-100>" moves its progress bar, and the last line of a failed run
is the reason it shows (helper.Helper._recipe).
"""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path

from . import latest
from .spec import ICON_DIR, LAUNCHER_DIR, STATE_DIR, Launcher, Spec

APT_GET = ["apt-get", "-o", "DPkg::Lock::Timeout=600", "-o", "Dpkg::Options::=--force-confdef",
           "-o", "Dpkg::Options::=--force-confold"]
DOWNLOAD_ATTEMPTS = 5
MAX_KEY_BYTES = 64 * 1024
MAX_DOWNLOAD = 4 * 1024 * 1024 * 1024
# The line every file a recipe writes carries, so that remove (and a second install) knows the file is the App
# Center's and not someone else's with the same name.
MARK = "X-CaramOS-App-Center"
TERMINAL = "x-terminal-emulator"

Runner = Callable[..., "Done"]


@dataclass(frozen=True)
class Done:
    returncode: int
    stdout: str = ""


def _subprocess_run(args: Sequence[str], *, input: str | None = None, capture: bool = False,
                    on_line: Callable[[str], None] | None = None) -> Done:
    """capture: the output is the answer (stdout only). on_line: each line of stdout and stderr, as it comes. Neither:
    the output goes to the log as it is."""

    sys.stdout.flush()
    if on_line is not None:
        process = subprocess.Popen(list(args), stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True,
                                   stdin=subprocess.DEVNULL, errors="replace")
        assert process.stdout is not None
        for line in process.stdout:
            on_line(line.rstrip("\n"))
        return Done(process.wait())
    completed = subprocess.run(list(args), input=input, text=True, check=False, errors="replace",
                               stdout=subprocess.PIPE if capture else None,
                               stderr=subprocess.DEVNULL if capture else subprocess.STDOUT,
                               stdin=None if input is not None else subprocess.DEVNULL)
    return Done(completed.returncode, completed.stdout or "")


class RecipeError(RuntimeError):
    """Why a recipe stopped; the App Center shows it."""


@dataclass
class Context:
    """What a kind works with. root: "/" for real, a test folder in the tests; every absolute path a spec names is
    taken under it (path())."""

    root: Path = Path("/")
    runner: Runner = _subprocess_run
    fetch: latest.Fetcher = field(default_factory=latest.UrllibFetcher)
    fetch_file: Callable[["Context", str, Path, tuple[str, ...], int], str] | None = None
    out: Callable[[str], None] = lambda line: print(line, flush=True)
    now: Callable[[], float] = time.time
    read_key: Callable[[bytes], list[str]] = field(default=lambda data: key_fingerprints(data))
    # The Ubuntu packages this run installed for the app that were not on the computer before (install_needs, the npm
    # kind's Node.js): the state keeps them, and remove marks them automatic (install.release_needs).
    needs_added: list[str] = field(default_factory=list)
    # Whether this run has read apt's package lists again (refresh_lists): once is enough.
    lists_refreshed: bool = False

    def path(self, absolute: str | Path) -> Path:
        text = str(absolute)
        if not text.startswith("/"):
            raise RecipeError(f"not an absolute path: {text}")
        return self.root / text.lstrip("/")

    def say(self, line: str) -> None:
        self.out(line)

    def progress(self, percent: int) -> None:
        self.out(f"PROGRESS {max(0, min(100, int(percent)))}")

    def run(self, args: Sequence[str], *, input: str | None = None, capture: bool = False,
            on_line: Callable[[str], None] | None = None) -> Done:
        if on_line is not None:
            return self.runner(list(args), input=input, capture=capture, on_line=on_line)
        return self.runner(list(args), input=input, capture=capture)

    def must(self, args: Sequence[str], what: str, *, input: str | None = None) -> None:
        if self.run(args, input=input).returncode != 0:
            raise RecipeError(what)

    def download(self, url: str, dest: Path, hosts: tuple[str, ...], size: int = 0) -> str:
        """Fetch url into dest (0-80 % of the progress bar); returns the address it came from after redirects, which
        must be https on one of hosts."""

        fetch = self.fetch_file or curl_download
        final = fetch(self, url, dest, hosts, size)
        latest.check_host(final, hosts)
        return final


# --- downloads

def curl_download(ctx: Context, url: str, dest: Path, hosts: tuple[str, ...], size: int) -> str:
    """curl, https only (redirects too), with retries; a connection cut in the middle goes on from the bytes already
    there (as recipes/lib/common.sh does). The progress bar follows the file's size when it is known."""

    latest.check_host(url, hosts)
    dest.unlink(missing_ok=True)
    final = ""
    for attempt in range(1, DOWNLOAD_ATTEMPTS + 1):
        sys.stdout.flush()
        process = subprocess.Popen(
            ["curl", "-fL", "--proto", "=https", "--proto-redir", "=https", "--retry", "3", "--connect-timeout", "30",
             "--speed-limit", "1024", "--speed-time", "120", "--retry-max-time", "60",   # as recipes/lib/common.sh
             "--max-filesize", str(MAX_DOWNLOAD), "--silent", "--show-error", "-C", "-", "-o", str(dest),
             "-w", "%{url_effective}", url], stdout=subprocess.PIPE, text=True, stdin=subprocess.DEVNULL)
        while process.poll() is None:
            if size > 0:
                done = dest.stat().st_size if dest.exists() else 0
                ctx.progress(min(80, done * 80 // size))
            time.sleep(1)
        final = (process.stdout.read() if process.stdout else "").strip()
        if process.returncode == 0:
            ctx.progress(80)
            return final or url
        if attempt == DOWNLOAD_ATTEMPTS:
            break
        if process.returncode == 33:  # the server cannot go on from the middle
            dest.unlink(missing_ok=True)
        ctx.say(f"Download interrupted (curl exit {process.returncode}), trying again ({attempt}/{DOWNLOAD_ATTEMPTS})")
        time.sleep(attempt * 3)
    raise RecipeError(f"the download from {latest.url_host(url)} did not finish")


def sha256_of(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for block in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def check_sha256(path: Path, expected: str) -> None:
    if expected and sha256_of(path) != expected.lower():
        raise RecipeError(f"{path.name} does not match the sha256 the developer publishes")


def check_sha512(path: Path, expected: str) -> None:
    if not expected:
        return
    digest = hashlib.sha512()
    with path.open("rb") as handle:
        for block in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(block)
    if digest.hexdigest() != expected.lower():
        raise RecipeError(f"{path.name} does not match the sha512 the developer publishes")


def work_dir() -> Path:
    """A new folder for downloads that only root can read until the download is checked."""

    return Path(tempfile.mkdtemp(prefix="caramos-app-center."))


# --- keys

def key_fingerprints(data: bytes) -> list[str]:
    """The fingerprints of the primary keys in a key file (armored or not), read by a throwaway gpg home."""

    home = Path(tempfile.mkdtemp(prefix="caramos-app-center-gpg."))
    try:
        key_file = home / "key"
        key_file.write_bytes(data)
        result = subprocess.run(["gpg", "--homedir", str(home), "--batch", "--no-tty", "--with-colons", "--show-keys",
                                 str(key_file)], check=False, capture_output=True, text=True)
    finally:
        shutil.rmtree(home, ignore_errors=True)
    if result.returncode != 0:
        raise RecipeError("gpg could not read the developer's signing key")
    found, primary = [], False
    for line in result.stdout.splitlines():
        fields = line.split(":")
        if fields[0] == "pub":
            primary = True
        elif fields[0] == "fpr" and primary:
            found.append(fields[9].upper())
            primary = False
        elif fields[0] == "sub":
            primary = False
    return found


def check_key(data: bytes, fingerprints: Sequence[str], what: str,
              read: Callable[[bytes], list[str]] = key_fingerprints) -> None:
    """The key file holds exactly the pinned primary keys, no fewer and no others."""

    if len(data) > MAX_KEY_BYTES:
        raise RecipeError(f"the signing key of {what} is too large")
    found = read(data)
    if sorted(found) != sorted(fingerprints):
        raise RecipeError(f"the signing key of {what} is not the expected one ({', '.join(found) or 'none'})")


# --- files

def write_file(path: Path, data: bytes | str, mode: int = 0o644) -> None:
    """Write beside the old file and move it over in one step: a reader never sees half of it."""

    raw = data.encode("utf-8") if isinstance(data, str) else data
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o755)
    fd, name = tempfile.mkstemp(prefix=f".{path.name}.", dir=path.parent)
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(raw)
        os.chmod(name, mode)
        os.replace(name, path)
    except BaseException:
        Path(name).unlink(missing_ok=True)
        raise


def remove_path(path: Path) -> bool:
    """Delete a file, a link or a folder; never follows a link. Whether something was there."""

    if path.is_symlink() or path.is_file():
        path.unlink()
        return True
    if path.is_dir():
        shutil.rmtree(path)
        return True
    return False


def is_ours(path: Path) -> bool:
    """A file the App Center wrote: it carries MARK."""

    try:
        return path.is_file() and not path.is_symlink() and MARK.encode() in path.read_bytes()[:64 * 1024]
    except OSError:
        return False


# --- the menu entry

def desktop_quote(word: str) -> str:
    """One argument of Exec (the Desktop Entry spec's quoting), and the escaping of a desktop file's string value."""

    if word and not any(c in word for c in ' \t\n"\'\\><~|&;$*?#()`'):
        return word
    inner = "".join("\\" + c if c in '"`$\\' else c for c in word)
    return '"' + inner.replace("\\", "\\\\") + '"'


def exec_line(spec: Spec, launcher: Launcher, app_dir: Path) -> str:
    program = launcher.exec if launcher.exec.startswith("/") else str(app_dir / launcher.exec)
    words = [f"{name}={value}" for name, value in spec.env.items()]
    words = (["env", *words] if words else []) + [program]
    if launcher.terminal:
        words = [TERMINAL, "-e", *words]
    line = " ".join(desktop_quote(word) for word in words)
    return f"{line} {launcher.args}" if launcher.args else line


def desktop_entry(spec: Spec, launcher: Launcher, app_dir: Path) -> str:
    lines = ["[Desktop Entry]", "Type=Application", f"Name={launcher.name}"]
    if "en" in launcher.comment:
        lines.append(f"Comment={launcher.comment['en']}")
    if "vi" in launcher.comment:
        lines.append(f"Comment[vi]={launcher.comment['vi']}")
    lines += [f"Exec={exec_line(spec, launcher, app_dir)}", f"Icon={ICON_DIR / launcher.icon}", "Terminal=false",
              f"Categories={';'.join(launcher.categories)};"]
    if launcher.mime:
        lines.append(f"MimeType={';'.join(launcher.mime)};")
    if launcher.wm_class:
        lines.append(f"StartupWMClass={launcher.wm_class}")
    lines += ["StartupNotify=true", f"{MARK}={spec.recipe}"]
    return "\n".join(lines) + "\n"


def write_launcher(ctx: Context, spec: Spec) -> None:
    if spec.launcher is None:
        return
    path = ctx.path(spec.launcher_path)
    write_file(path, desktop_entry(spec, spec.launcher, spec.app_dir))
    refresh_menu(ctx)


def remove_launcher(ctx: Context, spec: Spec) -> None:
    path = ctx.path(spec.launcher_path)
    if is_ours(path):
        path.unlink()
        refresh_menu(ctx)


def refresh_menu(ctx: Context) -> None:
    if shutil.which("update-desktop-database") and ctx.root == Path("/"):
        ctx.run(["update-desktop-database", "-q", str(LAUNCHER_DIR)], capture=True)


# --- the state file: what an install did, for the update check and for remove

def state_path(ctx: Context, spec: Spec) -> Path:
    return ctx.path(STATE_DIR / f"{spec.recipe}.json")


def read_state(ctx: Context, spec: Spec) -> dict:
    try:
        data = json.loads(state_path(ctx, spec).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def write_state(ctx: Context, spec: Spec, **values: object) -> None:
    data = {"recipe": spec.recipe, "kind": spec.kind,
            "installed": datetime.fromtimestamp(ctx.now(), timezone.utc).isoformat(timespec="seconds"), **values}
    write_file(state_path(ctx, spec), json.dumps(data, indent=1, sort_keys=True) + "\n")


def forget_state(ctx: Context, spec: Spec) -> None:
    state_path(ctx, spec).unlink(missing_ok=True)


# --- config files a spec asks for (written only when absent, removed only when unchanged)

def write_config_files(ctx: Context, spec: Spec, before: dict) -> list[str]:
    """The files of spec.files that are the App Center's now: the ones it wrote before (state) and the ones it writes
    now because nobody has one."""

    ours = [str(p) for p in before.get("files", []) if isinstance(p, str)]
    for item in spec.files:
        path = ctx.path(item.path)
        if item.path in ours or not path.exists():
            write_file(path, item.content)
            if item.path not in ours:
                ours.append(item.path)
        else:
            ctx.say(f"{item.path} is there already; it stays as it is")
    return ours


def remove_config_files(ctx: Context, spec: Spec, state: dict) -> None:
    contents = {item.path: item.content for item in spec.files}
    for name in state.get("files", []):
        if name not in contents:
            continue
        path = ctx.path(name)
        try:
            same = path.read_text(encoding="utf-8") == contents[name]
        except OSError:
            continue
        if same:
            path.unlink()
            if name.startswith("/usr/local/share/applications/"):
                continue   # the folder stays: Cinnamon only looks into one that was there at the login (debian/postinst)
            try:
                path.parent.rmdir()   # only when empty
            except OSError:
                pass
        else:
            ctx.say(f"{name} was changed after the install; it stays")


# --- apt

def apt_installed(ctx: Context, package: str) -> bool:
    done = ctx.run(["dpkg-query", "-W", "-f=${db:Status-Status}", "--", package], capture=True)
    return done.returncode == 0 and done.stdout.strip() == "installed"


def dpkg_knows(ctx: Context, package: str) -> bool:
    """Whether dpkg still has anything of a package: installed, or removed with something left (config-files)."""

    done = ctx.run(["dpkg-query", "-W", "-f=${db:Status-Status}", "--", package], capture=True)
    return done.returncode == 0 and done.stdout.strip() not in ("", "not-installed")


def install_needs(ctx: Context, spec: Spec) -> None:
    """The Ubuntu packages the app needs (libfuse2t64 for an AppImage). The ones that were not there are noted in
    ctx.needs_added; apt marks them automatic when the app goes, so Clean up can take them then."""

    missing = [name for name in spec.needs if not apt_installed(ctx, name)]
    if missing:
        ctx.say(f"Installing what {spec.name} needs: {', '.join(missing)}")
        if _run_apt(ctx, [*APT_GET, "install", "-y", "--", *missing], ctx.say) != 0:
            raise RecipeError(f"apt-get could not install {', '.join(missing)}")
        ctx.needs_added.extend(missing)


# What apt-get says when its package lists are older than the archive: the version they name was replaced and is gone
# (404 on a computer whose lists are a week old, libpq5 for HeidiSQL), or the package is not in them yet.
STALE_LISTS = ("Failed to fetch", "Unable to fetch some archives", "Unable to locate package",
               "has no installation candidate", "Hash Sum mismatch", "File has unexpected size")


def lists_too_old(lines: Sequence[str]) -> bool:
    return any(mark in line for line in lines for mark in STALE_LISTS)


def refresh_lists(ctx: Context) -> None:
    """apt-get update of every source, once a run. A source that no longer works (another program's repository, the
    CD-ROM line of a live USB) fails it as a whole though the other lists are fresh: the run goes on with them."""

    if ctx.lists_refreshed:
        return
    ctx.lists_refreshed = True
    ctx.say("apt's package lists are out of date; reading them again (apt-get update)")
    if ctx.run([*APT_GET, "update"], on_line=lambda text: ctx.say(text) if text.strip() else None).returncode != 0:
        ctx.say("apt-get update reported errors; going on with the lists it has")


def _run_apt(ctx: Context, args: Sequence[str], on_line: Callable[[str], None]) -> int:
    """An apt-get run; when it failed because the package lists are out of date, the lists are read again and it runs
    once more. apt-get downloads everything before dpkg starts, so the failed run changed nothing."""

    lines: list[str] = []

    def line(text: str) -> None:
        lines.append(text)
        on_line(text)

    code = ctx.run(args, on_line=line).returncode
    if code != 0 and not ctx.lists_refreshed and "update" not in args and lists_too_old(lines):
        refresh_lists(ctx)
        code = ctx.run(args, on_line=on_line).returncode
    return code


def apt_get(ctx: Context, args: Sequence[str], what: str, start: int, end: int) -> None:
    """apt-get with its status lines turned into the progress bar between start and end; every other line goes to
    the log."""

    def line(text: str) -> None:
        kind, _, rest = text.partition(":")
        if kind in ("dlstatus", "pmstatus"):
            parts = rest.split(":")
            try:
                percent = float(parts[1])
            except (IndexError, ValueError):
                return
            # Downloading is the first half of start..end, unpacking and setting up the second.
            half = (end - start) / 2
            ctx.progress(int(start + (0 if kind == "dlstatus" else half) + percent * half / 100))
        elif text.strip():
            ctx.say(text)

    if _run_apt(ctx, [APT_GET[0], "-o", "APT::Status-Fd=1", *APT_GET[1:], *args], line) != 0:
        raise RecipeError(what)


def set_debconf(ctx: Context, spec: Spec) -> None:
    if spec.debconf:
        ctx.must(["debconf-set-selections"], "debconf-set-selections refused the answers",
                 input="\n".join(spec.debconf) + "\n")


def _uris_of_list(text: str) -> list[str]:
    found = []
    for line in text.splitlines():
        words = line.split("#", 1)[0].split()
        if not words or words[0] not in ("deb", "deb-src"):
            continue
        rest = words[1:]
        if rest and rest[0].startswith("["):
            while rest and not rest[0].endswith("]"):
                rest = rest[1:]
            rest = rest[1:]
        if rest:
            found.append(rest[0])
    return found


def _uris_of_sources(text: str) -> list[str]:
    found = []
    for stanza in text.split("\n\n"):
        fields: dict[str, str] = {}
        for line in stanza.splitlines():
            if line.startswith("#") or ":" not in line or line[:1].isspace():
                continue
            name, _, value = line.partition(":")
            fields[name.strip().lower()] = value.strip()
        if fields.get("enabled", "yes").lower() == "no":
            continue
        found += fields.get("uris", "").split()
    return found


def same_uri(a: str, b: str) -> bool:
    return a.rstrip("/").lower() == b.rstrip("/").lower()


def sources_with(ctx: Context, uri: str) -> list[str]:
    """The apt source files (absolute names) that name this repository address."""

    found = []
    candidates = [ctx.path("/etc/apt/sources.list")]
    parts = ctx.path("/etc/apt/sources.list.d")
    if parts.is_dir():
        candidates += sorted(p for p in parts.iterdir() if p.suffix in (".list", ".sources") and p.is_file())
    for path in candidates:
        try:
            text = path.read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        uris = _uris_of_sources(text) if path.suffix == ".sources" else _uris_of_list(text)
        if any(same_uri(found_uri, uri) for found_uri in uris):
            found.append("/" + str(path.relative_to(ctx.root)))
    return found


def key_in_use(ctx: Context, key_path: str) -> bool:
    """Whether a source file still names this key file (signed-by)."""

    parts = ctx.path("/etc/apt/sources.list.d")
    files = [ctx.path("/etc/apt/sources.list")] + (sorted(parts.iterdir()) if parts.is_dir() else [])
    for path in files:
        try:
            if path.is_file() and key_path in path.read_text(encoding="utf-8", errors="replace"):
                return True
        except OSError:
            continue
    return False
