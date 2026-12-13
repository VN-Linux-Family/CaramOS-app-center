"""Back up automatically (owner 2026-12-12: "làm cái tick tự động backup"): with the switch on, the App Center saves the
app list in the account again each time the apps of this computer change (after an install, a removal, an update, or
when it starts and finds apps installed elsewhere). The account keeps one automatic backup per computer; the next one
replaces it (the apps site's /api/backups, auto and device). Nothing is sent when the list is the one saved last.

The switch is this user's, for one account: it is on only while that account is signed in. Its file sits next to
account.json (account.account_file). No GTK here.
"""

from __future__ import annotations

import functools
import hashlib
import json
import os
import re
import subprocess
import tempfile
from collections.abc import Callable, Mapping
from dataclasses import asdict, dataclass, replace
from pathlib import Path

from . import account
from .account import Account

FORMAT = 1
MACHINE_ID = Path("/etc/machine-id")
NET = Path("/sys/class/net")
MAC_RE = re.compile(r"^[0-9a-f]{2}(:[0-9a-f]{2}){5}$")
LISTS = ("catalog", "flathub", "apt")


@dataclass(frozen=True)
class Settings:
    on: bool = False
    email: str = ""      # the account the switch was turned on for
    digest: str = ""     # the lists saved automatically last time (digest())


def settings_file() -> Path:
    return account.account_file().with_name("auto-backup.json")


def load(path: Path | None = None) -> Settings:
    path = path or settings_file()
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return Settings()
    if not isinstance(raw, Mapping) or raw.get("format") != FORMAT:
        return Settings()
    text = lambda key: raw.get(key) if isinstance(raw.get(key), str) else ""
    return Settings(on=raw.get("on") is True, email=text("email"), digest=text("digest"))


def save(settings: Settings, path: Path | None = None) -> None:
    path = path or settings_file()
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, temp = tempfile.mkstemp(prefix=".auto-backup-", dir=path.parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            json.dump({"format": FORMAT, **asdict(settings)}, handle)
        os.chmod(temp, 0o600)
        os.replace(temp, path)
    except BaseException:
        Path(temp).unlink(missing_ok=True)
        raise


def is_on(settings: Settings, member: Account | None) -> bool:
    return settings.on and member is not None and settings.email == member.email


def switched(on: bool, member: Account, path: Path | None = None) -> Settings:
    """The switch turned on or off for this account. Turned on again, the next scan saves at once."""

    settings = Settings(on=on, email=member.email, digest="")
    save(settings, path)
    return settings


def saved(settings: Settings, digest_now: str, path: Path | None = None) -> Settings:
    settings = replace(settings, digest=digest_now)
    save(settings, path)
    return settings


def _permanent_address(name: str) -> str:
    """The address the card was made with, when another one is set now (NetworkManager's random Wi-Fi address):
    `ip -d` reads it from the kernel without root."""

    try:
        done = subprocess.run(["ip", "-j", "-d", "link", "show", "dev", name], capture_output=True, text=True,
                              timeout=5, check=False)
        found = json.loads(done.stdout or "[]")
        return str(found[0].get("permaddr", "")) if found else ""
    except (OSError, ValueError, subprocess.SubprocessError, IndexError, AttributeError):
        return ""


def hardware_address(net: Path = NET, permanent: Callable[[str], str] = _permanent_address) -> str:
    """The hardware address of this computer's own network card: wired before Wi-Fi, then by name; not a USB one (it
    goes from computer to computer) nor a virtual one (Docker, VMs). "" when there is none."""

    found: list[tuple[bool, str, str]] = []
    try:
        names = sorted(entry.name for entry in net.iterdir())
    except OSError:
        return ""
    for name in names:
        card = net / name
        try:
            if not (card / "device").exists() or "/usb" in str((card / "device").resolve()):
                continue
            address = (card / "address").read_text(encoding="ascii").strip().lower()
            # 0: the address the card was made with; anything else was set (a random Wi-Fi address).
            if (card / "addr_assign_type").read_text(encoding="ascii").strip() != "0":
                address = permanent(name).strip().lower()
        except (OSError, UnicodeDecodeError):
            continue
        if MAC_RE.fullmatch(address) and address != "00:00:00:00:00:00":
            found.append(((card / "wireless").exists(), name, address))
    return min(found)[2] if found else ""


def _host_name() -> str:
    try:
        return os.uname().nodename.strip()
    except OSError:
        return ""


def device_id(read: Callable[[], str] = lambda: MACHINE_ID.read_text(encoding="ascii"),
              hardware: Callable[[], str] | None = None, host: Callable[[], str] = _host_name) -> str:
    """This computer's key for its automatic backup and the "The computer you are using" of its backups. "" when the
    machine id cannot be read (then nothing is saved).

    A hash with the App Center's own prefix, so nothing it is made of leaves the computer: the machine id, and the
    hardware address of the computer's own network card (or, without one, the computer's name). Computers cloned from
    one disk image (a school lab) share /etc/machine-id and often the name too (owner check 13/12: every computer of a
    lab said "The computer you are using" of the others' backups, and their automatic backups replaced each other).
    Backups saved by App Center 1.4.0 carry the machine id's hash alone, with another prefix: they are still listed and
    opened, without the words "The computer you are using"."""

    try:
        machine = read().strip()
    except (OSError, UnicodeDecodeError):
        return ""
    if not machine:
        return ""
    card = (hardware or _this_hardware)()
    other = f"card {card}" if card else f"name {host()}"
    return hashlib.sha256(f"caramos-app-center automatic backup 2\n{machine}\n{other}".encode()).hexdigest()[:32]


@functools.lru_cache(maxsize=1)
def _this_hardware() -> str:
    """hardware_address() once a run: the page asks each time it draws."""

    return hardware_address()


def digest(content: Mapping) -> str:
    """The lists of a backup, in any order: the time it was made and the CaramOS version do not count."""

    lists = {key: sorted(str(item) for item in content.get(key) or []) for key in LISTS}
    return hashlib.sha256(json.dumps(lists, sort_keys=True).encode()).hexdigest()


def has_apps(content: Mapping) -> bool:
    return any(content.get(key) for key in LISTS)
