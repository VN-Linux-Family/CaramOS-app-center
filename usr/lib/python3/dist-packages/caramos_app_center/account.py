"""The member's account on the VNLF apps site (owner 2026-12-12): one sign-in in the App Center, for what needs a
member: suggesting an app for someone's "Ask for an app" request (Help others find), and keeping the app list
(Back up apps) in the account.

The person signs in with the email and password of their apps site account (apps.vietnamlinuxfamily.net). The password
goes to the site once and is never kept. The site answers with a token that lasts 7 days; it is kept in
~/.config/caramos-app-center/account.json, readable by this user only, and traded for a new one at most once a day
while the App Center is used, so the person stays signed in. Signing out deletes the file.

Without GTK, so the tests can use it.
"""

from __future__ import annotations

import json
import os
import tempfile
import time
import urllib.error
import urllib.request
from collections.abc import Callable, Mapping
from dataclasses import asdict, dataclass
from pathlib import Path

from . import app_requests
from .app_requests import ID_RE, SITE, SLUG_RE

TIMEOUT = 20
MAX_ANSWER_BYTES = 512 * 1024
REFRESH_EVERY = 24 * 60 * 60     # seconds between two token trades
TOKEN_DAYS = 7
EMAIL_MAX = 254
NAME_MAX = 80
LABEL_MAX = 80
REGISTER_URL = f"{SITE}/register"
FORGOT_URL = f"{SITE}/forgot-password"
SUBMIT_URL = f"{SITE}/submit"
FORMAT = 1

# What failed, for the person: "network" (no connection), "wrong" (email or password), "expired" (sign in again),
# "unverified" (the email is not confirmed yet), "rate-limited" (too many today), "not-found", "refused" (anything
# else the site said).
KINDS = ("network", "wrong", "expired", "unverified", "rate-limited", "not-found", "refused")


class AccountError(Exception):
    def __init__(self, kind: str, detail: str = "") -> None:
        super().__init__(detail or kind)
        self.kind = kind


@dataclass(frozen=True)
class Account:
    token: str
    email: str
    name: str
    verified: bool = False
    saved: float = 0.0     # when the site gave this token, seconds since 1970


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
        return None
    token, email, name = raw.get("token"), raw.get("email"), raw.get("name")
    if not all(isinstance(v, str) and v for v in (token, email)) or not isinstance(name, str):
        return None
    saved = raw.get("saved")
    saved = float(saved) if isinstance(saved, (int, float)) else 0.0
    if saved + TOKEN_DAYS * 24 * 60 * 60 < time.time():
        return None      # the token ran out: sign in again
    return Account(token=token, email=email, name=name, verified=raw.get("verified") is True, saved=saved)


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


# --- The site -------------------------------------------------------------------------------------------------------

Http = Callable[..., object]


def _http(method: str, url: str, body: dict | None = None, token: str = "") -> object:
    data = json.dumps(body).encode() if body is not None else None
    headers = {"Accept": "application/json", "User-Agent": app_requests._user_agent()}
    if data is not None:
        headers["Content-Type"] = "application/json"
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
            code = raw.get("code", "") if isinstance(raw, Mapping) else ""
        except (OSError, ValueError):
            pass
        raise AccountError(_error_kind(exc.code, code, token), f"HTTP {exc.code}") from exc
    except (urllib.error.URLError, OSError) as exc:
        raise AccountError("network", str(exc) or type(exc).__name__) from exc
    if len(answer) > MAX_ANSWER_BYTES:
        raise AccountError("refused", "answer too large")
    try:
        return json.loads(answer)
    except ValueError as exc:
        raise AccountError("refused", "not JSON") from exc


def _error_kind(status: int, code: str, token: str) -> str:
    if status == 401:
        return "expired" if token else "wrong"
    if status == 403 and code == "email_unverified":
        return "unverified"
    if status == 429:
        return "rate-limited"
    if status == 404:
        return "not-found"
    return "refused"


def _url(path: str) -> str:
    return f"{app_requests.api_base()}{path}"


def _signed_in(answer: object, now: float | None) -> Account:
    token = answer.get("token") if isinstance(answer, Mapping) else None
    user = answer.get("user") if isinstance(answer, Mapping) else None
    if not isinstance(token, str) or not token or not isinstance(user, Mapping) or not isinstance(user.get("email"), str):
        raise AccountError("refused", "unexpected answer")
    name = user.get("display_name") if isinstance(user.get("display_name"), str) else ""
    return Account(token=token, email=user["email"][:EMAIL_MAX], name=" ".join(name.split())[:NAME_MAX],
                   verified=user.get("email_verified") is True, saved=time.time() if now is None else now)


def email_ok(text: str) -> bool:
    text = text.strip()
    return 3 <= len(text) <= EMAIL_MAX and "@" in text[1:-1] and " " not in text


def sign_in(email: str, password: str, *, http: Http = _http, now: float | None = None) -> Account:
    if not email_ok(email) or not password:
        raise AccountError("wrong", "no email or password")
    return _signed_in(http("POST", _url("/auth/login"), {"email": email.strip(), "password": password}), now)


def refreshed(account: Account, *, http: Http = _http, now: float | None = None, force: bool = False) -> Account:
    """The account with a new token when the old one is a day old (or force), so the person stays signed in. A token
    the site no longer takes raises AccountError("expired")."""

    now = time.time() if now is None else now
    if not force and now - account.saved < REFRESH_EVERY:
        return account
    return _signed_in(http("POST", _url("/auth/refresh"), {}, account.token), now)


def resend_email(account: Account, *, http: Http = _http, locale: str = "vi") -> bool:
    """Ask the site to send the confirmation email again; True when the email turns out to be confirmed already."""

    answer = http("POST", _url("/auth/resend-verification"), {"locale": locale}, account.token)
    return isinstance(answer, Mapping) and answer.get("email_verified") is True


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
    return Backup(id=raw["id"], label=text("label", LABEL_MAX), app_count=count if isinstance(count, int) else 0,
                  edition=text("edition"), caramos=text("caramos"), created=text("created_at"),
                  auto=raw.get("auto") is True)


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
                http: Http = _http) -> Backup:
    """app_count: the apps as the person sees them (applist.export_count: openssh-client and openssh-server are one),
    so the account's list says what the toast said; the site counts the items of the lists without it. device: for an
    automatic backup, the computer's hash (auto_backup.device_id); the site keeps one automatic backup per computer."""

    body = {"label": " ".join(label.split())[:LABEL_MAX], "content": dict(content)}
    if app_count > 0:
        body["app_count"] = app_count
    if device:
        body["auto"] = True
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
