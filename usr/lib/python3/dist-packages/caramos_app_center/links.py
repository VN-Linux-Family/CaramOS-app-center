"""Install links: caramos-app://install/<Flathub app id>, or caramos-app://install/<catalog id>.

The VNLF app site's "Cài trên CaramOS" button opens such a link with a Flathub id; caramos-app-center-link.desktop hands
it to the App Center (MimeType=x-scheme-handler/caramos-app). The Start Menu of CaramOS opens one with the id of a
catalog app (zalo-full, google-chrome) for an app the App Center installs its own way. Nothing from a link is used but
the app id, and only once it is a valid Flatpak application id or a catalog id (catalog.ID_RE, which has no dots, so
the two never mix up): the App Center then shows that app's page (its own card for the apps it suggests), and installs
it, from Flathub or the catalog's way, only when the user presses Install.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

SCHEME = "caramos-app"
PREFIX = f"{SCHEME}://install/"
MAX_LENGTH = 300
# Flatpak's rules for an application id (flatpak_is_valid_name): three parts or more separated by dots, each made of
# letters, digits and underscores and not starting with a digit; only the last part may also contain dashes; 255
# characters at most.
# catalog.ID_RE: a catalog app's id.
CATALOG_ID_RE = re.compile(r"^[a-z0-9][a-z0-9-]{0,40}$")
FLATHUB_ID_RE = re.compile(r"^(?=.{5,255}$)[A-Za-z_][A-Za-z0-9_]*(?:\.[A-Za-z_][A-Za-z0-9_]*)+\.[A-Za-z_][A-Za-z0-9_-]*$")


class LinkError(ValueError):
    """The text is not an install link the App Center opens."""


@dataclass(frozen=True)
class InstallLink:
    app_id: str
    catalog: bool = False   # app_id is a catalog id, not a Flathub one


def is_flathub_id(text: object) -> bool:
    return isinstance(text, str) and bool(FLATHUB_ID_RE.fullmatch(text))


def parse_link(text: object) -> InstallLink:
    """caramos-app://install/<app id>, with nothing else: no query, fragment, escapes or other path. The scheme and the
    word install may come in capitals (browsers do not change them, but people type links)."""

    if not isinstance(text, str) or not text or len(text) > MAX_LENGTH:
        raise LinkError("not an install link")
    if not text.isascii() or any(char.isspace() or not char.isprintable() for char in text):
        raise LinkError("not an install link")
    if text[:len(PREFIX)].lower() != PREFIX:
        raise LinkError("not an install link")
    app_id = text[len(PREFIX):]
    if app_id.endswith("/"):
        app_id = app_id[:-1]
    if CATALOG_ID_RE.fullmatch(app_id):
        return InstallLink(app_id, catalog=True)
    if not is_flathub_id(app_id):
        raise LinkError("not a valid app id")
    return InstallLink(app_id)
