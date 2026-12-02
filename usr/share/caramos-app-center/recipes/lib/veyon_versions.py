"""Veyon for Phòng máy (Computer Lab), the new version or the old one: what the recipes veyon-4-11 and veyon-4-7 do.

CaramOS 1.5.2 moved the lab computers from Ubuntu's Veyon 4.7.5 to Veyon 4.11.5 (the CaramOS PPA; caramos-ota
migrations 20261126120000 and 20261130120000). A school lab that ran better before asked for the old version back
(2/12/2026), so the App Center shows both, and each computer takes the one its teacher wants:

- "4.11", Veyon 4.11 (bản mới): the newest Veyon apt has, 4.11.5 from the CaramOS PPA.
- "4.7", Veyon 4.7 (bản cũ): Ubuntu's own build, OLD (noble universe), which every computer can download from its Ubuntu
  mirror. An apt pin (PIN) holds the Veyon packages at it with priority 1001, so neither the Update Center, Mint's
  Update Manager nor a later CaramOS migration moves them back up.

install: the computer moves to that version: the Veyon packages it has go up or down to it (the pin written first for
         4.7, taken away first for 4.11). A computer without Veyon gets the whole of it (Master, Configurator, Service).
         When apt fails, the pin is put back as it was.
remove:  Veyon goes from the computer (its settings and the lab's keys in /etc/veyon stay), and the pin with it.

The two versions talk to each other: a 4.7.5 Master locks and messages 4.11.5 students and the other way round (tested
on 2/12/2026). Moving restarts veyon.service: the teacher's Master loses the computer for a few seconds.
"""

from __future__ import annotations

import os
import subprocess
import sys
import tempfile
from pathlib import Path

OLD = "4.7.5+repack1-1ubuntu5"
NEW, OLD_NAME = "4.11", "4.7"
# The binary packages of Ubuntu's (and the CaramOS PPA's) Veyon source package.
PACKAGES = ("libveyon-core", "veyon-service", "veyon-plugins", "veyon-master", "veyon-configurator")
PIN = Path("/etc/apt/preferences.d/caramos-veyon-4-7.pref")
APT_GET = ["apt-get", "-o", "DPkg::Lock::Timeout=600", "-o", "Dpkg::Options::=--force-confdef",
           "-o", "Dpkg::Options::=--force-confold"]


def say(line: str) -> None:
    print(line, flush=True)


def pin_text() -> str:
    return ("# CaramOS App Center: Veyon 4.7 (bản cũ) for Phòng máy. Install \"Veyon 4.11 (bản mới)\" in the App Center\n"
            "# to move to the newer Veyon.\n"
            f"Package: {' '.join(PACKAGES)}\n"
            f"Pin: version {OLD}\n"
            "Pin-Priority: 1001\n")


def write_pin() -> None:
    PIN.parent.mkdir(parents=True, exist_ok=True, mode=0o755)
    fd, name = tempfile.mkstemp(prefix=f".{PIN.name}.", dir=PIN.parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(pin_text())
        os.chmod(name, 0o644)
        os.replace(name, PIN)
    except BaseException:
        Path(name).unlink(missing_ok=True)
        raise


def installed_packages() -> list[str]:
    """The Veyon packages installed on this computer, in PACKAGES' order."""

    result = subprocess.run(["dpkg-query", "-W", "-f=${Package}\t${db:Status-Status}\n", *PACKAGES], check=False,
                            capture_output=True, text=True)
    installed = {line.split("\t")[0] for line in result.stdout.splitlines() if line.endswith("\tinstalled")}
    return [package for package in PACKAGES if package in installed]


def apt_install(arguments: list[str]) -> bool:
    return subprocess.run([*APT_GET, "install", "-y", "--no-install-recommends", *arguments], check=False).returncode == 0


def install(version: str) -> None:
    say("PROGRESS 5")
    had_pin = PIN.is_file()
    # The packages this computer has (a student's computer has no Master); all of Veyon where there is none.
    packages = installed_packages() or list(PACKAGES)
    if version == OLD_NAME:
        write_pin()
        # libveyon-core goes with the others: each of them needs the very same version of it.
        targets = ["--allow-downgrades", *(f"{p}={OLD}" for p in dict.fromkeys(["libveyon-core", *packages]))]
    else:
        PIN.unlink(missing_ok=True)
        targets = packages
    try:
        say("PROGRESS 15")
        if not apt_install(targets):
            # Lists that are very old, or never had the version: read them again once.
            say("apt-get could not install it at once; reading the package lists again")
            subprocess.run([*APT_GET, "update"], check=False)
            say("PROGRESS 40")
            if not apt_install(targets):
                raise RuntimeError(f"apt-get could not install Veyon {version}")
    except BaseException:
        if had_pin:
            write_pin()
        else:
            PIN.unlink(missing_ok=True)
        raise
    say("PROGRESS 100")
    say(f"Veyon {version} is installed: {', '.join(packages)}.")


def remove(version: str) -> None:
    packages = installed_packages()
    if packages and subprocess.run([*APT_GET, "remove", "-y", *packages], check=False).returncode != 0:
        raise RuntimeError("apt-get could not remove Veyon")
    PIN.unlink(missing_ok=True)
    say("PROGRESS 100")
    say(f"Veyon {version} is removed." if packages else "Veyon is not installed on this computer.")


def main(argv: list[str], version: str) -> int:
    if len(argv) != 2 or argv[1] not in ("install", "remove"):
        print(f"usage: {argv[0]} install|remove", file=sys.stderr)
        return 2
    os.environ["DEBIAN_FRONTEND"] = "noninteractive"
    try:
        (install if argv[1] == "install" else remove)(version)
    except (OSError, RuntimeError) as error:
        # The App Center shows the last line of a failed recipe as the reason.
        say(f"Veyon {version} could not be {'installed' if argv[1] == 'install' else 'removed'}: {error}")
        return 1
    return 0
