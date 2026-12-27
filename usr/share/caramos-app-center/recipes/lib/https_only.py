"""The Python recipes' downloads go over https, also where a server sends them on to another address (as HTTPS_ONLY in
common.sh and recipe_kinds/latest.py do). A recipe calls use() when it starts; urllib.request.urlopen keeps to it from
then on."""

from __future__ import annotations

import urllib.parse
import urllib.request


class HttpsOnly(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        # Not an OSError: a recipe tries those again, and this answer would be the same.
        parts = urllib.parse.urlsplit(newurl)
        if parts.scheme != "https":
            raise RuntimeError(f"the download was sent on to an address without https ({parts.hostname or 'unknown'})")
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def use() -> None:
    urllib.request.install_opener(urllib.request.build_opener(HttpsOnly()))
