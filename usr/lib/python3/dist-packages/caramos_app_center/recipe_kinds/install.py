"""install and remove of each recipe kind. Every install can run again on a computer that has the app: it installs the
newest version over the installed one (the App Center's "Cài lại" and its updates of these apps both run install,
helper_actions.REINSTALL_STEPS). Every remove works on what a killed or failed install left behind.

What each kind checks before anything it downloaded is used:
    vendor-apt      the key file holds exactly the pinned primary keys; apt then checks every package against it
    vendor-deb      the sha256 when the developer publishes one (or the sha512 of its update feed: Msty Studio); the
                    .deb's own Package and Architecture, and that it came over https from the developer's host
    appimage        the sha256 when published (or the sha512 of its update feed: Chatbox, ClickUp); an ELF file with the
                    AppImage type 2 mark, from the developer's host
    archive, cli    the sha256 (GitHub's for a release asset, or the one on the developer's download page; the Antigravity
                    CLI's manifest gives a sha512); the archive is unpacked with tarfile's "data" filter or
                    a zip check: nothing outside the app's folder, no device files, no setuid
    npm             npm checks each package against the registry's sha512
    vendor-flatpak  the .flatpakref's key is exactly the pinned one; flatpak then checks everything against it
"""

from __future__ import annotations

import base64
import binascii
import configparser
import json
import os
import re
import shutil
import stat
import subprocess
import tarfile
import zipfile
from collections.abc import Mapping
from pathlib import Path

from . import latest, menu_package
from .spec import APPS_DIR, COMMAND_DIR, DEB_RE, SPEC_DIR, STATE_DIR, VENDOR_FILE_DIRS, Spec, SpecError, load
from .system import (APT_GET, MARK, Context, RecipeError, apt_get, apt_installed, check_key, check_sha256, check_sha512,
                     dpkg_knows, forget_state, install_needs, is_ours, key_in_use, read_state, remove_config_files,
                     remove_launcher, remove_path, same_uri, set_debconf, sources_with, write_config_files, write_file, write_launcher,
                     write_state)

APPIMAGE_MIN_BYTES = 1024 * 1024
MAX_MEMBERS = 100_000
MAX_UNPACKED = 8 * 1024 * 1024 * 1024
FLATPAK = "flatpak"
NPM_NEEDS = ("nodejs", "npm")   # what the npm kind installs when missing


# --- the parts more than one kind uses

def _download(ctx: Context, spec: Spec, directory: Path, name: str) -> tuple[latest.Release, Path, str]:
    """The newest release, downloaded into directory/name and checked against its sha256 when there is one."""

    assert spec.download is not None
    ctx.progress(2)
    release = latest.newest(spec.download, ctx.fetch)
    ctx.say(f"Downloading {spec.name} {release.version}".rstrip() + f" from {latest.url_host(release.url)}")
    path = directory / name
    final = ctx.download(release.url, path, spec.download.hosts, release.size)
    check_sha256(path, release.sha256)
    check_sha512(path, release.sha512)
    if release.sha256 or release.sha512:
        ctx.say(f"The download matches the developer's {'sha256' if release.sha256 else 'sha512'}")
    return release, path, final


def _work_dir(ctx: Context) -> Path:
    directory = ctx.path("/var/cache/caramos-app-center/recipes")
    directory.mkdir(parents=True, exist_ok=True, mode=0o700)
    os.chmod(directory, 0o700)
    for old in directory.iterdir():   # what a killed run left
        remove_path(old)
    return directory


def _finish(ctx: Context, spec: Spec, **state: object) -> None:
    before = read_state(ctx, spec)
    files = write_config_files(ctx, spec, before)
    write_launcher(ctx, spec)
    # What an earlier install added stays the app's to give back (an update finds it installed already).
    added = [name for name in before.get("needs_added", []) if isinstance(name, str)]
    added += [name for name in ctx.needs_added if name not in added]
    write_state(ctx, spec, files=files, needs_added=added, **state)
    ctx.progress(100)
    ctx.say(f"{spec.name} is installed.")


def refresh(ctx: Context, spec: Spec) -> None:
    """The files of an app installed before, after an update of the App Center or a change of the app outside it
    (debian/postinst): the ones the spec gained are written, and a menu entry that wins over the package's own goes with
    that one. dpkg runs it, so nothing is installed here."""

    state = read_state(ctx, spec)
    if not state:
        return
    own = [Path("/usr/share/applications") / Path(item.path).name for item in spec.files
           if item.path.startswith("/usr/local/share/applications/")]
    if all(ctx.path(path).exists() for path in own):
        files = write_config_files(ctx, spec, state)
    else:
        remove_config_files(ctx, spec, state)
        files = []
    if files != state.get("files", []):
        write_state(ctx, spec, **{**state, "files": files})


def _forget(ctx: Context, spec: Spec) -> None:
    """What remove does last, for every kind: the menu entry, the config files, the purge list, the state file."""

    state = read_state(ctx, spec)
    remove_launcher(ctx, spec)
    remove_config_files(ctx, spec, state)
    for name in spec.purge:
        if remove_path(ctx.path(name)):
            ctx.say(f"Deleted {name}")
    release_needs(ctx, spec, state)
    forget_state(ctx, spec)


def _needs_of(other: Spec) -> tuple[str, ...]:
    return (*other.needs, *(NPM_NEEDS if other.npm is not None else ()))


def _other_needs(ctx: Context, spec: Spec) -> dict[str, str] | None:
    """What the other installed recipes need: package -> the app's name; None when the spec of one cannot be read (it
    may need anything)."""

    directory = ctx.path(STATE_DIR)
    found: dict[str, str] = {}
    for path in sorted(directory.glob("*.json")) if directory.is_dir() else []:
        if path.stem == spec.recipe:
            continue
        try:
            other = load(ctx.path(SPEC_DIR / f"{path.stem}.json"))
        except (SpecError, OSError, ValueError):
            return None
        for name in _needs_of(other):
            found.setdefault(name, other.name)
    return found


def release_needs(ctx: Context, spec: Spec, state: dict) -> None:
    """The Ubuntu packages the install added for the app (state needs_added) are marked automatic when it goes, as
    apt marks what a package pulls in: Clean up (apt-get autoremove) can take them then, unless something still needs
    them. Not at install, where nothing depends on them and autoremove would take them from the app. One that was on
    the computer before the app stays as it was, so does one another installed recipe needs."""

    added = [name for name in state.get("needs_added", []) if isinstance(name, str) and DEB_RE.match(name)]
    added = [name for name in added if apt_installed(ctx, name)]
    if not added:
        return
    others = _other_needs(ctx, spec)
    if others is None:
        ctx.say(f"{', '.join(added)} stay: an installed app's recipe could not be read")
        return
    for name in added:
        if name in others:
            ctx.say(f"{name} stays: {others[name]} needs it")
    give = [name for name in added if name not in others]
    if give and ctx.run(["apt-mark", "auto", *give], capture=True).returncode == 0:
        ctx.say(f"Clean up can remove {', '.join(give)} now: no app of the App Center needs them")


def _remove_vendor_files(ctx: Context, spec: Spec, uri: str = "") -> None:
    """The files the developer's own scripts write (a source file of its repository, its key, a cron job), which no
    package owns. A source file goes only when it names the app's repository (uri); a key only when no source names it
    any more."""

    for name in spec.vendor_files:
        path = ctx.path(name)
        if not (path.is_file() or path.is_symlink()):
            continue
        if name.startswith("/etc/apt/sources.list.d/"):
            text = path.read_text(encoding="utf-8", errors="replace")
            if uri and not any(same_uri(found, uri) for found in re.findall(r"https?://\S+", text)):
                continue
        elif name.endswith((".gpg", ".asc")) and key_in_use(ctx, name):
            ctx.say(f"{name} stays: another software source uses it")
            continue
        path.unlink()
        ctx.say(f"Deleted {name}")


def _purge_packages(ctx: Context, packages: tuple[str, ...], name: str, needs: Mapping[str, str] | None = None) -> None:
    """needs: the spec's purge_needs. A package whose script lacks its program here is removed as usual, which its
    script can do, and then cleared without the script. One that an older App Center left half removed goes too."""

    installed = [package for package in packages if apt_installed(ctx, package)]
    stuck = [package for package, program in (needs or {}).items()
             if not ctx.path(program).exists() and (package in installed or dpkg_knows(ctx, package))]
    if stuck:
        if installed:
            apt_get(ctx, ["remove", "-y", "--", *installed], f"apt-get could not remove {name}", 5, 60)
        for package in stuck:
            ctx.path(f"/var/lib/dpkg/info/{package}.postrm").unlink(missing_ok=True)
        installed = [*installed, *(package for package in stuck if package not in installed)]
    if installed:
        apt_get(ctx, ["purge", "-y", "--", *installed], f"apt-get could not remove {name}", 60 if stuck else 5, 90)


# --- vendor-apt

def _source_text(spec: Spec) -> str:
    source, key = spec.source, spec.key
    assert source is not None and key is not None
    # A flat repository (DBeaver's) has a suite that ends in "/" and no components.
    if source.deb822:
        components = f"Components: {source.components}\n" if source.components else ""
        return (f"# {MARK}={spec.recipe}: {spec.name}, from its developer's repository, added by the CaramOS App Center.\n"
                f"Types: deb\nURIs: {source.uris}\nSuites: {source.suites}\n{components}"
                f"Architectures: {source.architectures}\nSigned-By: {key.path}\n")
    components = f" {source.components}" if source.components else ""
    return (f"# {MARK}={spec.recipe}: {spec.name}, from its developer's repository, added by the CaramOS App Center.\n"
            f"deb [arch={source.architectures} signed-by={key.path}] {source.uris} {source.suites}{components}\n")


def _other_sources(ctx: Context, spec: Spec) -> list[str]:
    assert spec.source is not None
    return [name for name in sources_with(ctx, spec.source.uris) if name != spec.source.path]


def _sharing_recipes(ctx: Context, spec: Spec) -> list[str]:
    """The other installed recipes whose state names the same source file (Sublime Text and Sublime Merge)."""

    assert spec.source is not None
    directory = ctx.path(STATE_DIR)
    found = []
    for path in sorted(directory.glob("*.json")) if directory.is_dir() else []:
        if path.stem == spec.recipe:
            continue
        try:
            state = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if isinstance(state, dict) and state.get("source") == spec.source.path:
            found.append(path.stem)
    return found


def _forget_repository(ctx: Context, spec: Spec) -> None:
    assert spec.source is not None and spec.key is not None
    sharing = _sharing_recipes(ctx, spec)
    if sharing:
        ctx.say(f"{spec.source.path} stays: {', '.join(sharing)} uses it too")
        return
    ctx.path(spec.source.path).unlink(missing_ok=True)
    if not key_in_use(ctx, spec.key.path):
        ctx.path(spec.key.path).unlink(missing_ok=True)


def install_vendor_apt(ctx: Context, spec: Spec) -> None:
    key, source = spec.key, spec.source
    assert key is not None and source is not None
    ctx.progress(2)
    data = ctx.fetch.data(key.url)
    check_key(data, key.fingerprints, spec.name, ctx.read_key)
    armored = data.lstrip().startswith(b"-----BEGIN PGP PUBLIC KEY BLOCK-----")
    if armored != key.path.endswith(".asc"):
        raise RecipeError(f"the signing key of {spec.name} is {'armored' if armored else 'binary'}, "
                          f"not what {key.path} says")
    ctx.say(f"The signing key is {spec.name}'s developer's")
    # One source per repository: a file the developer's scripts wrote goes; any other is not ours to change.
    for name in _other_sources(ctx, spec):
        if name not in spec.vendor_files:
            raise RecipeError(f"{name} already names {source.uris}; delete it or install {spec.name} from it")
        ctx.path(name).unlink()
        ctx.say(f"Deleted {name}: the App Center's source replaces it")
    install_needs(ctx, spec)
    set_debconf(ctx, spec)
    write_file(ctx.path(key.path), data)
    write_file(ctx.path(source.path), _source_text(spec))
    try:
        ctx.progress(8)
        # Only this repository's lists are read again, so a broken source elsewhere does not stop the install, and the
        # lists of the others stay.
        lists = ctx.path("/var/cache/caramos-app-center/apt-parts")
        remove_path(lists)
        lists.mkdir(parents=True, mode=0o755)
        shutil.copy2(ctx.path(source.path), lists / Path(source.path).name)
        try:
            apt_get(ctx, ["-o", f"Dir::Etc::sourcelist={lists / 'none.list'}", "-o", f"Dir::Etc::sourceparts={lists}",
                          "-o", "APT::Get::List-Cleanup=0", "update"],
                    f"apt-get could not read {spec.name}'s repository", 8, 20)
        finally:
            remove_path(lists)
        # --no-remove: a package that conflicts with something already installed (Docker's with Ubuntu's docker.io)
        # stops the install instead of taking the other software away, as the App Center's own installs do.
        menu = [str(menu_package.build(ctx, spec, _work_dir(ctx)))] if spec.menu_entry else []
        apt_get(ctx, ["install", "-y", "--no-remove", *(["--allow-downgrades"] if menu else []), "--", *menu, *spec.packages],
                f"apt-get could not install {spec.name}", 20, 96)
        if menu:   # they are there for the package of the menu entry, and go with it
            ctx.run(["apt-mark", "auto", *spec.packages], capture=True)
            remove_path(_work_dir(ctx))
    except BaseException:
        if not any(apt_installed(ctx, package) for package in spec.packages):
            _forget_repository(ctx, spec)
        raise
    # A package that writes its own source on install (VS Code does when debconf says so) would make two.
    for name in _other_sources(ctx, spec):
        if name in spec.vendor_files:
            ctx.path(name).unlink()
            ctx.say(f"Deleted {name}: the App Center's source has the same repository")
        else:
            ctx.say(f"Note: {name} names the same repository")
    _finish(ctx, spec, packages=list(spec.packages), source=source.path)


def remove_vendor_apt(ctx: Context, spec: Spec) -> None:
    menu = (menu_package.package_name(spec),) if spec.menu_entry else ()
    _purge_packages(ctx, (*menu, *spec.packages), spec.name, spec.purge_needs)
    forget_vendor_apt(ctx, spec)


def forget_vendor_apt(ctx: Context, spec: Spec) -> None:
    """All of an app but its packages. Its menu package runs it when somebody removes the app outside the App Center, so
    dpkg is at work and nothing here may need it."""

    assert spec.source is not None
    _forget_repository(ctx, spec)
    _remove_vendor_files(ctx, spec, spec.source.uris)
    _forget(ctx, spec)


# --- vendor-deb

def deb_fields(ctx: Context, path: Path) -> dict[str, str]:
    done = ctx.run(["dpkg-deb", "--field", str(path), "Package", "Architecture", "Version"], capture=True)
    if done.returncode != 0:
        raise RecipeError("the download is not a .deb package")
    fields = {}
    for line in done.stdout.splitlines():
        name, _, value = line.partition(":")
        fields[name.strip()] = value.strip()
    return fields


def install_vendor_deb(ctx: Context, spec: Spec) -> None:
    directory = _work_dir(ctx)
    try:
        release, path, final = _download(ctx, spec, directory, f"{spec.recipe}.deb")
        fields = deb_fields(ctx, path)
        if fields.get("Package") != spec.package or fields.get("Architecture") not in ("amd64", "all"):
            raise RecipeError(f"the download is {fields.get('Package')} for {fields.get('Architecture')}, "
                              f"not {spec.package} for amd64")
        ctx.say(f"The download is {spec.package} {fields.get('Version')} for {fields.get('Architecture')}, "
                f"from {latest.url_host(final)}")
        install_needs(ctx, spec)
        set_debconf(ctx, spec)
        # apt reads the file as its own user (_apt) when it can: no "unsandboxed" note.
        os.chmod(directory, 0o755)
        os.chmod(path, 0o644)
        apt_get(ctx, ["install", "-y", "--no-remove", "--allow-downgrades", "--", str(path)],
                f"apt-get could not install {spec.name}", 82, 98)
    finally:
        remove_path(directory)
    _finish(ctx, spec, version=release.version or fields.get("Version", ""), url=release.url,
            host=latest.url_host(final), sha256=release.sha256,
            package_version=fields.get("Version", ""))


def remove_vendor_deb(ctx: Context, spec: Spec) -> None:
    _purge_packages(ctx, (spec.package,), spec.name)
    _remove_vendor_files(ctx, spec)
    _forget(ctx, spec)


# --- appimage

def _real_dir(ctx: Context, path: Path) -> Path:
    """A folder of root's, mode 0755, that is not a link (made when missing)."""

    real = ctx.path(path)
    for parent in (ctx.path(APPS_DIR), real):
        if parent.is_symlink() or (parent.exists() and not parent.is_dir()):
            raise RecipeError(f"{parent} is not a folder")
        parent.mkdir(mode=0o755, parents=True, exist_ok=True)
        os.chmod(parent, 0o755)
    return real


def _drop_apps_dir(ctx: Context) -> None:
    """/opt/caramos-apps goes with the last app in it."""

    try:
        ctx.path(APPS_DIR).rmdir()
    except OSError:
        pass


def check_appimage(path: Path) -> None:
    with path.open("rb") as handle:
        head = handle.read(16)
    if path.stat().st_size < APPIMAGE_MIN_BYTES or head[:4] != b"\x7fELF" or head[8:11] != b"AI\x02":
        raise RecipeError("the download is not an AppImage")


APPARMOR_PROFILE = """# {mark}={recipe}: {name}, installed by the CaramOS App Center.
# Ubuntu 24.04 lets a program make user namespaces only with a profile that allows it; {name}'s sandbox needs them.
abi <abi/4.0>,
include <tunables/global>

profile caramos-{recipe} {path} flags=(unconfined) {{
  userns,

  include if exists <local/caramos-{recipe}>
}}
"""


def apparmor_enabled(ctx: Context) -> bool:
    return ctx.path("/sys/kernel/security/apparmor/profiles").exists() and shutil.which("apparmor_parser") is not None


def write_apparmor(ctx: Context, spec: Spec) -> None:
    profile = ctx.path(spec.apparmor_path)
    write_file(profile, APPARMOR_PROFILE.format(mark=MARK, recipe=spec.recipe, name=spec.name, path=spec.apparmor_target))
    if apparmor_enabled(ctx):
        ctx.must(["apparmor_parser", "--replace", "--write-cache", str(profile)],
                 "AppArmor did not take the profile that lets the app start")


def remove_apparmor(ctx: Context, spec: Spec) -> None:
    profile = ctx.path(spec.apparmor_path)
    if is_ours(profile):
        if apparmor_enabled(ctx):
            ctx.run(["apparmor_parser", "--remove", str(profile)], capture=True)
        profile.unlink()


def install_appimage(ctx: Context, spec: Spec) -> None:
    target_dir = _real_dir(ctx, spec.app_dir)
    install_needs(ctx, spec)
    directory = _work_dir(ctx)
    try:
        release, path, final = _download(ctx, spec, directory, spec.file)
        check_appimage(path)
        partial = target_dir / f".{spec.file}.new"
        shutil.move(str(path), partial)
        os.chmod(partial, 0o755)
        os.replace(partial, target_dir / spec.file)   # a running copy keeps its old file
    finally:
        remove_path(directory)
    if spec.apparmor:
        write_apparmor(ctx, spec)
    _finish(ctx, spec, version=release.version, url=release.url, host=latest.url_host(final), sha256=release.sha256)


def remove_appimage(ctx: Context, spec: Spec) -> None:
    remove_apparmor(ctx, spec)
    if remove_path(ctx.path(spec.app_dir)):
        ctx.say(f"Deleted {spec.app_dir}")
    _drop_apps_dir(ctx)
    _forget(ctx, spec)


# --- archive and cli

def _unpack_tar(archive: Path, destination: Path) -> None:
    with tarfile.open(archive) as tar:
        members = tar.getmembers()
        if len(members) > MAX_MEMBERS or sum(m.size for m in members) > MAX_UNPACKED:
            raise RecipeError("the archive is too large")
        try:
            tar.extractall(destination, filter="data")
        except tarfile.FilterError as exc:
            raise RecipeError(f"the archive holds a file it may not: {exc}") from exc


def _unpack_zip(archive: Path, destination: Path) -> None:
    with zipfile.ZipFile(archive) as zipped:
        members = zipped.infolist()
        if len(members) > MAX_MEMBERS or sum(m.file_size for m in members) > MAX_UNPACKED:
            raise RecipeError("the archive is too large")
        for member in members:
            name = member.filename
            mode = member.external_attr >> 16
            if name.startswith("/") or ".." in Path(name).parts or "\\" in name or stat.S_ISLNK(mode):
                raise RecipeError(f"the archive holds a file it may not: {name}")
            target = destination / name
            if member.is_dir():
                target.mkdir(parents=True, exist_ok=True)
                continue
            target.parent.mkdir(parents=True, exist_ok=True)
            with zipped.open(member) as source, target.open("wb") as out:
                shutil.copyfileobj(source, out)
            os.chmod(target, 0o755 if mode & 0o111 else 0o644)


ZSTD_MAGIC = b"\x28\xb5\x2f\xfd"


def _unpack_tar_zst(archive: Path, destination: Path) -> None:
    """A .tar.zst (Ollama's): Python's tarfile has no zstd before 3.14, so zstd decompresses it into a stream that
    tarfile reads member by member, with the same limits and the same "data" filter."""

    if shutil.which("zstd") is None:
        raise RecipeError("zstd is missing: it unpacks the download")
    process = subprocess.Popen(["zstd", "-dc", "--", str(archive)], stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                               stdin=subprocess.DEVNULL)
    assert process.stdout is not None
    count = size = 0
    try:
        with tarfile.open(fileobj=process.stdout, mode="r|") as tar:
            for member in tar:
                count += 1
                size += member.size
                if count > MAX_MEMBERS or size > MAX_UNPACKED:
                    raise RecipeError("the archive is too large")
                try:
                    tar.extract(member, destination, filter="data")
                except tarfile.FilterError as exc:
                    raise RecipeError(f"the archive holds a file it may not: {exc}") from exc
    except tarfile.TarError as exc:
        raise RecipeError(f"the archive could not be read: {exc}") from exc
    finally:
        process.stdout.close()
        process.kill()
        returncode = process.wait()
    if returncode not in (0, -9) or count == 0:
        raise RecipeError("zstd could not unpack the download")


def unpack(archive: Path, destination: Path) -> None:
    """A .zip, a tar archive in any compression tarfile reads (.tar.gz, .tar.xz), or a .tar.zst."""

    with archive.open("rb") as handle:
        start = handle.read(4)
    if zipfile.is_zipfile(archive):
        _unpack_zip(archive, destination)
    elif start == ZSTD_MAGIC:
        _unpack_tar_zst(archive, destination)
    elif tarfile.is_tarfile(archive):
        _unpack_tar(archive, destination)
    else:
        raise RecipeError("the download is not an archive")


def make_executable(folder: Path, paths: tuple[str, ...]) -> None:
    """The files a spec names in "executable" get mode 0755: Stability Matrix's zip holds its AppImage as 0644.
    Each must be a plain file of the archive, not a link (chmod would follow it)."""

    for name in paths:
        path = folder / name
        if path.is_symlink() or not path.is_file():
            raise RecipeError(f"the download has no file {name}")
        os.chmod(path, 0o755)


def _check_commands(ctx: Context, spec: Spec) -> None:
    for name in spec.commands:
        path = ctx.path(COMMAND_DIR / name)
        if (path.exists() or path.is_symlink()) and not _command_is_ours(ctx, spec, path):
            raise RecipeError(f"{COMMAND_DIR / name} is there already and is not the App Center's")


def _command_is_ours(ctx: Context, spec: Spec, path: Path) -> bool:
    if path.is_symlink():
        return os.readlink(path).startswith(str(spec.app_dir) + "/")
    return is_ours(path) and f"{MARK}={spec.recipe}" in path.read_text(encoding="utf-8", errors="replace")


def _write_commands(ctx: Context, spec: Spec) -> None:
    for name, target in spec.commands.items():
        path = ctx.path(COMMAND_DIR / name)
        program = spec.app_dir / target
        path.parent.mkdir(parents=True, exist_ok=True, mode=0o755)
        if spec.env:
            exports = "".join(f"export {variable}='{value}'\n" for variable, value in spec.env.items())
            write_file(path, f"#!/bin/sh\n# {MARK}={spec.recipe}: {spec.name}, installed by the CaramOS App Center.\n"
                             f"{exports}exec '{program}' \"$@\"\n", 0o755)
        else:
            temporary = path.with_name(f".{name}.caramos-new")
            temporary.unlink(missing_ok=True)
            os.symlink(program, temporary)
            os.replace(temporary, path)


def _remove_commands(ctx: Context, spec: Spec) -> None:
    for name in spec.commands:
        path = ctx.path(COMMAND_DIR / name)
        if (path.exists() or path.is_symlink()) and _command_is_ours(ctx, spec, path):
            path.unlink()


def _swap_in(ctx: Context, spec: Spec, staging: Path) -> None:
    """The new folder takes the old one's place; a running app keeps the files it has open."""

    if not (staging / spec.check).is_file():
        raise RecipeError(f"the download has no {spec.check}")
    target = ctx.path(spec.app_dir)
    old = target.with_name(f".{spec.recipe}.old")
    remove_path(old)
    if target.exists() or target.is_symlink():
        os.replace(target, old)
    os.chmod(staging, 0o755)
    os.replace(staging, target)
    remove_path(old)


# --- a service (Ollama's server)

def _check_service(ctx: Context, spec: Spec) -> None:
    service = spec.service
    if service is None:
        return
    unit = ctx.path(service.unit)
    if (unit.exists() or unit.is_symlink()) and not (is_ours(unit) and f"{MARK}={spec.recipe}" in unit.read_text()):
        raise RecipeError(f"{service.unit} is there already and is not the App Center's")
    if not _user_exists(ctx, service.user) and ctx.path(service.home).exists():
        raise RecipeError(f"{service.home} is there already, without its user {service.user}")


def _user_exists(ctx: Context, user: str) -> bool:
    return ctx.run(["getent", "passwd", user], capture=True).returncode == 0


def _service_text(spec: Spec) -> str:
    service = spec.service
    assert service is not None
    program = spec.app_dir / service.exec   # plain characters only (spec.py)
    return (f"# {MARK}={spec.recipe}: {spec.name}, installed by the CaramOS App Center.\n"
            f"[Unit]\nDescription={service.description}\nAfter=network-online.target\n\n"
            f"[Service]\nExecStart={program}{' ' + service.args if service.args else ''}\n"
            f"User={service.user}\nGroup={service.user}\nRestart=always\nRestartSec=3\n"
            f'Environment="PATH=/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin"\n\n'
            f"[Install]\nWantedBy=multi-user.target\n")


def _start_service(ctx: Context, spec: Spec, before: dict) -> bool:
    """The user (made when missing, as the developer's docs make it), the unit, and the service (re)started. Returns
    whether the App Center made the user, now or at an earlier install."""

    service = spec.service
    assert service is not None
    made = bool(before.get("service_user"))
    if not _user_exists(ctx, service.user):
        ctx.must(["useradd", "-r", "-s", "/bin/false", "-U", "-m", "-d", service.home, service.user],
                 f"useradd could not make the user {service.user}")
        made = True
    write_file(ctx.path(service.unit), _service_text(spec))
    ctx.must(["systemctl", "daemon-reload"], "systemctl daemon-reload did not work")
    ctx.must(["systemctl", "enable", f"{service.name}.service"], f"systemctl could not enable {service.name}")
    ctx.must(["systemctl", "restart", f"{service.name}.service"], f"systemctl could not start {service.name}")
    ctx.say(f"The {service.name} service runs as the user {service.user}")
    return made


def _stop_service(ctx: Context, spec: Spec, state: dict) -> None:
    service = spec.service
    assert service is not None
    unit = ctx.path(service.unit)
    if is_ours(unit) and f"{MARK}={spec.recipe}" in unit.read_text():
        ctx.run(["systemctl", "disable", "--now", f"{service.name}.service"])
        unit.unlink()
        ctx.run(["systemctl", "daemon-reload"])
    if state.get("service_user") and _user_exists(ctx, service.user):
        ctx.run(["userdel", service.user])
        if ctx.run(["getent", "group", service.user], capture=True).returncode == 0:   # userdel takes it on Ubuntu
            ctx.run(["groupdel", service.user])
        if remove_path(ctx.path(service.home)):
            ctx.say(f"Deleted {service.home}")


def install_archive(ctx: Context, spec: Spec) -> None:
    _check_commands(ctx, spec)
    _check_service(ctx, spec)
    _real_dir(ctx, APPS_DIR)
    install_needs(ctx, spec)
    staging = ctx.path(APPS_DIR / f".{spec.recipe}.new")
    remove_path(staging)
    if spec.npm is not None:
        release, final, sha256 = _install_npm(ctx, spec, staging)
    else:
        directory = _work_dir(ctx)
        try:
            assert spec.download is not None
            release, path, final = _download(ctx, spec, directory, "download")
            ctx.progress(82)
            staging.mkdir(mode=0o755)
            unpack(path, staging)
            make_executable(staging, spec.executable)
            sha256 = release.sha256
        except BaseException:
            remove_path(staging)
            raise
        finally:
            remove_path(directory)
    try:
        _swap_in(ctx, spec, staging)
    finally:
        remove_path(staging)
    ctx.progress(95)
    _write_commands(ctx, spec)
    if spec.apparmor:
        write_apparmor(ctx, spec)
    extra = {}
    if spec.service is not None:
        extra["service_user"] = _start_service(ctx, spec, read_state(ctx, spec))
    _finish(ctx, spec, version=release.version, url=release.url, host=latest.url_host(final), sha256=sha256, **extra)


def _install_npm(ctx: Context, spec: Spec, staging: Path) -> tuple[latest.Release, str, str]:
    npm = spec.npm
    assert npm is not None
    for package in NPM_NEEDS:
        if not apt_installed(ctx, package):
            apt_get(ctx, ["install", "-y", "--", package], f"apt-get could not install {package}", 3, 30)
            ctx.needs_added.append(package)
    found = re.match(r"v(\d+)\.", ctx.run(["node", "--version"], capture=True).stdout.strip())
    if found is None or int(found.group(1)) < npm.node:
        raise RecipeError(f"{spec.name} needs Node.js {npm.node} or newer; this computer has "
                          f"{found.group(1) if found else 'none'}")
    release = latest.newest_npm(npm, ctx.fetch)
    ctx.say(f"Installing {npm.package} {release.version} from the npm registry")
    ctx.progress(35)
    staging.mkdir(mode=0o755)
    args = ["npm", "install", "--global", "--prefix", str(staging), "--no-fund", "--no-audit", "--no-update-notifier",
            *([] if npm.scripts else ["--ignore-scripts"]), f"{npm.package}@{release.version}"]
    ctx.must(args, f"npm could not install {npm.package}")
    return release, f"https://registry.npmjs.org/{npm.package}", ""


def remove_archive(ctx: Context, spec: Spec) -> None:
    if spec.service is not None:
        _stop_service(ctx, spec, read_state(ctx, spec))
    remove_apparmor(ctx, spec)
    _remove_commands(ctx, spec)
    for path in (spec.app_dir, spec.app_dir.with_name(f".{spec.recipe}.new"), spec.app_dir.with_name(f".{spec.recipe}.old")):
        if remove_path(ctx.path(path)) and path == spec.app_dir:
            ctx.say(f"Deleted {spec.app_dir}")
    _drop_apps_dir(ctx)
    _forget(ctx, spec)


# --- vendor-flatpak

def read_flatpakref(spec: Spec, data: bytes) -> dict[str, str]:
    parser = configparser.ConfigParser(interpolation=None)
    parser.optionxform = str  # type: ignore[assignment,method-assign]
    try:
        parser.read_string(data.decode("utf-8"))
        ref = dict(parser["Flatpak Ref"])
    except (UnicodeDecodeError, configparser.Error, KeyError) as exc:
        raise RecipeError(f"{spec.flatpakref} is not a .flatpakref") from exc
    if ref.get("Name") != spec.app or ref.get("Branch", spec.branch) != spec.branch \
            or ref.get("IsRuntime", "false").lower() != "false":
        raise RecipeError(f"{spec.flatpakref} is for {ref.get('Name')}//{ref.get('Branch')}, not {spec.app}//{spec.branch}")
    url = ref.get("Url", "")
    try:
        latest.check_host(url, spec.hosts)
    except latest.ReleaseError as exc:
        raise RecipeError(f"the repository of {spec.flatpakref} is not on the developer's https address") from exc
    collection = ref.get("CollectionID", "")
    if collection and not re.fullmatch(r"[A-Za-z][A-Za-z0-9_-]*(\.[A-Za-z0-9_-]+)+", collection):
        raise RecipeError("the .flatpakref has an odd CollectionID")
    return ref


def _flatpak_remotes(ctx: Context) -> dict[str, str]:
    done = ctx.run([FLATPAK, "remotes", "--system", "--columns=name,url"], capture=True)
    remotes = {}
    for line in done.stdout.splitlines():
        words = line.split()
        if words:
            remotes[words[0]] = words[1] if len(words) > 1 else ""
    return remotes


def install_vendor_flatpak(ctx: Context, spec: Spec) -> None:
    ctx.progress(2)
    ref = read_flatpakref(spec, ctx.fetch.data(spec.flatpakref))
    try:
        key = base64.b64decode(ref.get("GPGKey", ""), validate=True)
    except (binascii.Error, ValueError) as exc:
        raise RecipeError("the .flatpakref has no key") from exc
    check_key(key, spec.fingerprints, spec.name, ctx.read_key)
    ctx.say(f"The signing key is {spec.name}'s developer's")
    directory = _work_dir(ctx)
    try:
        key_file = directory / "key.gpg"
        key_file.write_bytes(key)
        if spec.remote in _flatpak_remotes(ctx):
            ctx.must([FLATPAK, "remote-modify", "--system", f"--gpg-import={key_file}", f"--url={ref['Url']}",
                      spec.remote], f"flatpak could not change the {spec.remote} repository")
        else:
            collection = [f"--collection-id={ref['CollectionID']}"] if ref.get("CollectionID") else []
            ctx.must([FLATPAK, "remote-add", "--system", f"--gpg-import={key_file}", *collection,
                      f"--title={spec.name}", spec.remote, ref["Url"]],
                     f"flatpak could not add {spec.name}'s repository")
    finally:
        remove_path(directory)
    ctx.progress(10)
    if ctx.run([FLATPAK, "install", "--system", "--noninteractive", "-y", "--or-update", spec.remote,
                f"{spec.app}//{spec.branch}"]).returncode != 0:
        if not _flatpak_installed(ctx, spec):
            _forget_remote(ctx, spec)
        raise RecipeError(f"flatpak could not install {spec.name}")
    _finish(ctx, spec, app=spec.app, remote=spec.remote)


def _flatpak_installed(ctx: Context, spec: Spec) -> bool:
    return ctx.run([FLATPAK, "info", "--system", f"{spec.app}//{spec.branch}"], capture=True).returncode == 0


def _forget_remote(ctx: Context, spec: Spec) -> None:
    """The repository goes when nothing installed comes from it any more."""

    if spec.remote not in _flatpak_remotes(ctx):
        return
    used = ctx.run([FLATPAK, "list", "--system", "--columns=origin"], capture=True).stdout.split()
    if spec.remote in used:
        ctx.say(f"The {spec.remote} repository stays: other software comes from it")
        return
    ctx.must([FLATPAK, "remote-delete", "--system", spec.remote], f"flatpak could not take away {spec.remote}")


def remove_vendor_flatpak(ctx: Context, spec: Spec) -> None:
    if _flatpak_installed(ctx, spec):
        ctx.must([FLATPAK, "uninstall", "--system", "--noninteractive", "-y", f"{spec.app}//{spec.branch}"],
                 f"flatpak could not remove {spec.name}")
    _forget_remote(ctx, spec)
    _forget(ctx, spec)


INSTALL = {"vendor-apt": install_vendor_apt, "vendor-deb": install_vendor_deb, "appimage": install_appimage,
           "archive": install_archive, "cli": install_archive, "vendor-flatpak": install_vendor_flatpak}
REMOVE = {"vendor-apt": remove_vendor_apt, "vendor-deb": remove_vendor_deb, "appimage": remove_appimage,
          "archive": remove_archive, "cli": remove_archive, "vendor-flatpak": remove_vendor_flatpak}


def install(ctx: Context, spec: Spec) -> None:
    INSTALL[spec.kind](ctx, spec)


def remove(ctx: Context, spec: Spec) -> None:
    REMOVE[spec.kind](ctx, spec)
    ctx.progress(100)
    ctx.say(f"{spec.name} is removed.")


__all__ = ["install", "remove", "APT_GET", "VENDOR_FILE_DIRS", "deb_fields", "check_appimage", "read_flatpakref",
           "unpack", "RecipeError"]
