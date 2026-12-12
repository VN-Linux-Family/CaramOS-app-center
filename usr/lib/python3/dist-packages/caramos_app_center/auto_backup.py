"""Back up automatically (owner 2026-12-12: "làm cái tick tự động backup"): with the switch on, the App Center saves the
app list in the account again each time the apps of this computer change (after an install, a removal, an update, or
when it starts and finds apps installed elsewhere). The account keeps one automatic backup per computer; the next one
replaces it (the apps site's /api/backups, auto and device). Nothing is sent when the list is the one saved last.

The switch is this user's, for one account: it is on only while that account is signed in. Its file sits next to
account.json (account.account_file). No GTK here.
"""

from __future__ import annotations

import hashlib
import json
import os
import tempfile
from collections.abc import Callable, Mapping
from dataclasses import asdict, dataclass, replace
from pathlib import Path

from . import account
from .account import Account

FORMAT = 1
MACHINE_ID = Path("/etc/machine-id")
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


def device_id(read: Callable[[], str] = lambda: MACHINE_ID.read_text(encoding="ascii")) -> str:
    """This computer's key for its automatic backup: a hash of /etc/machine-id with the App Center's own prefix, so
    the machine id itself never leaves the computer. "" when it cannot be read (then nothing is saved)."""

    try:
        machine = read().strip()
    except (OSError, UnicodeDecodeError):
        return ""
    if not machine:
        return ""
    return hashlib.sha256(b"caramos-app-center automatic backup\n" + machine.encode()).hexdigest()[:32]


def digest(content: Mapping) -> str:
    """The lists of a backup, in any order: the time it was made and the CaramOS version do not count."""

    lists = {key: sorted(str(item) for item in content.get(key) or []) for key in LISTS}
    return hashlib.sha256(json.dumps(lists, sort_keys=True).encode()).hexdigest()


def has_apps(content: Mapping) -> bool:
    return any(content.get(key) for key in LISTS)
