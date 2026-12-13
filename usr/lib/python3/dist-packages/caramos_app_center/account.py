"""The member's VNLF account (VNLF ID, id.vietnamlinuxfamily.net, owner 2026-12-12): one sign-in in the App Center,
for what needs a member: suggesting an app for someone's "Ask for an app" request (Help others find), keeping the app
list (Back up apps) in the account, and the person's own "Ask for an app" requests, which follow the account to their
other computers (app_requests.py). It is the same account as the VNLF community (vietnamlinuxfamily.net) and the
apps site.

The person types the email (or username) and the password in the App Center's own window (the owner's choice); they go
to VNLF ID once, with the OAuth password grant, and are never kept. Google and Discord open the web browser instead: it
signs in at VNLF ID and comes back to a one-time address on 127.0.0.1 (RFC 8252, with PKCE). Either way VNLF ID gives an
access token for 15 minutes, which the apps site takes, and a refresh token, traded for new ones when the access token
runs out. Both are kept in ~/.config/caramos-app-center/account.json, readable by this user only. Signing out gives the
refresh token back to VNLF ID and deletes the file.

Without GTK, so the tests can use it.
"""

from __future__ import annotations

import base64
import contextlib
import fcntl
import hashlib
import hmac
import html
from http.server import BaseHTTPRequestHandler, HTTPServer
import json
import os
import secrets
import tempfile
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Callable, Mapping
from dataclasses import asdict, dataclass
from pathlib import Path

from . import app_requests
from .app_requests import ID_RE, SITE, SLUG_RE

TIMEOUT = 20
MAX_ANSWER_BYTES = 512 * 1024
EMAIL_MAX = 254
LOGIN_MAX = 320
NAME_MAX = 80
LABEL_MAX = 80
RENEW_BEFORE = 60           # seconds before the access token runs out that it is renewed
BROWSER_WAIT = 10 * 60      # seconds the App Center waits for the browser
ISSUER = "https://id.vietnamlinuxfamily.net"
ISSUER_OVERRIDE = "CARAMOS_APP_CENTER_VNLF_ISSUER"
CLIENT_ID = "caramos-app-center"
SCOPE = "openid email profile offline_access"
SUBMIT_URL = f"{SITE}/submit"
FORMAT = 2

# What failed, for the person: "network" (no connection), "wrong" (name or password), "expired" (sign in again),
# "unverified" (the email is not confirmed yet), "rate-limited" (too many), "unavailable" (VNLF ID cannot check an old
# VNLF password just now), "browser" (this account must finish in the browser: an email to confirm first),
# "cancelled", "not-found", "refused" (anything else).
KINDS = ("network", "wrong", "expired", "unverified", "rate-limited", "unavailable", "browser", "cancelled",
         "not-found", "refused")


class AccountError(Exception):
    def __init__(self, kind: str, detail: str = "") -> None:
        super().__init__(detail or kind)
        self.kind = kind


@dataclass(frozen=True)
class Account:
    token: str            # the access token, for the apps site
    email: str
    name: str
    verified: bool = False
    saved: float = 0.0    # when VNLF ID gave these tokens, seconds since 1970
    refresh: str = ""
    expires: float = 0.0  # when the access token runs out
    username: str = ""


@dataclass(frozen=True)
class Backup:
    """One app list kept in the account (its content is fetched only to install from it)."""

    id: str
    label: str            # the computer's name when it was saved
    app_count: int
    edition: str
    caramos: str
    created: str          # "YYYY-MM-DD HH:MM:SS", UTC, as the site keeps it
    auto: bool = False    # saved by "Back up automatically": the computer's one automatic backup
    device: str = ""      # the hash of the computer that saved it (auto_backup.device_id); "" when not known


def issuer(environ: Mapping[str, str] | None = None) -> str:
    env = os.environ if environ is None else environ
    override = (env.get(ISSUER_OVERRIDE) or "").rstrip("/")
    return override if override.startswith(("https://", "http://")) else ISSUER


def vnlf_url(path: str) -> str:
    """A page of VNLF ID: /register, /forgot, /account."""

    return f"{issuer()}{path}"


# --- The file -------------------------------------------------------------------------------------------------------

def account_file(environ: Mapping[str, str] | None = None) -> Path:
    return app_requests.store_file(environ).with_name("account.json")


def load(path: Path | None = None) -> Account | None:
    path = path or account_file()
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if not isinstance(raw, Mapping) or raw.get("format") != FORMAT:
        return None      # format 1 held the apps site's own token, from before VNLF ID: sign in again
    texts = {key: raw.get(key) for key in ("token", "email", "name", "refresh", "username")}
    if not all(isinstance(v, str) for v in texts.values()) or not all(texts[k] for k in ("token", "email", "refresh")):
        return None
    number = lambda key: float(raw[key]) if isinstance(raw.get(key), (int, float)) else 0.0
    return Account(token=texts["token"], email=texts["email"], name=texts["name"], verified=raw.get("verified") is True,
                   saved=number("saved"), refresh=texts["refresh"], expires=number("expires"),
                   username=texts["username"])


def save(account: Account, path: Path | None = None) -> None:
    """Write the file atomically, readable by this user only."""

    path = path or account_file()
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, temp = tempfile.mkstemp(prefix=".account-", dir=path.parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            json.dump({"format": FORMAT, **asdict(account)}, handle)
        os.chmod(temp, 0o600)
        os.replace(temp, path)
    except BaseException:
        Path(temp).unlink(missing_ok=True)
        raise


def forget(path: Path | None = None) -> None:
    (path or account_file()).unlink(missing_ok=True)


@contextlib.contextmanager
def renewing(path: Path | None = None):
    """One renewal at a time among the App Center's processes (the window, and the login check of "Ask for an app",
    which runs in its own): VNLF ID takes each refresh token once, so the second must use what the first got."""

    lock = (path or account_file()).with_name(".account.lock")
    lock.parent.mkdir(parents=True, exist_ok=True)
    fd = os.open(lock, os.O_RDWR | os.O_CREAT, 0o600)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        yield
    finally:
        os.close(fd)     # closing lets the lock go


def newest(current: Account, path: Path | None = None) -> Account:
    """current, or the same account with the newer tokens the file holds: another process renewed them meanwhile."""

    kept = load(path)
    if kept is not None and kept.email == current.email and kept.saved > current.saved:
        return kept
    return current



# --- The web --------------------------------------------------------------------------------------------------------

Http = Callable[..., object]


def _http(method: str, url: str, body: dict | None = None, token: str = "", form: bool = False) -> object:
    """JSON to the apps site; form=True: an OAuth form to VNLF ID, whose errors are {"error": ...}."""

    if body is None:
        data = None
    elif form:
        data = urllib.parse.urlencode(body).encode()
    else:
        data = json.dumps(body).encode()
    headers = {"Accept": "application/json", "User-Agent": app_requests._user_agent()}
    if data is not None:
        headers["Content-Type"] = "application/x-www-form-urlencoded" if form else "application/json"
    if token:
        headers["Authorization"] = f"Bearer {token}"
    request = urllib.request.Request(url, data=data, method=method, headers=headers)
    try:
        with urllib.request.urlopen(request, timeout=TIMEOUT) as response:
            answer = response.read(MAX_ANSWER_BYTES + 1)
    except urllib.error.HTTPError as exc:
        code = ""
        try:
            raw = json.loads(exc.read(4096) or b"{}")
            code = raw.get("error" if form else "code", "") if isinstance(raw, Mapping) else ""
        except (OSError, ValueError):
            pass
        code = code if isinstance(code, str) else ""
        raise AccountError(_oauth_kind(exc.code, code) if form else _error_kind(exc.code, code, token),
                           f"HTTP {exc.code} {code}".strip()) from exc
    except (urllib.error.URLError, OSError) as exc:
        raise AccountError("network", str(exc) or type(exc).__name__) from exc
    if len(answer) > MAX_ANSWER_BYTES:
        raise AccountError("refused", "answer too large")
    if not answer.strip():
        return {}
    try:
        return json.loads(answer)
    except ValueError as exc:
        raise AccountError("refused", "not JSON") from exc


def _error_kind(status: int, code: str, token: str) -> str:
    """The apps site's answers."""

    if status == 401:
        if code:
            return "refused"     # e.g. the email belongs to another account there
        return "expired" if token else "wrong"
    if status == 403 and code == "email_unverified":
        return "unverified"
    if status == 429:
        return "rate-limited"
    if status == 404:
        return "not-found"
    return "refused"


def _oauth_kind(status: int, error: str) -> str:
    """VNLF ID's token endpoint (docs/design.md of vnlf-id): invalid_grant, too_many_attempts, temporarily_unavailable,
    interaction_required."""

    return {"invalid_grant": "wrong", "interaction_required": "browser", "too_many_attempts": "rate-limited",
            "temporarily_unavailable": "unavailable"}.get(error, "rate-limited" if status == 429 else "refused")


def _url(path: str) -> str:
    return f"{app_requests.api_base()}{path}"


def _claims(id_token: object) -> Mapping:
    """The id token's claims. It came straight from VNLF ID's token endpoint over TLS, so its signature is not checked
    (OpenID Connect Core 3.1.3.7); its issuer and audience are."""

    try:
        part = str(id_token).split(".")[1]
        claims = json.loads(base64.urlsafe_b64decode(part + "=" * (-len(part) % 4)))
    except (IndexError, ValueError):
        raise AccountError("refused", "bad id token") from None
    audience = claims.get("aud") if isinstance(claims, Mapping) else None
    if not isinstance(claims, Mapping) or claims.get("iss") != issuer() or \
            not (audience == CLIENT_ID or (isinstance(audience, list) and CLIENT_ID in audience)):
        raise AccountError("refused", "id token for someone else")
    return claims


def _from_tokens(answer: object, now: float | None) -> Account:
    if not isinstance(answer, Mapping):
        raise AccountError("refused", "unexpected answer")
    access, refresh, lasts = answer.get("access_token"), answer.get("refresh_token"), answer.get("expires_in")
    if not isinstance(access, str) or not access or not isinstance(refresh, str) or not refresh:
        raise AccountError("refused", "no tokens")
    claims = _claims(answer.get("id_token"))
    email = claims.get("email")
    if not isinstance(email, str) or "@" not in email:
        raise AccountError("refused", "no email")
    text = lambda key, most: " ".join(claims[key].split())[:most] if isinstance(claims.get(key), str) else ""
    now = time.time() if now is None else now
    return Account(token=access, email=email[:EMAIL_MAX], name=text("name", NAME_MAX),
                   verified=claims.get("email_verified") is True, saved=now, refresh=refresh,
                   expires=now + (lasts if isinstance(lasts, (int, float)) and lasts > 0 else 300),
                   username=text("preferred_username", NAME_MAX))


def login_ok(text: str) -> bool:
    """An email or a username: something to send, without spaces."""

    text = text.strip()
    return 0 < len(text) <= LOGIN_MAX and not any(c.isspace() for c in text)


def sign_in(login: str, password: str, *, http: Http = _http, now: float | None = None) -> Account:
    if not login_ok(login) or not password:
        raise AccountError("wrong", "no name or password")
    form = {"grant_type": "password", "client_id": CLIENT_ID, "username": login.strip(), "password": password,
            "scope": SCOPE}
    return _from_tokens(http("POST", f"{issuer()}/token", form, form=True), now)


def refreshed(account: Account, *, http: Http = _http, now: float | None = None, force: bool = False) -> Account:
    """The account with new tokens when the access token runs out within a minute (or force). A refresh token VNLF ID
    no longer takes (signed out elsewhere, or a month unused) raises AccountError("expired")."""

    now = time.time() if now is None else now
    if not force and account.expires - now > RENEW_BEFORE:
        return account
    form = {"grant_type": "refresh_token", "client_id": CLIENT_ID, "refresh_token": account.refresh}
    try:
        return _from_tokens(http("POST", f"{issuer()}/token", form, form=True), now)
    except AccountError as error:
        if error.kind in ("wrong", "refused", "browser"):
            raise AccountError("expired", str(error)) from error
        raise


def signed_in_now(path: Path | None = None, *, http: Http = _http, now: float | None = None) -> Account | None:
    """For a process without the window (the login check): the account with an access token good for a while,
    renewed and kept when it runs out; None signed out. AccountError("expired") when VNLF ID no longer takes the
    refresh token (the window signs out then)."""

    with renewing(path):
        current = load(path)
        if current is None:
            return None
        fresh = refreshed(current, http=http, now=now)
        if fresh is not current:
            save(fresh, path)
        return fresh


def revoke(account: Account, *, http: Http = _http) -> None:
    """Give the refresh token back to VNLF ID (RFC 7009), when it can be reached."""

    try:
        http("POST", f"{issuer()}/revoke", {"token": account.refresh, "token_type_hint": "refresh_token",
                                             "client_id": CLIENT_ID}, form=True)
    except AccountError:
        pass


def sign_out(account: Account, *, http: Http = _http, path: Path | None = None) -> None:
    """Forget the account here, then give its refresh token back."""

    forget(path)
    revoke(account, http=http)


def resend_email(account: Account, *, http: Http = _http, locale: str = "vi") -> bool:
    """Ask VNLF ID to send the confirmation email again; True when the email turns out to be confirmed already. One
    went in the last 5 minutes: AccountError("rate-limited")."""

    lang = "en" if locale.startswith("en") else "vi"
    answer = http("POST", f"{issuer()}/api/resend-verify?lang={lang}", None, account.token)
    if not isinstance(answer, Mapping):
        raise AccountError("refused", "unexpected answer")
    if answer.get("email_verified") is True:
        return True
    if answer.get("sent") is not True:
        raise AccountError("rate-limited", "one went a moment ago")
    return False


# --- Google and Discord: the browser --------------------------------------------------------------------------------

DONE_PAGE = {
    "vi": ("Đã đăng nhập", "Bạn đã đăng nhập vào App Center. Có thể đóng thẻ này và quay lại App Center."),
    "en": ("Signed in", "You are signed in to the App Center. You can close this tab and go back to it."),
}
FAILED_PAGE = {
    "vi": ("Chưa đăng nhập được", "App Center chưa nhận được đăng nhập. Quay lại App Center để thử lại."),
    "en": ("Not signed in", "The App Center did not get the sign-in. Go back to the App Center to try again."),
}


def _page(text: tuple[str, str], locale: str) -> bytes:
    title, body = (html.escape(part) for part in text)
    return (f'<!doctype html><html lang="{locale}"><meta charset="utf-8"><meta name="viewport" '
            f'content="width=device-width"><title>{title}</title><body style="font:16px/1.5 system-ui,sans-serif;'
            f'max-width:32rem;margin:15vh auto;padding:0 1.5rem"><h1 style="font-size:1.5rem">{title}</h1>'
            f'<p>{body}</p></body></html>').encode()


def browser_sign_in(provider: str | None, *, locale: str = "vi", open_url: Callable[[str], None],
                    http: Http = _http, now: float | None = None, cancel: threading.Event | None = None,
                    wait: float = BROWSER_WAIT) -> Account:
    """Sign in in the web browser: provider "google" or "discord" goes straight there; None shows VNLF ID's own page
    (for an account that must confirm its email first). Blocks until the browser comes back, cancel is set, or wait
    seconds pass; run it in a thread."""

    lang = "en" if locale.startswith("en") else "vi"
    verifier = secrets.token_urlsafe(48)
    challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).decode().rstrip("=")
    state = secrets.token_urlsafe(24)
    got: dict[str, str] = {}

    class Callback(BaseHTTPRequestHandler):
        def do_GET(self) -> None:          # noqa: N802 (the stdlib's name)
            url = urllib.parse.urlsplit(self.path)
            if url.path != "/callback" or got:
                self.send_error(404)
                return
            query = dict(urllib.parse.parse_qsl(url.query))
            got.update(query or {"error": "empty"})
            good = hmac.compare_digest(query.get("state", ""), state) and query.get("iss", issuer()) == issuer() \
                and "code" in query
            page = _page((DONE_PAGE if good else FAILED_PAGE)[lang], lang)
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Cache-Control", "no-store")
            self.send_header("Content-Length", str(len(page)))
            self.end_headers()
            self.wfile.write(page)

        def log_message(self, *args) -> None:
            pass

    server = HTTPServer(("127.0.0.1", 0), Callback)
    server.timeout = 0.25
    try:
        redirect = f"http://127.0.0.1:{server.server_address[1]}/callback"
        query = {"response_type": "code", "client_id": CLIENT_ID, "redirect_uri": redirect, "scope": SCOPE,
                 "state": state, "code_challenge": challenge, "code_challenge_method": "S256", "ui_locales": lang}
        if provider:
            query["provider"] = provider
        open_url(f"{issuer()}/authorize?{urllib.parse.urlencode(query)}")
        end = time.monotonic() + wait
        while not got:
            if (cancel is not None and cancel.is_set()) or time.monotonic() > end:
                raise AccountError("cancelled", "no answer from the browser")
            server.handle_request()
    finally:
        server.server_close()
    if not hmac.compare_digest(got.get("state", ""), state) or got.get("iss", issuer()) != issuer():
        raise AccountError("refused", "an answer that is not ours")
    if "code" not in got:
        raise AccountError("cancelled" if got.get("error") == "access_denied" else "refused", got.get("error", ""))
    form = {"grant_type": "authorization_code", "client_id": CLIENT_ID, "code": got["code"], "redirect_uri": redirect,
            "code_verifier": verifier}
    return _from_tokens(http("POST", f"{issuer()}/token", form, form=True), now)


def suggest(account: Account, request_id: str, app_slug: str, *, http: Http = _http) -> None:
    """Suggest the site's app app_slug for someone's open request (moderators answer from the suggestions)."""

    if not ID_RE.fullmatch(request_id) or not SLUG_RE.fullmatch(app_slug):
        raise AccountError("refused", "bad id")
    http("POST", _url(f"/installers/requests/{request_id}/suggest"), {"app_id": app_slug}, account.token)


# --- Backups --------------------------------------------------------------------------------------------------------

def _backup(raw: object) -> Backup | None:
    if not isinstance(raw, Mapping) or not isinstance(raw.get("id"), str) or not ID_RE.fullmatch(raw["id"]):
        return None
    text = lambda key, most=64: " ".join(str(raw.get(key) or "").split())[:most]
    count = raw.get("app_count")
    device = raw.get("device")
    return Backup(id=raw["id"], label=text("label", LABEL_MAX), app_count=count if isinstance(count, int) else 0,
                  edition=text("edition"), caramos=text("caramos"), created=text("created_at"),
                  auto=raw.get("auto") is True,
                  device=device if isinstance(device, str) and ID_RE.fullmatch(device) else "")


def backups(account: Account, *, http: Http = _http) -> list[Backup]:
    answer = http("GET", _url("/backups"), None, account.token)
    rows = answer.get("backups") if isinstance(answer, Mapping) else None
    if not isinstance(rows, list):
        raise AccountError("refused", "unexpected answer")
    return [b for b in map(_backup, rows) if b is not None]


def backup_text(account: Account, backup_id: str, *, http: Http = _http) -> str:
    """The saved app list as the text of a .caramos-apps file, for applist.parse_list."""

    if not ID_RE.fullmatch(backup_id):
        raise AccountError("not-found", "bad id")
    answer = http("GET", _url(f"/backups/{backup_id}"), None, account.token)
    content = answer.get("backup", {}).get("content") if isinstance(answer, Mapping) and \
        isinstance(answer.get("backup"), Mapping) else None
    if not isinstance(content, Mapping):
        raise AccountError("refused", "unexpected answer")
    return json.dumps(content)


def save_backup(account: Account, label: str, content: Mapping, *, app_count: int = 0, device: str = "",
                auto: bool = False, http: Http = _http) -> Backup:
    """app_count: the apps as the person sees them (applist.export_count: openssh-client and openssh-server are one),
    so the account's list says what the toast said; the site counts the items of the lists without it. device: the
    computer's hash (auto_backup.device_id), so this computer knows its own backups in the list. auto: an automatic
    backup, which needs device; the site keeps one automatic backup per computer."""

    body = {"label": " ".join(label.split())[:LABEL_MAX], "content": dict(content)}
    if app_count > 0:
        body["app_count"] = app_count
    if auto and device:
        body["auto"] = True
    if device:
        body["device"] = device
    answer = http("POST", _url("/backups"), body, account.token)
    backup = _backup(answer.get("backup")) if isinstance(answer, Mapping) else None
    if backup is None:
        raise AccountError("refused", "unexpected answer")
    return backup


def delete_backup(account: Account, backup_id: str, *, http: Http = _http) -> None:
    if not ID_RE.fullmatch(backup_id):
        raise AccountError("not-found", "bad id")
    http("DELETE", _url(f"/backups/{backup_id}"), None, account.token)


def computer_name() -> str:
    """The name the backup is saved under, so a member with two computers can tell them apart."""

    try:
        return " ".join(os.uname().nodename.split())[:LABEL_MAX]
    except OSError:
        return ""
