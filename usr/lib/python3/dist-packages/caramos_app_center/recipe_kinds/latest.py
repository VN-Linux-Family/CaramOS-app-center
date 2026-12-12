"""The newest release a spec downloads: its version, the address of the file and its sha256 when the developer publishes
one. The runner asks before it downloads (as root); the scan asks to offer an update (as the user, at most every
CHECK_INTERVAL, updates.recipe_updates). Nothing here downloads the app itself, and only GET and HEAD requests go out,
with a plain User-Agent and nothing about the person or the computer.

    url download, version "url"   HEAD of the URL; the version is in the address it leads to (LM Studio's
                                  /download/latest/linux/x64?format=deb leads to .../0.4.31-1/LM-Studio-0.4.31-1-x64.deb)
    url download, version "text"  a small text file says the version (AnythingLLM's latest/version.txt, Kiro's
                                  JSON); the URL may hold {version}
    url download, no version      the URL as it is; no update check (the package's own repository updates it)
    github                        the repository's latest release (GitHub leaves out drafts and pre-releases): its tag
                                  gives the version, the asset its address, size and sha256 ("digest")
    page                          a page of the developer names the file, and the file's sha256 or sha512 (Android
                                  Studio's download page, the Antigravity CLI's manifest); the version is in the address
    feed                          electron-builder's latest-linux.yml, which the app's own updater reads (Chatbox,
                                  ClickUp, Msty Studio): the version, the file's address and its sha512 (base64)
    npm                           the registry's "latest" version; npm checks what it downloads itself
"""

from __future__ import annotations

import base64
import binascii
import html
import json
import re
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass
from typing import Protocol

import yaml   # python3-yaml

from .spec import Download, Npm, url_host

USER_AGENT = "CaramOS-App-Center"
TIMEOUT = 30
MAX_TEXT = 64 * 1024
MAX_JSON = 4 * 1024 * 1024
MAX_PAGE = 2 * 1024 * 1024
SHA256_RE = re.compile(r"^[0-9a-fA-F]{64}$")
SHA512_RE = re.compile(r"^[0-9a-fA-F]{128}$")
# The version in an update feed: a plain release, not a beta ("1.26.0-beta.1") someone put in the stable feed.
FEED_VERSION_RE = re.compile(r"^[0-9]+(\.[0-9]+){1,3}$")
GITHUB_API = "https://api.github.com/repos/{repo}/releases/latest"
GITHUB_DOWNLOAD = "https://github.com/{repo}/releases/download/"
NPM_REGISTRY = "https://registry.npmjs.org/{package}/latest"


class ReleaseError(RuntimeError):
    """The developer's server did not say what the newest release is, or said something unexpected."""


@dataclass(frozen=True)
class Release:
    version: str   # "" when the spec reads no version
    url: str       # the file to download, after redirects for a "url" version
    sha256: str = ""
    size: int = 0  # 0 when unknown
    sha512: str = ""  # a page that gives sha512 instead (the Antigravity CLI's manifest)


class Fetcher(Protocol):
    def data(self, url: str) -> bytes:
        """A small file (a key, a .flatpakref, at most MAX_TEXT bytes)."""
        ...

    def text(self, url: str) -> str: ...

    def json(self, url: str) -> object: ...

    def page(self, url: str) -> str:
        """A web page (at most MAX_PAGE bytes): Android Studio's download page is 0.5 MB."""
        ...

    def head(self, url: str) -> tuple[str, int]:
        """The address `url` leads to after redirects, and its Content-Length (0 when not given)."""
        ...


class _HttpsOnly(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        if urllib.parse.urlsplit(newurl).scheme != "https":
            raise ReleaseError(f"a redirect left https: {newurl}")
        return super().redirect_request(req, fp, code, msg, headers, newurl)


class UrllibFetcher:
    """The real network: urllib, https only, small answers only."""

    def __init__(self, user_agent: str = USER_AGENT, timeout: int = TIMEOUT) -> None:
        self.opener = urllib.request.build_opener(_HttpsOnly())
        self.headers = {"User-Agent": user_agent}
        self.timeout = timeout

    def _read(self, url: str, limit: int, headers: dict[str, str] | None = None) -> bytes:
        request = urllib.request.Request(url, headers={**self.headers, **(headers or {})})
        with self.opener.open(request, timeout=self.timeout) as response:
            data = response.read(limit + 1)
        if len(data) > limit:
            raise ReleaseError(f"{url} sent more than {limit} bytes")
        return data

    def data(self, url: str) -> bytes:
        return self._read(url, MAX_TEXT)

    def text(self, url: str) -> str:
        return self.data(url).decode("utf-8", errors="replace")

    def json(self, url: str) -> object:
        return json.loads(self._read(url, MAX_JSON, {"Accept": "application/vnd.github+json"}))

    def page(self, url: str) -> str:
        return self._read(url, MAX_PAGE).decode("utf-8", errors="replace")

    def head(self, url: str) -> tuple[str, int]:
        request = urllib.request.Request(url, method="HEAD", headers=self.headers)
        try:
            with self.opener.open(request, timeout=self.timeout) as response:
                length = response.headers.get("Content-Length") or "0"
                return response.geturl(), int(length) if length.isdigit() else 0
        except urllib.error.HTTPError as exc:
            if exc.code not in (403, 405):
                raise
        # A server that refuses HEAD: the first byte only.
        request = urllib.request.Request(url, headers={**self.headers, "Range": "bytes=0-0"})
        with self.opener.open(request, timeout=self.timeout) as response:
            whole = (response.headers.get("Content-Range") or "").rpartition("/")[2]
            return response.geturl(), int(whole) if whole.isdigit() else 0


def check_host(url: str, hosts: tuple[str, ...]) -> None:
    if urllib.parse.urlsplit(url).scheme != "https" or url_host(url) not in hosts:
        raise ReleaseError(f"the download is not on the developer's https address: {url}")


def _version(pattern: str, text: str, what: str) -> str:
    found = re.search(pattern, text)
    if found is None or not found.group(1):
        raise ReleaseError(f"no version in {what}")
    version = found.group(1)
    if not re.fullmatch(r"[0-9A-Za-z.+~-]{1,60}", version):
        raise ReleaseError(f"an odd version in {what}: {version!r}")
    return version


def sha256_from(text: str, file_name: str) -> str:
    """The sha256 of file_name in a checksum file: a line "<sha256>  <name>" for it, or a file that holds one sha256
    and nothing else."""

    lines = [line.split() for line in text.splitlines() if line.strip()]
    for words in lines:
        if len(words) == 2 and words[1].lstrip("*") == file_name and SHA256_RE.fullmatch(words[0]):
            return words[0].lower()
    if len(lines) == 1 and len(lines[0]) == 1 and SHA256_RE.fullmatch(lines[0][0]):
        return lines[0][0].lower()
    raise ReleaseError(f"no sha256 for {file_name} in the checksum file")


def file_name(url: str) -> str:
    return urllib.parse.unquote(urllib.parse.urlsplit(url).path.rpartition("/")[2])


def newest(download: Download, fetch: Fetcher) -> Release:
    """The release the spec's download leads to now."""

    if download.github:
        return _newest_github(download, fetch)
    if download.page is not None:
        return _newest_page(download, fetch)
    if download.feed is not None:
        return _newest_feed(download, fetch)
    url, size = download.url, 0
    version = ""
    if download.version is not None and download.version.source == "url":
        url, size = fetch.head(download.url)
        check_host(url, download.hosts)
        version = _version(download.version.pattern, url, "the download address")
    elif download.version is not None:
        version = _version(download.version.pattern, fetch.text(download.version.url).strip(), download.version.url)
        url = url.replace("{version}", version)
    if not size:
        try:   # only for the progress bar and the size on the Updates page
            size = fetch.head(url)[1]
        except Exception:  # noqa: BLE001 - a server that answers no HEAD still gives the file
            size = 0
    sha256 = ""
    if download.sha256_url:
        sha256 = sha256_from(fetch.text(download.sha256_url.replace("{version}", version)), file_name(url))
    return Release(version, url, sha256, size)


def _newest_page(download: Download, fetch: Fetcher) -> Release:
    page = download.page
    assert page is not None
    text = fetch.page(page.url)
    found = re.search(page.file, text)
    if found is None or not found.group(1):
        raise ReleaseError(f"no download address on {page.url}")
    # An address in HTML or JSON: entities undone, a space (Google's "Antigravity IDE.tar.gz") written as %20.
    url = html.unescape(found.group(1)).replace("\\/", "/").replace(" ", "%20")
    check_host(url, download.hosts)
    version = _version(page.version, url, "the download address")
    name = re.escape(file_name(url))
    pattern, digits = (page.sha256, SHA256_RE) if page.sha256 else (page.sha512, SHA512_RE)
    summed = re.search(pattern.replace("{file}", name), text)
    if summed is None or not digits.fullmatch(summed.group(1) or ""):
        raise ReleaseError(f"no checksum of {file_name(url)} on {page.url}")
    try:   # only for the progress bar and the size on the Updates page
        size = fetch.head(url)[1]
    except Exception:  # noqa: BLE001 - a server that answers no HEAD still gives the file
        size = 0
    checksum = summed.group(1).lower()
    return Release(version, url, checksum if page.sha256 else "", size, checksum if page.sha512 else "")


def _newest_feed(download: Download, fetch: Fetcher) -> Release:
    """electron-builder's feed:

        version: 1.25.0
        files:
          - url: Chatbox-1.25.0-x86_64.AppImage      (relative to the feed, or a whole https address)
            sha512: 5Xxuwlwc…tMsw==                   (base64)
            size: 199532659

    The one file whose address matches the spec's file is the download."""

    feed = download.feed
    assert feed is not None
    try:   # BaseLoader: every value stays text, so a version 3.10 is not the number 3.1
        data = yaml.load(fetch.text(feed.url), Loader=getattr(yaml, "CBaseLoader", yaml.BaseLoader))
    except yaml.YAMLError as exc:
        raise ReleaseError(f"{feed.url} is not an update feed") from exc
    files = data.get("files") if isinstance(data, dict) else None
    if not isinstance(files, list):
        raise ReleaseError(f"{feed.url} is not an update feed")
    version = str(data.get("version") or "")
    if not FEED_VERSION_RE.fullmatch(version):
        raise ReleaseError(f"an odd version in {feed.url}: {version!r}")
    found = [item for item in files if isinstance(item, dict) and isinstance(item.get("url"), str)
             and re.fullmatch(feed.file, urllib.parse.urljoin(feed.url, item["url"]).rpartition("/")[2])]
    if len(found) != 1:
        raise ReleaseError(f"{feed.url} names {len(found)} files the recipe takes, not one")
    url = urllib.parse.urljoin(feed.url, found[0]["url"])
    check_host(url, download.hosts)
    try:
        digest = base64.b64decode(str(found[0].get("sha512") or ""), validate=True)
    except (binascii.Error, ValueError):
        digest = b""
    if len(digest) != 64:
        raise ReleaseError(f"no sha512 of {file_name(url)} in {feed.url}")
    size = str(found[0].get("size") or "")
    return Release(version, url, "", int(size) if size.isdigit() else 0, digest.hex())


def _newest_github(download: Download, fetch: Fetcher) -> Release:
    repo = download.github_repo
    data = fetch.json(GITHUB_API.format(repo=repo))
    if not isinstance(data, dict) or data.get("draft") or data.get("prerelease"):
        raise ReleaseError(f"GitHub did not give the latest release of {repo}")
    tag = str(data.get("tag_name") or "")
    found = re.fullmatch(download.github_tag, tag)
    if found is None:
        raise ReleaseError(f"the latest release of {repo} is {tag!r}, not a version the recipe takes")
    version = found.group(1)
    name = download.github_asset.replace("{version}", version)
    prefix = GITHUB_DOWNLOAD.format(repo=repo)
    for asset in data.get("assets") or []:
        if not isinstance(asset, dict) or asset.get("name") != name:
            continue
        url = str(asset.get("browser_download_url") or "")
        digest = str(asset.get("digest") or "")
        size = asset.get("size")
        if url != f"{prefix}{urllib.parse.quote(tag)}/{urllib.parse.quote(name)}":
            raise ReleaseError(f"{name} of {repo} is not at GitHub's release address")
        if not (digest.startswith("sha256:") and SHA256_RE.fullmatch(digest[7:])):
            raise ReleaseError(f"GitHub gives no sha256 for {name} of {repo}")
        return Release(version, url, digest[7:].lower(), size if isinstance(size, int) and size > 0 else 0)
    raise ReleaseError(f"the latest release of {repo} ({tag}) has no {name}")


def newest_npm(npm: Npm, fetch: Fetcher) -> Release:
    data = fetch.json(NPM_REGISTRY.format(package=npm.package.replace("/", "%2F")))
    version = str(data.get("version") or "") if isinstance(data, dict) else ""
    if not re.fullmatch(r"\d+\.\d+\.\d+([.+-][0-9A-Za-z.+-]+)?", version):
        raise ReleaseError(f"the npm registry gives no version of {npm.package}")
    return Release(version, f"npm:{npm.package}@{version}")
