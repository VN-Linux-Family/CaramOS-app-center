"""Ask for an app: the apps a person looked for in the App Center and did not find (owner 2026-12-11).

The person types the app's name, and a note if they want; the apps site (apps.vietnamlinuxfamily.net) keeps one
request per name, its moderators look for the app, and answer "found" (with the app's page and the id that installs
it) or "no Linux version". This computer keeps its own requests in a small file, asks the site what became of them when
the "Ask for an app" section opens and at login, and tells the person once an answer comes.

Help others find (owner 2026-12-12): the same section lists the apps other CaramOS users are looking for, from the
site's public list (only names a moderator let through). Suggesting an app needs an account on the site, so its
Suggest button opens the site's Community help page with that request's suggest box open.

What is sent: the name and the note, nothing else about the person or the computer. The status asks send only the
requests' ids, which the site gave back.

Without GTK, so the tests can use it.
"""

from __future__ import annotations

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
MAX_IDS = 50           # ids one status ask sends (the site's limit)
MAX_OPEN = 10          # apps others are looking for that the section lists
MAX_OPEN_NOTES = 3
MAX_OPEN_SUGGESTED = 5
HELP_PAGE = f"{SITE}/community-help"
ID_RE = re.compile(r"^[0-9a-f]{32}$")
SLUG_RE = re.compile(r"^[a-z0-9][a-z0-9-]{0,99}$")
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

    @property
    def is_answered(self) -> bool:
        return self.state in ANSWERED


@dataclass(frozen=True)
class OpenRequest:
    """An app other CaramOS users are looking for, from the site's public list."""

    id: str
    name: str
    ask_count: int = 1
    notes: tuple[str, ...] = ()       # what the askers use it for, as a moderator let through
    suggested: tuple[str, ...] = ()   # the apps members already suggested, best first

    @property
    def help_url(self) -> str:
        """The site's Community help page with this request's suggest box open."""

        return f"{HELP_PAGE}?" + urllib.parse.urlencode({"suggest": self.id})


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
    return AppRequest(id=request_id, name=clean_name(name), note=clean_note(str(raw.get("note") or "")),
                      asked=number("asked"), state=state, app=_found_app(raw.get("app")) if state == "found" else None,
                      answered=number("answered"), seen=raw.get("seen") is not False)


@dataclass
class Store:
    path: Path
    requests: list[AppRequest] = field(default_factory=list)   # newest first
    checked: float = 0.0   # when the site was last asked about them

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
        return cls(path, requests[:MAX_KEPT], float(checked) if isinstance(checked, (int, float)) else 0.0)

    def save(self) -> None:
        data = {"format": FORMAT, "checked": self.checked,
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
            request = replace(old, asked=request.asked, note=request.note or old.note)
        self.requests = [request] + [r for r in self.requests if r.id != request.id]
        del self.requests[MAX_KEPT:]

    def remove(self, request_id: str) -> None:
        self.requests = [r for r in self.requests if r.id != request_id]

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


def _http(url: str, body: dict | None = None) -> object:
    data = json.dumps(body).encode() if body is not None else None
    headers = {"Accept": "application/json", "User-Agent": _user_agent()}
    if data is not None:
        headers["Content-Type"] = "application/json"
    request = urllib.request.Request(url, data=data, method="POST" if data is not None else "GET", headers=headers)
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


def send(name: str, note: str = "", *, http: Callable[[str, dict | None], object] = _http,
         now: float | None = None) -> AppRequest:
    if not name_ok(name):
        raise RequestError("refused", "name too short")
    answer = http(f"{api_base()}/app-requests", request_body(name, note))
    raw = answer.get("request") if isinstance(answer, Mapping) else None
    request = _request({**raw, "name": name, "note": note}) if isinstance(raw, Mapping) else None
    if request is None:
        raise RequestError("refused", "unexpected answer")
    if request.state == "found" and request.app is None:
        request = replace(request, state="searching")   # found, but no page this computer can show: ask later
    return replace(request, asked=time.time() if now is None else now, seen=True)


def statuses(ids: list[str], *, http: Callable[[str, dict | None], object] = _http) -> dict[str, tuple[str, FoundApp | None]]:
    """What became of these requests, by id. Ids the site does not know are left out."""

    ids = [i for i in ids if ID_RE.fullmatch(i)][:MAX_IDS]
    if not ids:
        return {}
    answer = http(f"{api_base()}/app-requests/status?" + urllib.parse.urlencode({"ids": ",".join(ids)}), None)
    rows = answer.get("requests") if isinstance(answer, Mapping) else None
    if not isinstance(rows, list):
        raise RequestError("refused", "unexpected answer")
    result = {}
    for row in rows:
        if not isinstance(row, Mapping) or row.get("id") not in ids or row.get("state") not in STATES:
            continue
        app = _found_app(row.get("app")) if row["state"] == "found" else None
        if row["state"] == "found" and app is None:
            continue   # found, but no page this computer can show: ask again later
        result[row["id"]] = (row["state"], app)
    return result


def _texts(raw: object, clean: Callable[[str], str], most: int) -> tuple[str, ...]:
    if not isinstance(raw, list):
        return ()
    return tuple(text for text in (clean(item) for item in raw if isinstance(item, str)) if text)[:most]


def open_requests(*, http: Callable[[str, dict | None], object] = _http,
                  skip: Collection[str] = ()) -> list[OpenRequest]:
    """The apps other people are looking for, most asked first; skip: this computer's own requests."""

    answer = http(f"{api_base()}/app-requests", None)
    rows = answer.get("searching") if isinstance(answer, Mapping) else None
    if not isinstance(rows, list):
        raise RequestError("refused", "unexpected answer")
    result = []
    for row in rows:
        if not isinstance(row, Mapping):
            continue
        request_id, name = row.get("id"), row.get("name")
        if not isinstance(request_id, str) or not ID_RE.fullmatch(request_id) or request_id in skip:
            continue
        if not isinstance(name, str) or not name_ok(name):
            continue
        count = row.get("ask_count")
        suggested = [app.get("name") for app in row.get("suggested") or [] if isinstance(app, Mapping)] \
            if isinstance(row.get("suggested"), list) else []
        result.append(OpenRequest(id=request_id, name=clean_name(name),
                                  ask_count=count if isinstance(count, int) and count > 0 else 1,
                                  notes=_texts(row.get("notes"), clean_note, MAX_OPEN_NOTES),
                                  suggested=_texts(suggested, clean_name, MAX_OPEN_SUGGESTED)))
        if len(result) == MAX_OPEN:
            break
    return result


def refresh(store: Store, *, http: Callable[[str, dict | None], object] = _http,
            now: float | None = None) -> list[AppRequest]:
    """Ask the site about the requests still waiting (and the found ones: an app's page can change), save, and return
    the ones answered just now."""

    ids = [r.id for r in store.requests if r.state in ("searching", "found")]
    if not ids:
        return []
    fresh = store.apply(statuses(ids, http=http), now=now)
    store.save()
    return fresh


# --- At login -------------------------------------------------------------------------------------------------------

def due(store: Store, now: float | None = None) -> bool:
    now = time.time() if now is None else now
    recent = store.checked > 0 and 0 <= now - store.checked < LOGIN_EVERY   # 0: never asked
    return bool(store.waiting()) and not recent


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


def at_login(*, store: Store | None = None, http: Callable[[str, dict | None], object] = _http,
             notify: Callable[[str, str], None] | None = None, wait_network: Callable[[], bool] | None = None) -> int:
    """Run in its own process at login (caramos-app-center --first-run starts it): ask about the waiting requests at
    most every LOGIN_EVERY, and tell the person about new answers."""

    store = store or Store.load()
    if not due(store):
        return 0
    if wait_network is not None and not wait_network():
        return 0
    try:
        fresh = refresh(store, http=http)
    except RequestError:
        return 0
    if fresh:
        (notify or _notify)(*notice_text(fresh))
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

    if not due(Store.load()):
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
