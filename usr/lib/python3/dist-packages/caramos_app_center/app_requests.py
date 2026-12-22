"""Ask for an app: the apps a person looked for in the App Center and did not find (owner 2026-12-11).

The person types the app's name, and a note if they want; the apps site (apps.vietnamlinuxfamily.net) keeps one
request per name, its moderators look for the app, and answer "found" (with the app's page and the id that installs
it) or "no Linux version". This computer keeps its own requests in a small file, asks the site what became of them when
the "Ask for an app" section opens and at login, and tells the person once an answer comes.

Once a moderator let the name through (listed), the request is public: others see it in Help others find (help_board.py)
and comment on it, how they got the app to work for instance. The status answer says how many comments it has, so the
person hears about new ones here and at login (owner 2026-12-22).

What is sent: the name and the note, nothing else about the person or the computer. The status asks send only the
requests' ids, which the site gave back.

Requests follow the VNLF account (owner 2026-12-12): signed in (account.py), the App Center also sends the account's
token, so the site keeps the request with the account; the status ask with the token brings the account's requests too,
the ones asked on other computers among them (with the name as typed there), and this computer lists them with their
answers. They are marked with the account (AppRequest.account) and leave the list when it signs out; the ones asked here
stay, as without an account.

Removing one (owner check 13/12): its x took it off this computer only, and the account brought it back on the others.
Now a request the account keeps (asked from another computer, or asked here signed in: the site's answer says
"linked") also leaves the account, through the site's DELETE /api/app-requests/<id>/account, once the Undo of the toast
is gone; this computer keeps the ids to take off until the site took them (Store.unlink), so a removal made offline or
signed out goes when that account is next signed in. The other computers drop it at their next ask: the account's list
no longer has it (Store.take).

Without GTK, so the tests can use it.
"""

from __future__ import annotations

import calendar
import json
import os
import re
import tempfile
import time
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Callable, Collection, Mapping
from dataclasses import asdict, dataclass, field, replace
from pathlib import Path

from .links import CATALOG_ID_RE, PREFIX, is_flathub_id

API = "https://apps-api.vietnamlinuxfamily.net/api"
SITE = "https://apps.vietnamlinuxfamily.net"
# Another apps site, for tests on a virtual machine against a site that runs on the developer's computer.
API_OVERRIDE = "CARAMOS_APP_CENTER_REQUESTS_API"
TIMEOUT = 20
MAX_ANSWER_BYTES = 256 * 1024
NAME_MAX = 120
NOTE_MAX = 200        # what the site keeps of a note
MAX_KEPT = 50          # requests the file keeps, newest first
MAX_HIDDEN = 200       # ids of removed requests the file keeps
MAX_IDS = 50           # ids one status ask sends (the site's limit)
MAX_OPEN_NOTES = 3
HELP_PAGE = f"{SITE}/community-help"
ID_RE = re.compile(r"^[0-9a-f]{32}$")
# An app page of the site: most are named like their Flathub id (com.rustdesk.RustDesk), the others like catalog ids
# (chitup-office). No slash, so it stays one part of the page's address.
SLUG_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,119}$")
STATES = ("searching", "found", "no_linux", "closed")
ANSWERED = ("found", "no_linux")
LOGIN_EVERY = 3 * 60 * 60   # seconds between two status asks at login
FORMAT = 1


class RequestError(Exception):
    def __init__(self, kind: str, detail: str = "") -> None:
        """kind: "network" (no connection), "rate-limited" (too many today), "refused" (the site said no or answered
        something else)."""

        super().__init__(detail or kind)
        self.kind = kind


@dataclass(frozen=True)
class FoundApp:
    slug: str
    name: str
    install_id: str = ""   # a catalog id or a Flathub id: caramos-app://install/<install_id>; "" when none

    @property
    def link(self) -> str:
        return PREFIX + self.install_id if self.install_id else ""

    @property
    def url(self) -> str:
        return f"{SITE}/app/{self.slug}"


@dataclass(frozen=True)
class AppRequest:
    id: str
    name: str
    note: str = ""
    asked: float = 0.0            # when this computer last asked, seconds since 1970
    state: str = "searching"
    app: FoundApp | None = None
    answered: float = 0.0         # when this computer learned the answer
    seen: bool = True             # whether the person saw the answer (in the section, or a notification)
    account: str = ""             # "": asked from this computer; else the email of the VNLF account it came from
    linked: str = ""              # the email of the VNLF account the site keeps it with, when asked here signed in
    listed: bool | None = None    # its name is public: it has a page with comments. None: the site has not said yet
    comments: int = 0             # how many comments it has
    comments_seen: int = 0        # how many it had when the person last opened that page

    @property
    def is_answered(self) -> bool:
        return self.state in ANSWERED

    @property
    def new_comments(self) -> int:
        return max(0, self.comments - self.comments_seen)


@dataclass(frozen=True)
class Checked:
    """What the site answered about the requests."""

    answers: dict[str, tuple[str, FoundApp | None]] = field(default_factory=dict)   # by id
    account: tuple[AppRequest, ...] = ()   # signed in: the account's requests, as the site keeps them
    email: str = ""          # signed in: the account asked about
    complete: bool = False   # signed in, and `account` holds all its requests (the site sends the newest MAX_IDS)
    public: dict[str, int | None] = field(default_factory=dict)   # by id: how many comments; None: not public yet


def api_base(environ: Mapping[str, str] | None = None) -> str:
    env = os.environ if environ is None else environ
    override = (env.get(API_OVERRIDE) or "").rstrip("/")
    return override if override.startswith(("https://", "http://")) else API


def clean_name(text: str) -> str:
    return " ".join(text.split())[:NAME_MAX]


def clean_note(text: str) -> str:
    return " ".join(text.split())[:NOTE_MAX]


def name_ok(text: str) -> bool:
    """At least two letters or digits, as the site asks."""

    return sum(1 for char in clean_name(text) if char.isalnum()) >= 2


# --- The file -------------------------------------------------------------------------------------------------------

def store_file(environ: Mapping[str, str] | None = None) -> Path:
    env = os.environ if environ is None else environ
    base = env.get("XDG_CONFIG_HOME") or str(Path(env.get("HOME", "~")).expanduser() / ".config")
    return Path(base) / "caramos-app-center" / "app-requests.json"


def _found_app(raw: object) -> FoundApp | None:
    if not isinstance(raw, Mapping):
        return None
    slug, name, install_id = raw.get("slug"), raw.get("name"), raw.get("install_id") or ""
    if not isinstance(slug, str) or not SLUG_RE.fullmatch(slug) or not isinstance(name, str) or not name.strip():
        return None
    if not isinstance(install_id, str) or not (CATALOG_ID_RE.fullmatch(install_id) or is_flathub_id(install_id)):
        install_id = ""
    return FoundApp(slug=slug, name=" ".join(name.split())[:NAME_MAX], install_id=install_id)


def _request(raw: object) -> AppRequest | None:
    if not isinstance(raw, Mapping):
        return None
    request_id, name = raw.get("id"), raw.get("name")
    if not isinstance(request_id, str) or not ID_RE.fullmatch(request_id) or not isinstance(name, str):
        return None
    state = raw.get("state") if raw.get("state") in STATES else "searching"
    number = lambda key: float(raw.get(key)) if isinstance(raw.get(key), (int, float)) else 0.0
    owner, linked = raw.get("account"), raw.get("linked")
    return AppRequest(id=request_id, name=clean_name(name), note=clean_note(str(raw.get("note") or "")),
                      asked=number("asked"), state=state, app=_found_app(raw.get("app")) if state == "found" else None,
                      answered=number("answered"), seen=raw.get("seen") is not False,
                      account=owner.strip()[:254] if isinstance(owner, str) else "",
                      linked=linked.strip()[:254] if isinstance(linked, str) else "",
                      listed=raw.get("listed") if isinstance(raw.get("listed"), bool) else None,
                      comments=int(number("comments")),
                      comments_seen=int(number("comments_seen")))


@dataclass
class Store:
    path: Path
    requests: list[AppRequest] = field(default_factory=list)   # newest first
    checked: float = 0.0   # when the site was last asked about them
    hidden: list[str] = field(default_factory=list)   # ids the person removed: the account does not bring them back
    unlink: list[tuple[str, str]] = field(default_factory=list)   # (id, email) removed here, still to take off that account
    commented: list[AppRequest] = field(default_factory=list)   # got comments with the last answer; not in the file

    @classmethod
    def load(cls, path: Path | None = None) -> "Store":
        path = path or store_file()
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return cls(path)
        if not isinstance(data, Mapping):
            return cls(path)
        requests = [r for r in map(_request, data.get("requests") or []) if r is not None]
        checked = data.get("checked")
        hidden = [i for i in data.get("hidden") or [] if isinstance(i, str) and ID_RE.fullmatch(i)]
        unlink = [(pair[0], pair[1]) for pair in data.get("unlink") or []
                  if isinstance(pair, list) and len(pair) == 2 and all(isinstance(v, str) for v in pair)
                  and ID_RE.fullmatch(pair[0]) and pair[1]]
        return cls(path, requests[:MAX_KEPT], float(checked) if isinstance(checked, (int, float)) else 0.0,
                   hidden[:MAX_HIDDEN], unlink[:MAX_HIDDEN])

    def save(self) -> None:
        data = {"format": FORMAT, "checked": self.checked, "hidden": self.hidden,
                "unlink": [list(pair) for pair in self.unlink],
                "requests": [{**asdict(r), "app": asdict(r.app) if r.app else None} for r in self.requests]}
        self.path.parent.mkdir(parents=True, exist_ok=True)
        handle, temp = tempfile.mkstemp(dir=self.path.parent, prefix=".app-requests-")
        try:
            with os.fdopen(handle, "w", encoding="utf-8") as out:
                json.dump(data, out, ensure_ascii=False, indent=1)
            os.replace(temp, self.path)
        except BaseException:
            Path(temp).unlink(missing_ok=True)
            raise

    def add(self, request: AppRequest) -> None:
        """A request the site took: first in the list. The site answers the same id for the same name, so asking
        again moves it up."""

        old = next((r for r in self.requests if r.id == request.id), None)
        if old is not None and old.is_answered and not request.is_answered:
            request = replace(old, asked=request.asked, note=request.note or old.note, account=request.account)
        self.requests = [request] + [r for r in self.requests if r.id != request.id]
        del self.requests[MAX_KEPT:]
        self.hidden = [i for i in self.hidden if i != request.id]
        self.unlink = [pair for pair in self.unlink if pair[0] != request.id]

    def remove(self, request_id: str) -> AppRequest | None:
        """Off the list, and the account does not bring it back; one the account keeps is to be taken off it too
        (unlink). Returns the request, for Undo (restore)."""

        request = next((r for r in self.requests if r.id == request_id), None)
        self.requests = [r for r in self.requests if r.id != request_id]
        self.hidden = ([request_id] + [i for i in self.hidden if i != request_id])[:MAX_HIDDEN]
        email = (request.account or request.linked) if request is not None else ""
        if email:
            self.unlink = ([(request_id, email)] + [p for p in self.unlink if p[0] != request_id])[:MAX_HIDDEN]
        return request

    def restore(self, request: AppRequest, index: int) -> None:
        """Undo of remove: back at its place, nothing to take off the account."""

        self.requests = [r for r in self.requests if r.id != request.id]
        self.requests.insert(max(0, min(index, len(self.requests))), request)
        self.hidden = [i for i in self.hidden if i != request.id]
        self.unlink = [pair for pair in self.unlink if pair[0] != request.id]

    def pending_unlink(self, email: str) -> list[str]:
        """The ids removed here that this account still keeps on the site."""

        return [request_id for request_id, owner in self.unlink if email and owner == email]

    def forgotten(self, ids: Collection[str]) -> None:
        """The site took these off the account."""

        self.unlink = [pair for pair in self.unlink if pair[0] not in ids]

    def keep_account(self, email: str) -> bool:
        """Only the requests of this account stay with the ones asked here ("": signed out, none of an account's).
        Whether any left."""

        kept = [r for r in self.requests if not r.account or r.account == email]
        changed = len(kept) != len(self.requests)
        self.requests = kept
        return changed

    def take(self, checked: Checked, now: float | None = None) -> list[AppRequest]:
        """The site's answers, and the account's requests this computer did not list yet (newest first by when they
        were asked); returns the requests answered just now, the account's that came with an answer among them."""

        now = time.time() if now is None else now
        if checked.complete and checked.email:
            # Taken off the account on another computer: it leaves this one too.
            kept = {r.id for r in checked.account}
            self.requests = [r for r in self.requests
                             if r.id in kept or checked.email not in (r.account, r.linked)]
        known = {r.id for r in self.requests} | set(self.hidden)
        joined = [r if not r.is_answered else replace(r, answered=now, seen=False)
                  for r in checked.account if r.account and r.id not in known]
        if joined:
            self.requests = sorted(self.requests + joined, key=lambda r: -r.asked)[:MAX_KEPT]
        fresh = [r for r in joined if r.is_answered and r in self.requests]
        fresh += self.apply(checked.answers, now=now)
        self._take_comments(checked.public)
        return fresh

    def _take_comments(self, public: Mapping[str, int | None]) -> None:
        """How many comments each public request has now; the ones that got more since the last answer are commented
        (told once, at login)."""

        updated = []
        self.commented = []
        for request in self.requests:
            if request.id in public:
                listed, count = public[request.id] is not None, public[request.id] or 0
                new = replace(request, listed=listed, comments=count, comments_seen=min(request.comments_seen, count))
                if count > request.comments and new.new_comments:
                    self.commented.append(new)
                request = new
            updated.append(request)
        self.requests = updated

    def saw_comments(self, request_id: str, count: int) -> bool:
        """The person opened the request's page, which shows this many comments. Whether that changed anything."""

        old = self.requests
        self.requests = [replace(r, listed=True, comments=count, comments_seen=count) if r.id == request_id else r
                         for r in old]
        return self.requests != old

    def news(self) -> int:
        """The requests with an answer or comments the person has not seen."""

        return sum(1 for r in self.requests if (r.is_answered and not r.seen) or r.new_comments)

    def waiting(self) -> list[AppRequest]:
        return [r for r in self.requests if r.state == "searching"]

    def unseen(self) -> list[AppRequest]:
        return [r for r in self.requests if r.is_answered and not r.seen]

    def mark_seen(self) -> bool:
        if not self.unseen():
            return False
        self.requests = [replace(r, seen=True) if r.is_answered else r for r in self.requests]
        return True

    def apply(self, statuses: Mapping[str, tuple[str, FoundApp | None]], now: float | None = None) -> list[AppRequest]:
        """The site's answers; returns the requests answered just now (found, or no Linux version)."""

        now = time.time() if now is None else now
        fresh: list[AppRequest] = []
        updated = []
        for request in self.requests:
            status = statuses.get(request.id)
            if status is None:
                updated.append(request)
                continue
            state, app = status
            if state == request.state and app == request.app:
                updated.append(request)
                continue
            new = replace(request, state=state, app=app if state == "found" else None)
            if state in ANSWERED and request.state != state:
                new = replace(new, answered=now, seen=False)
                fresh.append(new)
            updated.append(new)
        self.requests = updated
        self.checked = now
        return fresh


# --- The site -------------------------------------------------------------------------------------------------------

def _user_agent() -> str:
    from . import problem

    return f"CaramOS-App-Center/{problem._version()}"


def _http(url: str, body: dict | None = None, token: str = "", method: str = "") -> object:
    """token: the VNLF account's access token, signed in. The site takes a token it cannot use as signed out.
    method: DELETE; else POST with a body, GET without."""

    data = json.dumps(body).encode() if body is not None else None
    headers = {"Accept": "application/json", "User-Agent": _user_agent()}
    if data is not None:
        headers["Content-Type"] = "application/json"
    if token:
        headers["Authorization"] = f"Bearer {token}"
    request = urllib.request.Request(url, data=data, method=method or ("POST" if data is not None else "GET"),
                                     headers=headers)
    try:
        with urllib.request.urlopen(request, timeout=TIMEOUT) as response:
            answer = response.read(MAX_ANSWER_BYTES + 1)
    except urllib.error.HTTPError as exc:
        raise RequestError("rate-limited" if exc.code == 429 else "refused", f"HTTP {exc.code}") from exc
    except (urllib.error.URLError, OSError) as exc:
        raise RequestError("network", str(exc) or type(exc).__name__) from exc
    if len(answer) > MAX_ANSWER_BYTES:
        raise RequestError("refused", "answer too large")
    try:
        return json.loads(answer)
    except ValueError as exc:
        raise RequestError("refused", "not JSON") from exc


def request_body(name: str, note: str = "") -> dict:
    """Exactly what is sent: the name, and the note when there is one."""

    body = {"name": clean_name(name)}
    if clean_note(note):
        body["note"] = clean_note(note)
    return body


def _ask(http: Callable[..., object], url: str, body: dict | None, token: str) -> object:
    """The token goes along only when there is one."""

    return http(url, body, token) if token else http(url, body)


def send(name: str, note: str = "", *, http: Callable[..., object] = _http, now: float | None = None,
         token: str = "", account: str = "") -> AppRequest:
    """token (and the account's email): signed in, the site keeps the request with the account too, and the request
    says so (linked). The request is this computer's either way."""

    if not name_ok(name):
        raise RequestError("refused", "name too short")
    answer = _ask(http, f"{api_base()}/app-requests", request_body(name, note), token)
    raw = answer.get("request") if isinstance(answer, Mapping) else None
    request = _request({**raw, "name": name, "note": note}) if isinstance(raw, Mapping) else None
    if request is None:
        raise RequestError("refused", "unexpected answer")
    if request.state == "found" and request.app is None:
        request = replace(request, state="searching")   # found, but no page this computer can show: ask later
    linked = account if token and account and isinstance(answer, Mapping) and answer.get("linked") is True else ""
    return replace(request, asked=time.time() if now is None else now, seen=True, linked=linked)


def _utc(text: object) -> float:
    """The site's "YYYY-MM-DD HH:MM:SS" (UTC) as seconds since 1970; 0 when it is not one."""

    try:
        return float(calendar.timegm(time.strptime(str(text), "%Y-%m-%d %H:%M:%S")))
    except (ValueError, OverflowError):
        return 0.0


def check(ids: list[str], *, http: Callable[..., object] = _http, token: str = "", account: str = "") -> Checked:
    """What became of these requests, by id; ids the site does not know are left out. Signed in (token, and the
    account's email to mark them with), the account's requests come too, with their names."""

    ids = [i for i in ids if ID_RE.fullmatch(i)][:MAX_IDS]
    signed_in = bool(token and account)
    if not ids and not signed_in:
        return Checked()
    url = f"{api_base()}/app-requests/status?" + urllib.parse.urlencode({"ids": ",".join(ids)})
    answer = _ask(http, url, None, token if signed_in else "")
    rows = answer.get("requests") if isinstance(answer, Mapping) else None
    if not isinstance(rows, list):
        raise RequestError("refused", "unexpected answer")
    answers: dict[str, tuple[str, FoundApp | None]] = {}
    public: dict[str, int | None] = {}
    mine: list[AppRequest] = []
    for row in rows:
        if not isinstance(row, Mapping) or not isinstance(row.get("id"), str) or row.get("state") not in STATES:
            continue
        request_id, state, name = row["id"], row["state"], row.get("name")
        ours = signed_in and ID_RE.fullmatch(request_id) is not None and isinstance(name, str) and name_ok(name)
        if request_id not in ids and not ours:
            continue
        app = _found_app(row.get("app")) if state == "found" else None
        if isinstance(row.get("listed"), bool):
            count = row.get("comments")
            public[request_id] = (count if isinstance(count, int) and count > 0 else 0) if row["listed"] else None
        if ours:
            # Found, but no page this computer can show: listed as being looked for, asked again later (as send does).
            mine.append(AppRequest(id=request_id, name=clean_name(name), asked=_utc(row.get("asked_at")),
                                   state="searching" if state == "found" and app is None else state, app=app,
                                   account=account))
        if state == "found" and app is None:
            continue   # found, but no page this computer can show: ask again later
        answers[request_id] = (state, app)
    account_rows = sum(1 for row in rows if isinstance(row, Mapping) and "name" in row)
    return Checked(answers, tuple(mine), email=account if signed_in else "",
                   complete=signed_in and account_rows < MAX_IDS, public=public)


def forget_all(ids: list[str], *, http: Callable[..., object] = _http, token: str = "") -> list[str]:
    """Take these requests off the signed-in account (the site's link to the member goes; the request stays for the
    others who asked). Returns the ids done, the ones the site refused among them (it does not know them: nothing to
    take off); a network error or a token the site turned down stops and keeps the rest for the next time."""

    done: list[str] = []
    if not token:
        return done
    for request_id in ids:
        if not ID_RE.fullmatch(request_id):
            continue
        try:
            http(f"{api_base()}/app-requests/{request_id}/account", None, token, method="DELETE")
        except RequestError as error:
            if error.kind != "refused" or str(error) == "HTTP 401":   # 401: the token is no good, try again later
                break
        done.append(request_id)
    return done


def statuses(ids: list[str], *, http: Callable[..., object] = _http) -> dict[str, tuple[str, FoundApp | None]]:
    """What became of these requests, by id, signed out."""

    return check(ids, http=http).answers


def _texts(raw: object, clean: Callable[[str], str], most: int) -> tuple[str, ...]:
    if not isinstance(raw, list):
        return ()
    return tuple(text for text in (clean(item) for item in raw if isinstance(item, str)) if text)[:most]


def asked_ids(store: Store) -> list[str]:
    """The requests to ask about: the ones still waiting, and the found ones (an app's page can change)."""

    return [r.id for r in store.requests if r.state in ("searching", "found")]


def refresh(store: Store, *, http: Callable[..., object] = _http, now: float | None = None, token: str = "",
            account: str = "") -> list[AppRequest]:
    """Ask the site about the requests (signed in: the account's too), save, and return the ones answered just
    now."""

    ids = asked_ids(store)
    if not ids and not (token and account):
        return []
    if token and account and (pending := store.pending_unlink(account)):
        store.forgotten(forget_all(pending, http=http, token=token))
    fresh = store.take(check(ids, http=http, token=token, account=account), now=now)
    store.save()
    return fresh


# --- At login -------------------------------------------------------------------------------------------------------

def recently_checked(store: Store, seconds: int, now: float | None = None) -> bool:
    now = time.time() if now is None else now
    return store.checked > 0 and 0 <= now - store.checked < seconds   # 0: never asked


def due(store: Store, now: float | None = None, signed_in: bool = False) -> bool:
    """signed_in: the account may have requests from other computers, so it is asked even with none waiting here."""

    return (bool(store.waiting()) or signed_in) and not recently_checked(store, LOGIN_EVERY, now)


def notice_text(fresh: list[AppRequest]) -> tuple[str, str]:
    """The notification's title and body for the requests answered just now."""

    from .i18n import _, ngettext

    found = [r for r in fresh if r.state == "found"]
    if len(fresh) == 1:
        request = fresh[0]
        if found:
            return (_("%s is in the App Center now") % request.name,
                    _("The app you asked for was found. Open the App Center to install it."))
        return (_("No Linux version of %s yet") % request.name,
                _("The app you asked for has no version for CaramOS for now."))
    title = ngettext("%d app you asked for has an answer", "%d apps you asked for have an answer",
                     len(fresh)) % len(fresh)
    return title, ", ".join(r.name for r in fresh[:5])


def comments_text(commented: list[AppRequest]) -> tuple[str, str]:
    """The notification's title and body for the requests people commented on."""

    from .i18n import _, ngettext

    if len(commented) == 1:
        request = commented[0]
        title = ngettext("%(count)d new comment about %(app)s", "%(count)d new comments about %(app)s",
                         request.new_comments) % {"count": request.new_comments, "app": request.name}
        return title, _("Someone wrote about the app you asked for. Open the App Center to read it.")
    title = ngettext("New comments about %d app you asked for", "New comments about %d apps you asked for",
                     len(commented)) % len(commented)
    return title, ", ".join(r.name for r in commented[:5])


def at_login(*, store: Store | None = None, http: Callable[..., object] = _http,
             notify: Callable[[str, str], None] | None = None, wait_network: Callable[[], bool] | None = None,
             signed_in: Callable[[], object] | None = None, reports=None) -> int:
    """Run in its own process at login (caramos-app-center --first-run starts it): ask about the waiting requests (and,
    signed in, the account's) and the install reports still waiting for the team (app_reports.py), each at most
    every LOGIN_EVERY, and tell the person about new answers. signed_in(): the account with a good token
    (account.signed_in_now, which renews it); when it cannot be renewed, this computer's are asked without it, and the
    window signs out. reports: the install reports' store."""

    from . import account as accounts, app_reports

    store = store or Store.load()
    reports = reports or app_reports.ReportStore.load()
    kept = accounts.load()
    email = kept.email if kept is not None else ""
    for known in (store, reports):
        if known.keep_account(email):
            try:
                known.save()
            except OSError:
                pass
    asks = due(store, signed_in=kept is not None)
    tells = app_reports.due(reports, signed_in=kept is not None)
    if not asks and not tells:
        return 0
    if wait_network is not None and not wait_network():
        return 0
    token = ""
    if kept is not None:
        try:
            member = (signed_in or accounts.signed_in_now)()
        except accounts.AccountError:
            member = None
        if member is not None and getattr(member, "email", "") == email:
            token = member.token
    signed = {"token": token, "account": email if token else ""}
    # Run as a module, this file is __main__ and app_reports has its own copy of it: both kinds of RequestError.
    failures = (RequestError, app_reports.RequestError, OSError)
    notices = []
    if asks:
        try:
            fresh = refresh(store, http=http, **signed)
        except failures:
            fresh = []
        if fresh:
            notices.append(notice_text(fresh))
        told = {r.id for r in fresh}
        if commented := [r for r in store.commented if r.id not in told]:
            notices.append(comments_text(commented))
    if tells:
        try:
            news = app_reports.refresh(reports, http=http, **signed)
        except failures:
            news = []
        if news:
            notices.append(app_reports.notice_text(news))
    if len(notices) > 1:
        from .i18n import _

        notices = [(_("News in Ask for an app"), "; ".join(title for title, _body in notices))]
    if notices:
        (notify or _notify)(*notices[0])
    return 0


def _wait_network(tries: int = 12, pause: float = 10.0) -> bool:
    """Up to two minutes for a connection after login: Wi-Fi often comes after the session."""

    import socket

    host = urllib.parse.urlsplit(api_base()).hostname or ""
    for attempt in range(tries):
        try:
            socket.getaddrinfo(host, 443)
            return True
        except OSError:
            if attempt + 1 < tries:
                time.sleep(pause)
    return False


def _notify(title: str, body: str) -> None:
    """A desktop notification; a click opens the "Ask for an app" section."""

    import shutil
    import subprocess

    tool = shutil.which("notify-send")
    if tool is None:
        return
    from .i18n import _

    try:
        result = subprocess.run([tool, "--app-name", _("CaramOS App Center"), "--icon", "caramos-app-center",
                                 "--action", "default=" + _("Open"), "--wait", title, body],
                                capture_output=True, text=True, timeout=12 * 60 * 60)
    except (OSError, subprocess.SubprocessError):
        return
    if result.stdout.strip() == "default":
        subprocess.Popen(["caramos-app-center", "--page", "requests"], start_new_session=True,
                         stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


def start_login_check() -> None:
    """From caramos-app-center --first-run: the check runs in its own process, so the picker (or nothing) goes on."""

    import subprocess
    import sys

    from . import account, app_reports

    signed_in = account.account_file().exists()
    if not due(Store.load(), signed_in=signed_in) and \
            not app_reports.due(app_reports.ReportStore.load(), signed_in=signed_in):
        return
    try:
        subprocess.Popen([sys.executable, "-m", "caramos_app_center.app_requests", "--at-login"],
                         start_new_session=True, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                         stderr=subprocess.DEVNULL)
    except OSError:
        pass


if __name__ == "__main__":
    import sys

    if sys.argv[1:] == ["--at-login"]:
        sys.exit(at_login(wait_network=_wait_network))
    sys.exit(2)
