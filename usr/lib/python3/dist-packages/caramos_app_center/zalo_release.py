"""Which Zalo release is the newest, read from the answer of GitHub's releases API.

The `zalo-full` recipe (usr/share/caramos-app-center/recipes/zalo-full) installs the same build; REPOSITORY, API_URL and
ASSET_RE must stay equal to its values (a test compares them). A recipe cannot be imported, so they are repeated here.
"""

from __future__ import annotations

import re

REPOSITORY = "VN-Linux-Family/zalo-for-linux"
API_URL = f"https://api.github.com/repos/{REPOSITORY}/releases?per_page=10"
ASSET_RE = re.compile(r"^Zalo-[0-9.]+\+ZaDark-[0-9.]+-[0-9a-f]{7}-x86_64\.AppImage$")


def latest_release(releases: object) -> tuple[str, int] | None:
    """(tag, size of the ZaDark x86_64 build in bytes) of the newest published release that has exactly one such
    build; GitHub lists releases newest first."""

    for release in releases if isinstance(releases, list) else []:
        if not isinstance(release, dict) or release.get("draft") or release.get("prerelease"):
            continue
        tag = release.get("tag_name")
        assets = release.get("assets")
        matches = [a for a in assets if isinstance(a, dict) and ASSET_RE.fullmatch(str(a.get("name", "")))] \
            if isinstance(assets, list) else []
        if isinstance(tag, str) and tag and len(matches) == 1:
            size = matches[0].get("size")
            return tag, size if isinstance(size, int) and size > 0 else 0
    return None


def latest_tag(releases: list[dict]) -> str | None:
    found = latest_release(releases)
    return found[0] if found else None


def tag_version(tag: str) -> str:
    """`26.11.20` for the tags `26.11.20` and `v26.11.20`."""

    return tag.removeprefix("v")
