"""Help others find (owner 2026-12-22): what other CaramOS users need, the comments on each request, and what the person
helped with.

The apps site (backend/src/lib/helpFiles.ts of VN-Linux-Family/apps-vietnamlinuxfamily) keeps the public side of this as
static files in its media bucket, next to the list of apps: help.json, the open requests of both kinds (apps people
looked for in the App Center, and Windows installers nobody knows a replacement for) with the ones answered lately; and
help/<id>.json, the comments of one request, which exists from its first comment on. Reading them runs nothing on the
site. Only sending (a comment, a report, a suggestion), deleting, and "what I helped with" go to its API, signed in with
the VNLF account.

What was read is kept on the computer (ApiCache, with the site's other answers): shown at once, and read again once it
is older than BOARD_FRESH, COUNT_FRESH, THREAD_FRESH or HELPED_FRESH. That is the only cache on the way.

Text people typed is plain text here. Without GTK, so the tests can use it.
"""

from __future__ import annotations

import json
import re
import urllib.parse
from collections.abc import Callable, Collection, Mapping
from dataclasses import dataclass, replace

from . import account, app_requests
from .account import Account
from .app_requests import ID_RE, FoundApp, _found_app, _texts, clean_name, clean_note, name_ok
from .apps_api import ApiCache, ApiError
from .reviews import clean_text, text_problem

FILES = "https://apps-media.vietnamlinuxfamily.net/data/v1"
BOARD_FRESH = 15 * 60          # with the section open
COUNT_FRESH = 6 * 60 * 60      # for the number on the sidebar, when the window opens
THREAD_FRESH = 60              # a request's page
HELPED_FRESH = 60 * 60         # what the person helped with (the API and its database)
KEPT = 7 * 86400               # shown meanwhile, or without a connection
MAX_FILE = 2 * 1024 * 1024
MAX_REQUESTS = 400
MAX_COMMENTS = 200
MAX_HELPED = 50
COMMENT_MAX = 2000             # the site's limit (routes/help.ts)
KINDS = ("app", "windows")
STATES = ("searching", "found", "no_linux")
_LINK = re.compile(r"https?://[^\s<>\"'`]+")
_COMMAND = re.compile(r"(?:^|\s)(?:sudo|pkexec|su -)\s|\|\s*(?:sudo\s+)?(?:ba)?sh\b", re.MULTILINE)


@dataclass(frozen=True)
class Suggested:
    app: FoundApp
    votes: int = 1


@dataclass(frozen=True)
class HelpRequest:
    id: str
    name: str
    kind: str = "app"                      # "app", or "windows": a Windows installer
    asks: int = 1
    asked: float = 0.0                     # when someone last asked, seconds since 1970
    state: str = "searching"
    app: FoundApp | None = None            # found: the app
    file_name: str = ""                    # the installer's, when the name is not that already
    vendor: str = ""
    notes: tuple[str, ...] = ()            # what the askers use it for, as a moderator let through
    suggested: tuple[Suggested, ...] = ()  # the apps members suggested, best first
    comments: int = 0
    software: str = ""                     # its page of alternatives on the site

    @property
    def url(self) -> str:
        return f"{app_requests.HELP_PAGE}/{self.id}"

    @property
    def alternatives_url(self) -> str:
        return f"{app_requests.SITE}/alternatives/{self.software}" if self.software else ""


@dataclass(frozen=True)
class Board:
    searching: tuple[HelpRequest, ...] = ()   # most asked first
    answered: tuple[HelpRequest, ...] = ()    # newest first

    def find(self, request_id: str) -> HelpRequest | None:
        return next((r for r in (*self.searching, *self.answered) if r.id == request_id), None)

    def for_others(self, mine: Collection[str]) -> tuple[HelpRequest, ...]:
        """Without the requests of this computer and account: those are in Ask for an app."""

        return tuple(r for r in self.searching if r.id not in mine)


@dataclass(frozen=True)
class Comment:
    id: str
    by: str              # the writer's key: the same for one member everywhere, and no account id
    author: str
    text: str
    created: str         # "YYYY-MM-DD HH:MM:SS", UTC, as the site writes it
    team: bool = False   # a moderator


@dataclass(frozen=True)
class Helped:
    """A request the person suggested an app for or commented on."""

    id: str
    name: str
    kind: str
    state: str
    suggested: tuple[str, ...] = ()
    comments: int = 0


# --- The answers ----------------------------------------------------------------------------------------------------

def _count(value: object) -> int:
    return value if isinstance(value, int) and not isinstance(value, bool) and value > 0 else 0


def _rows(raw: object, key: str) -> list:
    rows = raw.get(key) if isinstance(raw, Mapping) else None
    return rows if isinstance(rows, list) else []


def _suggested(raw: object) -> Suggested | None:
    app = _found_app(raw)
    return Suggested(app, _count(raw.get("votes")) or 1) if app is not None else None


def _request(raw: object) -> HelpRequest | None:
    if not isinstance(raw, Mapping) or not isinstance(raw.get("id"), str) or not ID_RE.fullmatch(raw["id"]):
        return None
    name = raw.get("name")
    if not isinstance(name, str) or not name_ok(name) or raw.get("kind") not in KINDS or raw.get("state") not in STATES:
        return None
    text = lambda key: clean_name(raw[key]) if isinstance(raw.get(key), str) else ""   # noqa: E731
    name, file_name, software = clean_name(name), text("file_name"), text("software")
    return HelpRequest(
        id=raw["id"], name=name, kind=raw["kind"], asks=_count(raw.get("asks")) or 1,
        asked=app_requests._utc(raw.get("last_asked_at")), state=raw["state"], app=_found_app(raw.get("app")),
        file_name=file_name if file_name != name else "", vendor=text("vendor"),
        notes=_texts(raw.get("notes"), clean_note, app_requests.MAX_OPEN_NOTES),
        suggested=tuple(s for s in map(_suggested, _rows(raw, "suggested")) if s is not None),
        comments=_count(raw.get("comments")),
        software=software if app_requests.SLUG_RE.fullmatch(software) else "")


def parse_board(raw: object) -> Board:
    if not isinstance(raw, Mapping) or not isinstance(raw.get("searching"), list):
        raise ApiError("bad-answer", "not the list of requests")
    listed = lambda key: tuple(r for r in map(_request, _rows(raw, key)[:MAX_REQUESTS]) if r is not None)   # noqa: E731
    return Board(listed("searching"), listed("answered"))


def _comment(raw: object) -> Comment | None:
    if not isinstance(raw, Mapping) or not isinstance(raw.get("id"), str) or not ID_RE.fullmatch(raw["id"]):
        return None
    text = clean_text(raw.get("text"), COMMENT_MAX)
    if not text:
        return None
    word = lambda key, most: " ".join(clean_text(raw.get(key), most).split())   # noqa: E731
    return Comment(id=raw["id"], by=word("by", 32), author=word("name", 80), text=text, created=word("at", 32),
                   team=raw.get("team") is True)


def parse_comments(raw: object) -> tuple[Comment, ...]:
    if not isinstance(raw, Mapping) or not isinstance(raw.get("comments"), list):
        raise ApiError("bad-answer", "not a request's comments")
    return tuple(c for c in map(_comment, raw["comments"][-MAX_COMMENTS:]) if c is not None)


def parse_helped(raw: object) -> tuple[str, tuple[Helped, ...]]:
    """(the person's key in the comments, what they helped with)."""

    if not isinstance(raw, Mapping) or not isinstance(raw.get("helped"), list):
        raise ApiError("bad-answer", "not what the person helped with")
    helped = []
    for row in raw["helped"][:MAX_HELPED]:
        request = _request({**row, "suggested": []}) if isinstance(row, Mapping) else None
        if request is not None:
            helped.append(Helped(id=request.id, name=request.name, kind=request.kind, state=request.state,
                                 suggested=_texts(row.get("suggested"), clean_name, 5), comments=request.comments))
    return clean_text(raw.get("me"), 32), tuple(helped)


# --- Text -----------------------------------------------------------------------------------------------------------

def comment_ok(text: str) -> bool:
    return len(clean_text(text, COMMENT_MAX)) >= 2 and not text_problem(text, COMMENT_MAX)


def has_commands(comments: Collection[Comment]) -> bool:
    """Whether a comment tells people to run something as administrator, or to pipe a download into a shell."""

    return any(_COMMAND.search(comment.text) for comment in comments)


def link_parts(text: str) -> list[tuple[str, str]]:
    """The text as (words, address) parts; address "" for plain words. Only http(s) addresses, without the full stop or
    bracket that ends the sentence around them."""

    parts, at = [], 0
    for match in _LINK.finditer(text):
        url = re.sub(r"[.,;:!?…]+$", "", match.group())
        if url.endswith(")") and "(" not in url:
            url = url[:-1]
        if match.start() > at:
            parts.append((text[at:match.start()], ""))
        parts.append((url, url))
        at = match.start() + len(url)
    if at < len(text):
        parts.append((text[at:], ""))
    return parts


# --- The site -------------------------------------------------------------------------------------------------------

def files_base() -> str:
    """Where the files are; an apps site on the developer's computer (app_requests.API_OVERRIDE) serves them itself."""

    base = app_requests.api_base()
    if base == app_requests.API:
        return FILES
    parts = urllib.parse.urlsplit(base)
    return f"{parts.scheme}://{parts.netloc}/r2/data/v1"


class HelpBoard:
    """fetch(url, most bytes): a file of the site (AppsApi.file). http: the site's API, signed in (account._http)."""

    def __init__(self, cache: ApiCache, fetch: Callable[[str, int], bytes], *, http=account._http) -> None:
        self.cache = cache
        self.fetch = fetch
        self.http = http

    # The list

    def _board_key(self) -> str:
        return f"{files_base()}/help.json"

    def kept_board(self) -> Board | None:
        """What the computer has, without asking anyone."""

        return self._kept(self._board_key(), KEPT, parse_board)

    def board_is_fresh(self, seconds: int) -> bool:
        age = self.cache.age(self._board_key())
        return age is not None and 0 <= age < seconds

    def read_board(self) -> Board:
        return self._read(self._board_key(), parse_board)

    # A request's comments

    def _thread_key(self, request_id: str) -> str:
        if not ID_RE.fullmatch(request_id):
            raise ApiError("bad-answer", "bad request id")
        return f"{files_base()}/help/{request_id}.json"

    def kept_comments(self, request_id: str) -> tuple[Comment, ...] | None:
        return self._kept(self._thread_key(request_id), KEPT, parse_comments)

    def comments_are_fresh(self, request_id: str) -> bool:
        age = self.cache.age(self._thread_key(request_id))
        return age is not None and 0 <= age < THREAD_FRESH

    def read_comments(self, request_id: str) -> tuple[Comment, ...]:
        key = self._thread_key(request_id)
        try:
            return self._read(key, parse_comments)
        except ApiError as error:
            if error.status != 404:
                raise
        self.cache.put(key, b'{"comments": []}')   # nobody has commented yet
        return ()

    # What the person does: each answer holds the request's comments as they are now, so nothing is read again.

    def comment(self, member: Account, request_id: str, text: str) -> tuple[Comment, ...]:
        self._thread_key(request_id)
        if not comment_ok(text):
            raise account.AccountError("refused", "not a comment the site takes")
        answer = self.http("POST", account._url(f"/help/{request_id}/comments"),
                           {"content": clean_text(text, COMMENT_MAX)}, member.token)
        return self._changed(member, request_id, answer)

    def delete(self, member: Account, request_id: str, comment_id: str) -> tuple[Comment, ...]:
        answer = self.http("DELETE", account._url(f"/help/comments/{self._comment_id(comment_id)}"), None, member.token)
        return self._changed(member, request_id, answer)

    def report(self, member: Account, comment_id: str) -> None:
        self.http("POST", account._url(f"/help/comments/{self._comment_id(comment_id)}/report"), {}, member.token)

    @staticmethod
    def _comment_id(comment_id: str) -> str:
        if not ID_RE.fullmatch(comment_id):
            raise account.AccountError("not-found", "bad comment id")
        return comment_id

    def _changed(self, member: Account, request_id: str, answer: object) -> tuple[Comment, ...]:
        try:
            comments = parse_comments(answer)
        except ApiError as error:
            raise account.AccountError("refused", str(error)) from error
        self.cache.put(self._thread_key(request_id), json.dumps({"comments": answer["comments"]}).encode())
        self.helped_changed(member)
        return comments

    # What the person helped with

    @staticmethod
    def _helped_key(member: Account) -> str:
        return f"{app_requests.api_base()}/help/mine {member.email}"

    def helped(self, member: Account) -> tuple[str, tuple[Helped, ...]]:
        """(the person's key in the comments, what they helped with), from the computer for HELPED_FRESH."""

        kept = self._kept(self._helped_key(member), HELPED_FRESH, parse_helped)
        if kept is not None:
            return kept
        answer = self.http("GET", account._url("/help/mine"), None, member.token)
        try:
            helped = parse_helped(answer)
        except ApiError as error:
            raise account.AccountError("refused", str(error)) from error
        self.cache.put(self._helped_key(member), json.dumps(answer).encode())
        return helped

    def helped_changed(self, member: Account) -> None:
        """The person suggested or commented: the next look asks the site again."""

        self.cache.drop(self._helped_key(member))

    # The computer's copies

    def _kept(self, key: str, seconds: int, parse: Callable[[object], object]):
        data = self.cache.get(key, seconds)
        if data is None:
            return None
        try:
            return parse(json.loads(data))
        except (ValueError, ApiError):
            return None

    def _read(self, key: str, parse: Callable[[object], object]):
        data = self.fetch(key, MAX_FILE)
        try:
            result = parse(json.loads(data))
        except ValueError as exc:
            raise ApiError("bad-answer", f"{key}: not JSON") from exc
        self.cache.put(key, data)
        return result


def with_suggestion(request: HelpRequest, app: FoundApp) -> HelpRequest:
    """The request with the app the person just suggested, until the list is read again."""

    if any(s.app.slug == app.slug for s in request.suggested):
        return request
    return replace(request, suggested=(*request.suggested, Suggested(app)))
