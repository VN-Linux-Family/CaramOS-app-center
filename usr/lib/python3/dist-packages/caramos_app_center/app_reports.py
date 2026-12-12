"""Report this app (owner 2026-12-12: an app that does not install becomes a ticket on apps.vietnamlinuxfamily.net
straight away, since CaramOS installs apps its own way; then reports of every kind). Many apps install the App Center's
own way (CaramOS recipes: vendor apt, .deb, AppImage, archives, scripts, Wine; Flathub; the Ubuntu archive), so the
person can tell the team about an app: it does not install (or an update or removal fails), it does not open or runs
badly, its information is wrong, it looks like malware or a scam, it breaks copyright, or something else (KINDS). For
the two kinds about errors the report carries what the App Center knows (app_logs.py): the log of the app's latest
install, update or removal, or what the app printed when the App Center last opened it; with the system facts: the App
Center and CaramOS versions, the edition, the language, the free space in the home folder, and how the App Center
installs the app. Nothing is sent before the person presses Send in the dialog that shows all of it (ui/report.py), and
the log can be left out there. The log is cleaned on this computer first (scrub): the home folder, the user and computer
names, addresses, emails, passwords and tokens go. The apps site keeps the report for its moderators only (never public)
and answers with a status (new, being looked at, fixed, cannot be fixed) and a reply, which the "Ask for an app" section
lists (the central place for help) and the login check tells about, as it tells about the answers to requests
(app_requests.py). The computer is known to the site by a hash of its machine id made for reports only (device_id),
never the id. Signed in with the VNLF account, the report also belongs to the account, and its other computers list it
too (and the site's app pages, where the same form is). Without GTK, so the tests can use it.
"""

from __future__ import annotations

import hashlib
import ipaddress
import json
import os
import re
import shutil
import socket
import tempfile
import time
import urllib.parse
from collections.abc import Callable, Iterable, Mapping
from dataclasses import asdict, dataclass, field, replace
from pathlib import Path

from . import app_logs, applist
from .app_requests import ID_RE, RequestError, _ask, _http, _utc, api_base, store_file

MAX_LOG_BYTES = 32 * 1024   # the site's limit
NOTE_MAX = 1000
ERROR_MAX = 1000
NAME_MAX = 200
REPLY_MAX = 4000
MAX_KEPT = 50
KINDS = ("install", "broken", "wrong_info", "malware", "copyright", "other")
ERROR_KINDS = ("install", "broken")   # the kinds that carry a log
ACTIONS = ("install", "update", "remove", "open")
STATUSES = ("new", "looking", "fixed", "wont_fix")
WAITING = ("new", "looking")
LOGIN_EVERY = 3 * 60 * 60   # seconds between two asks at login, as for requests
MACHINE_ID = Path("/etc/machine-id")
APP_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._+-]{0,199}$")
FORMAT = 1


# --- Taking personal data out ---------------------------------------------------------------------------------------

_MAC = re.compile(r"(?<![0-9A-Fa-f:])(?:[0-9A-Fa-f]{2}[:-]){5}[0-9A-Fa-f]{2}(?![0-9A-Fa-f:])")
_IPV6 = re.compile(r"(?<![0-9A-Za-z:.])(?:[0-9A-Fa-f]{0,4}:){2,7}[0-9A-Fa-f]{0,4}(?:%[0-9A-Za-z_.-]+)?(?![0-9A-Za-z:])")
# Four numbers with dots, not glued to a version: "(1.2.3.4-1ubuntu2)", "linux-image-6.8.0.47", "1.5.4~rc" stay.
_IPV4 = re.compile(r"(?<![\w.~+-])(?:\d{1,3}\.){3}\d{1,3}(?![\w~+-]|\.\d)")
_EMAIL = re.compile(r"[\w.+-]+@[A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)*\.[A-Za-z]{2,}")
_URL_LOGIN = re.compile(r"(?<=://)[^/\s:@]+:[^/\s@]+@")
_BEARER = re.compile(r"(?i)\b(bearer|basic)\s+[A-Za-z0-9._~+/=-]{8,}")
_JWT = re.compile(r"\beyJ[\w-]{6,}\.[\w-]{6,}\.[\w-]{6,}")
# name=value, name: value, "name": "value", for names that hold secrets (DB_PASSWORD, X-Api-Key, ?token=).
_SECRET = re.compile(
    r"(?i)(?<![A-Za-z0-9])((?:password|passwd|passphrase|pwd|token|access_token|refresh_token|id_token|api[_-]?key|"
    r"apikey|secret|client_secret|cookie|session_?id|otp)[\"']?\s*[=:]\s*[\"']?)([^\s\"'&,;]+)")
# --password value, --token=value
_SECRET_FLAG = re.compile(r"(?i)(--(?:password|passwd|token|api-key|secret)[ =])(\S+)")


def scrub(text: str, *, home: str = "", user: str = "", host: str = "") -> str:
    """text without what says who or where: the home folder (~), the user and computer names (<user>, <host>),
    addresses (<ip>, <mac>; not 127.0.0.1 or ::1), emails (<email>), and passwords, tokens and keys (<hidden>).
    Versions, times and package names stay: the team needs them."""

    if home and home.rstrip("/") not in ("", "/root"):
        text = text.replace(home.rstrip("/"), "~")
    text = re.sub(r"/home/[^/\s:]+", "~", text)
    text = _URL_LOGIN.sub("<hidden>@", text)
    text = _JWT.sub("<hidden>", text)
    text = _BEARER.sub(lambda m: f"{m.group(1)} <hidden>", text)
    text = _SECRET_FLAG.sub(lambda m: m.group(1) + "<hidden>", text)
    text = _SECRET.sub(lambda m: m.group(1) + ("<hidden>" if m.group(2) != "<hidden>" else m.group(2)), text)
    text = _EMAIL.sub("<email>", text)
    text = _MAC.sub("<mac>", text)
    text = _IPV6.sub(_ipv6, text)
    text = _IPV4.sub(_ipv4, text)
    for name, mark in ((host, "<host>"), (user, "<user>")):
        if name and len(name) >= 3 and name not in ("localhost", "root"):
            text = re.sub(rf"(?<![\w-]){re.escape(name)}(?![\w-])", mark, text)
    return text


def _ipv6(match: re.Match) -> str:
    try:
        address = ipaddress.IPv6Address(match.group(0).split("%")[0])
    except ValueError:
        return match.group(0)     # a time (10:20:30), a Wine thread (0024:err): not an address
    return match.group(0) if address.is_loopback or address.is_unspecified else "<ip>"


def _ipv4(match: re.Match) -> str:
    try:
        address = ipaddress.IPv4Address(match.group(0))
    except ValueError:
        return match.group(0)
    return match.group(0) if address.is_loopback or address.is_unspecified else "<ip>"


def log_tail(lines: Iterable[str], *, home: str = "", user: str = "", host: str = "",
             limit: int = MAX_LOG_BYTES) -> str:
    """The end of the log that fits the site's limit, scrubbed: what the dialog shows and what is sent."""

    kept: list[str] = []
    size = 0
    for line in reversed([str(line).rstrip("\n") for line in lines]):
        clean = scrub(line, home=home, user=user, host=host)
        size += len(clean.encode()) + 1
        if size > limit:
            break
        kept.append(clean)
    return "\n".join(reversed(kept))


# --- Which app ------------------------------------------------------------------------------------------------------

@dataclass(frozen=True)
class Subject:
    """The app a report is about, from any of its pages."""

    app_id: str                           # a catalog id, a Flathub id, an Ubuntu package or the site's slug
    app_name: str
    source: str                           # how the App Center installs it: a recipe's source, flatpak, apt, site…
    log_keys: tuple[str, ...] = ()        # the names app_logs keeps its runs under
    desktop_ids: tuple[str, ...] = ()     # the launchers the App Center may have opened it with


def subject_of_app(app) -> Subject:
    """An app of the catalog, of Flathub (catalog.flathub_app) or of the Ubuntu archive (catalog.apt_app)."""

    desktop = (f"{app.id}.desktop",) if app.method == "flatpak" else ()
    # A recipe says which kind (vendor-deb, vendor-archive, community…): "recipe" alone told the team nothing.
    source = app.source if app.method == "recipe" else app.method
    return Subject(app_id=clean_app_id(app.id), app_name=app.name, source=source, log_keys=(app.id,),
                   desktop_ids=desktop)


def subject_of_site(site) -> Subject:
    """An app of the VNLF apps site in Find apps: the catalog's own app, a Flatpak, a package of the Ubuntu archive, or
    an app the App Center does not install (source "site")."""

    if site.app_center_id:
        return Subject(clean_app_id(site.app_center_id), site.name, "app-center", (site.app_center_id,))
    if site.flatpak_id:
        return Subject(clean_app_id(site.flatpak_id), site.name, "flatpak", (site.flatpak_id,),
                       (f"{site.flatpak_id}.desktop",))
    if site.apt_package:
        return Subject(clean_app_id(site.apt_package), site.name, "apt", (site.apt_package,),
                       (site.desktop_id,) if site.desktop_id else ())
    return Subject(clean_app_id(site.slug), site.name, "site")


def subject_of_entry(entry) -> Subject:
    """Something in Installed: its catalog id, Flatpak or first package names it; its runs are under any of them."""

    name = entry.catalog_id or entry.flatpak_id or (entry.packages[0] if entry.packages else "") or entry.id
    keys = tuple(k for k in (entry.catalog_id, entry.flatpak_id, *entry.packages, entry.id) if k)
    return Subject(clean_app_id(name), entry.name, str(entry.origin), keys, tuple(entry.launchers))


# --- What is sent ---------------------------------------------------------------------------------------------------

@dataclass(frozen=True)
class Draft:
    """A report before the note: all of it is shown in the dialog before anything is sent."""

    kind: str
    app_id: str
    app_name: str
    source: str
    action: str = ""          # for install and broken: install, update, remove; open
    app_center: str = ""
    caramos: str = ""
    edition: str = ""         # cinnamon or xfce
    language: str = ""
    free_disk_mb: int | None = None
    error: str = ""           # the reason the App Center showed
    log: str = ""             # the scrubbed end of the installer's output, or of what the app printed
    log_when: float = 0.0     # when that run was, for a log the App Center kept (0: the failure just now)


def clean_app_id(raw: str) -> str:
    """An id the site takes: "apt:gparted" -> "apt-gparted"."""

    text = re.sub(r"[^A-Za-z0-9._+-]+", "-", raw).lstrip("-._+").rstrip("-.")[:200]
    return text if APP_ID_RE.fullmatch(text) else "app"


def _app_center_version() -> str:
    from . import problem

    version = problem._version()
    return "" if version == "?" else version


def free_disk_mb(home: str = "") -> int | None:
    """Free space where the person's apps and Flatpaks go (the home folder's file system), MB."""

    try:
        return shutil.disk_usage(home or str(Path.home())).free // (1024 * 1024)
    except OSError:
        return None


def make_draft(subject: Subject, kind: str, *, action: str = "", error: str = "", lines: Iterable[str] | None = None,
               environ: Mapping[str, str] | None = None) -> Draft:
    """The report of a kind about an app. For install and broken, lines: what the failure just printed; None: what
    app_logs kept (the app's latest run for install, what it printed when opened for broken)."""

    if kind not in KINDS:
        raise ValueError(f"no kind {kind!r}")
    env = os.environ if environ is None else environ
    from .i18n import ui_language

    home = env.get("HOME", "")
    user = env.get("USER") or env.get("LOGNAME") or (Path(home).name if home.startswith("/home/") else "")
    host = socket.gethostname()
    when = 0.0
    if kind == "install":
        if lines is None:
            run = app_logs.latest(subject.log_keys)
            lines, when = (run.lines, run.when) if run is not None else ([], 0.0)
            action = action or (run.action if run is not None else "")
        action = action if action in ("install", "update", "remove") else "install"
    elif kind == "broken":
        lines = app_logs.launch_tail(subject.desktop_ids) if lines is None else lines
        action = "open"
    else:
        lines, action, error = [], "", ""
    return Draft(kind=kind, app_id=clean_app_id(subject.app_id), app_name=" ".join(subject.app_name.split())[:NAME_MAX],
                 source=" ".join(subject.source.split())[:40], action=action, app_center=_app_center_version(),
                 caramos=applist.caramos_version(), edition=applist.edition(env), language=ui_language(env)[:20],
                 free_disk_mb=free_disk_mb(home),
                 error=scrub(" ".join(str(error).split()), home=home, user=user, host=host)[:ERROR_MAX],
                 log=log_tail(lines, home=home, user=user, host=host), log_when=when)


def clean_note(text: str) -> str:
    return "\n".join(" ".join(line.split()) for line in text.strip().splitlines()).strip()[:NOTE_MAX]


def body(draft: Draft, note: str, device: str, *, with_log: bool = True) -> dict:
    """Exactly what is sent. with_log=False: the person left the log out."""

    values = asdict(draft)
    values.pop("log_when")
    return {"kind": values.pop("kind"), "device": device, **values, "action": draft.action or None,
            "log": draft.log if with_log else "", "note": clean_note(note)}


def device_id(read: Callable[[], str] = lambda: MACHINE_ID.read_text(encoding="ascii")) -> str:
    """This computer's key for its reports: a hash of /etc/machine-id made for reports only (another one than the
    automatic backup's), so the machine id never leaves the computer and the two cannot be matched. "" unread."""

    try:
        machine = read().strip()
    except (OSError, UnicodeDecodeError):
        return ""
    if not machine:
        return ""
    return hashlib.sha256(b"caramos-app-center app report\n" + machine.encode()).hexdigest()[:32]


# --- The reports this computer knows --------------------------------------------------------------------------------

@dataclass(frozen=True)
class ReportStatus:
    id: str
    kind: str
    app_id: str
    app_name: str
    action: str = ""
    status: str = "new"
    reply: str = ""
    created: float = 0.0   # when it was sent, seconds since 1970
    seen: bool = True      # whether the person saw its last status and reply
    account: str = ""      # "": sent from this computer; else the email of the VNLF account it came with

    @property
    def waiting(self) -> bool:
        return self.status in WAITING


def _status(raw: object, *, account: str = "") -> ReportStatus | None:
    if not isinstance(raw, Mapping):
        return None
    report_id, status, kind = raw.get("id"), raw.get("status"), raw.get("kind")
    action = raw.get("action") or ""
    if not isinstance(report_id, str) or not ID_RE.fullmatch(report_id) or status not in STATUSES or \
            kind not in KINDS or (action and action not in ACTIONS):
        return None
    text = lambda key, most: " ".join(str(raw.get(key) or "").split())[:most]
    reply = "\n".join(line.strip() for line in str(raw.get("reply") or "").splitlines()).strip()[:REPLY_MAX]
    created = raw.get("created")
    created = float(created) if isinstance(created, (int, float)) else _utc(raw.get("created_at"))
    owner = raw.get("account") if isinstance(raw.get("account"), str) else account
    return ReportStatus(id=report_id, kind=kind, app_id=clean_app_id(text("app_id", 200)),
                        app_name=text("app_name", NAME_MAX), action=action, status=status, reply=reply,
                        created=created, seen=raw.get("seen") is not False, account=owner.strip()[:254])


@dataclass
class ReportStore:
    path: Path
    reports: list[ReportStatus] = field(default_factory=list)   # newest first
    checked: float = 0.0

    @classmethod
    def load(cls, path: Path | None = None) -> "ReportStore":
        path = path or report_file()
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return cls(path)
        if not isinstance(data, Mapping):
            return cls(path)
        reports = [r for r in map(_status, data.get("reports") or []) if r is not None]
        checked = data.get("checked")
        return cls(path, reports[:MAX_KEPT], float(checked) if isinstance(checked, (int, float)) else 0.0)

    def save(self) -> None:
        data = {"format": FORMAT, "checked": self.checked, "reports": [asdict(r) for r in self.reports]}
        self.path.parent.mkdir(parents=True, exist_ok=True)
        handle, temp = tempfile.mkstemp(dir=self.path.parent, prefix=".install-reports-")
        try:
            with os.fdopen(handle, "w", encoding="utf-8") as out:
                json.dump(data, out, ensure_ascii=False, indent=1)
            os.replace(temp, self.path)
        except BaseException:
            Path(temp).unlink(missing_ok=True)
            raise

    def add(self, report: ReportStatus) -> None:
        self.reports = ([report] + [r for r in self.reports if r.id != report.id])[:MAX_KEPT]

    def keep_account(self, email: str) -> bool:
        kept = [r for r in self.reports if not r.account or r.account == email]
        changed = len(kept) != len(self.reports)
        self.reports = kept
        return changed

    def unseen(self) -> list[ReportStatus]:
        return [r for r in self.reports if not r.seen]

    def mark_seen(self) -> bool:
        if not self.unseen():
            return False
        self.reports = [replace(r, seen=True) for r in self.reports]
        return True

    def take(self, rows: list[ReportStatus], now: float | None = None) -> list[ReportStatus]:
        """The site's list; returns the reports with news: a new status or reply, or the account's that came with
        one."""

        now = time.time() if now is None else now
        known = {r.id: r for r in self.reports}
        fresh: list[ReportStatus] = []
        updated = []
        for report in self.reports:
            row = next((r for r in rows if r.id == report.id), None)
            if row is None or (row.status, row.reply) == (report.status, report.reply):
                updated.append(report)
                continue
            new = replace(report, status=row.status, reply=row.reply, seen=False)
            fresh.append(new)
            updated.append(new)
        joined = [r if (r.status == "new" and not r.reply) else replace(r, seen=False)
                  for r in rows if r.id not in known and r.account]
        fresh += [r for r in joined if not r.seen]
        self.reports = sorted(updated + joined, key=lambda r: -r.created)[:MAX_KEPT]
        self.checked = now
        return [r for r in fresh if r in self.reports]


def report_file(environ: Mapping[str, str] | None = None) -> Path:
    return store_file(environ).with_name("app-reports.json")


# --- The site -------------------------------------------------------------------------------------------------------

def send(draft: Draft, note: str, *, device: str, http: Callable[..., object] = _http, token: str = "",
         now: float | None = None, with_log: bool = True) -> ReportStatus:
    """Send the report (only from the dialog's Send). token: signed in, it belongs to the account too."""

    if not re.fullmatch(r"[0-9a-f]{32}", device or ""):
        raise RequestError("refused", "no device")
    answer = _ask(http, f"{api_base()}/app-reports", body(draft, note, device, with_log=with_log), token)
    raw = answer.get("report") if isinstance(answer, Mapping) else None
    report_id = raw.get("id") if isinstance(raw, Mapping) else None
    if not isinstance(report_id, str) or not ID_RE.fullmatch(report_id):
        raise RequestError("refused", "unexpected answer")
    return ReportStatus(id=report_id, kind=draft.kind, app_id=draft.app_id, app_name=draft.app_name,
                        action=draft.action, created=time.time() if now is None else now)


def mine(device: str, *, http: Callable[..., object] = _http, token: str = "",
         account: str = "") -> list[ReportStatus]:
    """This computer's reports and, signed in (token, and the account's email to mark them with), the account's."""

    url = f"{api_base()}/app-reports/mine?" + urllib.parse.urlencode({"device": device})
    answer = _ask(http, url, None, token if token and account else "")
    rows = answer.get("reports") if isinstance(answer, Mapping) else None
    if not isinstance(rows, list):
        raise RequestError("refused", "unexpected answer")
    result = []
    for raw in rows:
        here = isinstance(raw, Mapping) and raw.get("here") is not False
        if not here and not (token and account):
            continue
        report = _status(raw, account="" if here else account)
        if report is not None:
            result.append(report)
    return result


def refresh(store: ReportStore, *, device: str | None = None, http: Callable[..., object] = _http, token: str = "",
            account: str = "", now: float | None = None) -> list[ReportStatus]:
    """Ask the site about the reports, save, and return the ones with news."""

    device = device_id() if device is None else device
    fresh = store.take(mine(device, http=http, token=token, account=account), now=now)
    store.save()
    return fresh


# --- At login -------------------------------------------------------------------------------------------------------

def due(store: ReportStore, now: float | None = None, signed_in: bool = False) -> bool:
    """Reports still waiting for the team (signed in: maybe some from the account's other computers), at most every
    LOGIN_EVERY."""

    now = time.time() if now is None else now
    recent = store.checked > 0 and 0 <= now - store.checked < LOGIN_EVERY
    return (any(r.waiting for r in store.reports) or signed_in) and not recent


def status_text(status: str) -> str:
    from .i18n import _

    return {"new": _("Sent"), "looking": _("Being looked at"), "fixed": _("Fixed"),
            "wont_fix": _("Cannot be fixed")}.get(status, status)


def notice_text(fresh: list[ReportStatus]) -> tuple[str, str]:
    from .i18n import _, ngettext

    if len(fresh) == 1:
        report = fresh[0]
        if report.reply:
            return (_("The CaramOS team answered your report on %s") % report.app_name,
                    f"{status_text(report.status)}: {report.reply[:200]}")
        if report.status == "looking":
            return (_("The CaramOS team is looking at your report on %s") % report.app_name,
                    _("Open the App Center to see it."))
        return (_("Your report on %(app)s: %(status)s")
                % {"app": report.app_name, "status": status_text(report.status)},
                _("Open the App Center to see it."))
    title = ngettext("%d of your reports has news", "%d of your reports have news", len(fresh)) % len(fresh)
    return title, ", ".join(r.app_name for r in fresh[:5])
