"""Which Ubuntu release this computer has: noble below CaramOS 1.x, resolute below 2.x. One App Center serves both, so an
address that names the release is filled in from here (recipe_kinds/spec.py, the recipe of Waydroid)."""

from __future__ import annotations

import platform

# The releases the App Center knows. An address for another one would be a guess, so number() refuses it.
NUMBERS = {"noble": "24.04", "resolute": "26.04"}


class UnknownRelease(ValueError):
    """This computer's Ubuntu release is not in NUMBERS."""


def codename() -> str:
    """UBUNTU_CODENAME of /etc/os-release; empty when the computer does not say."""

    try:
        return platform.freedesktop_os_release().get("UBUNTU_CODENAME", "")
    except OSError:
        return ""


def number(name: str) -> str:
    """The number of a release: 24.04 for noble."""

    if name not in NUMBERS:
        raise UnknownRelease(f"the App Center does not know the download address for this version of CaramOS "
                             f"(Ubuntu {name or 'without a name'}) yet")
    return NUMBERS[name]
