"""Repairs to the scripts of outside packages that fail on a CaramOS computer.

WPS Office 12.1 (wps-office) looks up each user's Desktop and Templates folders, in its postinst and prerm, with

    export $(sed 's|$HOME|'"${FILENAME}"'|g' ${FILENAME}/.config/user-dirs.dirs | grep XDG_DESKTOP_DIR | grep -v '^#')

The command is not quoted, so a folder name with spaces falls apart into words. A Vietnamese account's Desktop is
"Màn hình nền": export fails ("`hình': not a valid identifier") and the script stops, as it runs under set -e.
- Installing WPS left it half-configured. Every apt-get run after that tried to finish it and failed: other apps
  in the App Center, updates in the Update Manager.
- Removing WPS failed the same way (ticket H-1252).

Quoting the command keeps the name whole. The script takes the quotes off the value itself, as it did before.

The helper repairs the scripts dpkg keeps (/var/lib/dpkg/info) before each install or removal, which also mends
a computer where WPS is half-configured. The WPS recipe runs apt-get with caramos-app-center-dpkg, which repairs
them before every dpkg run: a script WPS has just unpacked is repaired before dpkg runs it.
"""

from __future__ import annotations

import os
import re
import sys
import tempfile
from pathlib import Path

INFO_DIR = Path("/var/lib/dpkg/info")
PACKAGES = ("wps-office",)
SCRIPTS = ("preinst", "postinst", "prerm", "postrm")
UNQUOTED_EXPORT = re.compile(
    r"^([ \t]*)export \$\((sed [^\n]*/\.config/user-dirs\.dirs \| grep XDG_[A-Z]+_DIR \| grep -v '\^#')\)[ \t]*$",
    re.MULTILINE)


def repaired(text: str) -> str:
    """The script with the user folder lookups quoted; the same text when it has none."""

    return UNQUOTED_EXPORT.sub(r'\1export "$(\2)"', text)


def _write(path: Path, text: str) -> None:
    mode = path.stat().st_mode & 0o7777
    fd, staging = tempfile.mkstemp(prefix=f".{path.name}.", dir=path.parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as stream:
            stream.write(text)
        os.chmod(staging, mode)
        os.replace(staging, path)
    except BaseException:
        Path(staging).unlink(missing_ok=True)
        raise


def repair(info_dir: Path | None = None, packages: tuple[str, ...] = PACKAGES) -> list[Path]:
    """Repair the scripts dpkg keeps (INFO_DIR) for the packages; the scripts changed."""

    info_dir = INFO_DIR if info_dir is None else info_dir
    changed = []
    for package in packages:
        for script in SCRIPTS:
            path = info_dir / f"{package}.{script}"
            if path.is_symlink() or not path.is_file():
                continue
            try:
                text = path.read_text(encoding="utf-8")
            except (OSError, UnicodeDecodeError):
                continue
            fixed = repaired(text)
            if fixed != text:
                _write(path, fixed)
                changed.append(path)
    return changed


def report(changed: list[Path], log=print) -> None:
    for path in changed:
        log(f"Repaired {path}: it failed for a user folder name with spaces, such as \"Màn hình nền\"")


def main(argv: list[str] | None = None) -> int:
    """caramos-app-center-dpkg: repair, then run dpkg with the arguments apt-get gave."""

    argv = sys.argv[1:] if argv is None else argv
    try:
        report(repair(), log=lambda line: print(line, file=sys.stderr))
    except OSError as exc:  # dpkg runs anyway: the repair only matters for the packages above
        print(f"Could not repair package scripts: {exc}", file=sys.stderr)
    os.execv("/usr/bin/dpkg", ["dpkg", *argv])
    return 1
