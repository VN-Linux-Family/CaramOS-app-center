"""What "Install like this computer" says and does around applist.py, without GTK (spec 7.10): reading a file that
may come from anywhere, the export, the sizes of what an import would download, the sentences of its pages and the
steps it hands to the helper. The pages (ui/applist_page.py) only draw the answers; ui/applist_actions.py runs them."""

from __future__ import annotations

import json
import os
import stat
import subprocess
import sys
import tempfile
from collections.abc import Callable, Collection, Mapping
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime
from pathlib import Path

from . import applist, detect, pkgdb
from .catalog import App, Catalog, flathub_app
from . import sources as srcs
from .flathub import FlathubApp, fetch_app
from .i18n import _, ngettext, prefers_vietnamese
from .model import Entry
from .plan import format_size
from .recipe_kinds.spec import SPEC_DIR

MB = 1000 * 1000
EDITIONS = {"cinnamon": "Cinnamon", "xfce": "Xfce"}
FLATHUB_WORKERS = 4
SIZES_TIMEOUT = 120
EXTENDED_STATES = Path("/var/lib/apt/extended_states")


# Reading a file ----------------------------------------------------------------------------------

def _open(path: str):
    return open(path, "rb")


def _is_file(path: str) -> bool:
    try:
        return stat.S_ISREG(os.stat(path).st_mode)
    except OSError:
        return False


def read_file(path: str) -> applist.AppList:
    """The list in a file. The file is untrusted: only a regular file is opened (a pipe would block), at most
    MAX_BYTES + 1 bytes are read, and applist.parse_list decides what is in it. Raises AppListError for a file that is
    not a list, OSError for one that cannot be read."""

    if not _is_file(path):
        raise OSError(f"not a regular file: {path}")
    with _open(path) as handle:
        data = handle.read(applist.MAX_BYTES + 1)
    if len(data) > applist.MAX_BYTES:
        raise applist.AppListError("file too big")
    try:
        text = data.decode("utf-8")
    except UnicodeDecodeError as error:
        raise applist.AppListError("not text") from error
    return applist.parse_list(text)


# Sentences ---------------------------------------------------------------------------------------

def problem_text(kind: str) -> tuple[str, str]:
    """Title and description of the page that says why no backup is shown: "invalid" (not a backup of CaramOS),
    "unreadable" (the file cannot be read) or "failed" (the computer's apps could not be read or checked)."""

    if kind == "invalid":
        return (_("This file is not a CaramOS app backup"),
                _("Open a file saved with Save… on the Back up apps page."))
    if kind == "unreadable":
        return _("The file could not be read"), _("Check that the file is still there, then try again.")
    return _("The backup could not be checked"), scan_failed_text() + " " + _("Try again in a moment.")


def scan_failed_text() -> str:
    return _("The App Center could not read the apps on this computer.")


def reason_text(code: str) -> str:
    """Why an app of the list cannot be installed (applist.plan_import's reasons)."""

    if code == "not-in-archive":
        return _("Not in this computer's software sources.")
    if code == "would-remove":
        return _("Installing it would remove part of the system.")
    if code == "unknown-app":
        return _("The App Center does not know this app.")
    return _("The App Center could not check whether it can be installed.")


def _date_text(exported: str) -> str:
    try:
        moment = datetime.fromisoformat(exported)
    except ValueError:
        return ""
    day: date = moment.date()
    return f"{day.day}/{day.month}/{day.year}" if prefers_vietnamese() else day.isoformat()


def intro_text(app_list: applist.AppList, *, this_computer: bool = False) -> str:
    """Where the backup comes from. What the file does not say, or says in another form, is not guessed.
    this_computer: the computer in use saved it (owner check 13/12: it looked like another computer's)."""

    edition = EDITIONS.get(app_list.edition, "")
    day = _date_text(app_list.exported)
    if this_computer:
        return _("A backup of this computer, made on %s.") % day if day else _("A backup of this computer.")
    if not (app_list.caramos and edition and day):
        return _("This backup comes from another CaramOS computer.")
    return _("This backup comes from a CaramOS %s computer (%s), made on %s.") % (app_list.caramos, edition, day)


def hint_text(count: int, total: int | None) -> str:
    """"12 apps, about 2.4 GB"; only "12 apps" while the size of any of them is unknown (total is None)."""

    if total is None:
        return ngettext("%d app", "%d apps", count) % count
    return ngettext("%d app, about %s", "%d apps, about %s", count) % (count, format_size(max(1, round(total / MB))))


def button_text(count: int) -> str:
    return ngettext("Install %d app", "Install %d apps", count) % count


def nothing_chosen_text() -> str:
    return _("Nothing was chosen to install.")


# The plan ----------------------------------------------------------------------------------------

def item_key(kind: str, name: str) -> str:
    """One key for an item of the list: a catalog id, a Flathub id and an apt package can be spelled alike."""

    return f"{kind}:{name}"


def item_pairs(plan: applist.ImportPlan) -> list[tuple[str, str]]:
    return [*(("catalog", i) for i in plan.catalog), *(("flathub", i) for i in plan.flathub),
            *(("apt", i) for i in plan.apt)]


def checked_plan(plan: applist.ImportPlan, keys: Collection[str]) -> applist.ImportPlan:
    """The plan with only the ticked items: what the step is made of (an unticked row never reaches the helper)."""

    def keep(kind: str, names: list[str]) -> list[str]:
        return [name for name in names if item_key(kind, name) in keys]

    return applist.ImportPlan(catalog=keep("catalog", plan.catalog), flathub=keep("flathub", plan.flathub),
                              apt=keep("apt", plan.apt), present=plan.present, impossible=plan.impossible)


def retry_plan(plan: applist.ImportPlan, failed: Collection[str]) -> applist.ImportPlan:
    """What a try again installs: the items of the plan that failed (by the ids the helper reported)."""

    return applist.ImportPlan(catalog=[i for i in plan.catalog if i in failed],
                              flathub=[i for i in plan.flathub if i in failed],
                              apt=[i for i in plan.apt if i in failed], present=[], impossible=[])


def present_names(plan: applist.ImportPlan, entries: list[Entry], catalog: Catalog) -> dict[str, str]:
    """What to call the apps that are already here: the catalog's name, else the scan's name for the entry that has the
    Flathub id or the package, else the id."""

    by_flathub = {e.flatpak_id: e.name for e in entries if e.flatpak_id}
    by_package = {package: e.name for e in entries for package in e.packages}
    names = {}
    for item in plan.present:
        twin = srcs.app_of_source(catalog, flatpak_id=item) or srcs.app_of_source(catalog, package=item)
        if item in catalog.apps:
            names[item] = catalog.apps[item].name
        else:
            # Another source of a catalog app (sources.py): its name, as its page says it.
            names[item] = by_flathub.get(item) or by_package.get(item) or (twin[0].name if twin else item)
    return names


def package_app(name: str) -> App:
    """An apt package as a row of the install page: it has no card, so its name stands for it."""

    return App(id=name, name=name, category="", method="apt", targets=(name,), summary={"vi": "", "en": ""},
               pros={"vi": [], "en": []}, cons={"vi": [], "en": []}, size_mb=1, icon_name="application-x-executable")


def install_apps(plan: applist.ImportPlan, catalog: Catalog, flathub_names: Mapping[str, str]) -> list[App]:
    """One row of the install page per item. The helper names an item by its id, so two items with one id (a package
    named like a catalog app) share a row."""

    apps: list[App] = []
    seen: set[str] = set()
    for kind, name in item_pairs(plan):
        if name in seen:
            continue
        seen.add(name)
        if kind == "catalog":
            apps.append(catalog.app(name))
        elif kind == "flathub":
            apps.append(flathub_app(name, name=flathub_names.get(name, name), summary="", size_mb=1))
        else:
            apps.append(package_app(name))
    return apps


# Export ------------------------------------------------------------------------------------------

def read_automatic(path: Path = EXTENDED_STATES) -> set[str]:
    """The packages apt installed by itself, which the list leaves out. Unreadable: none (every package then counts
    as chosen, and the importing computer simulates before installing)."""

    try:
        return pkgdb.parse_extended_states(path.read_text(encoding="utf-8", errors="replace"))
    except OSError:
        return set()


def recipe_needs(spec_dir: Path = SPEC_DIR) -> set[str]:
    """The Ubuntu packages the App Center's recipes install for their apps (a spec's "needs": libfuse2t64, HeidiSQL's
    database libraries). apt counts them as chosen and they stay when the app goes, but nobody chose them: the list
    leaves them out like the packages apt pulled in, and a recipe app in the list installs them again."""

    found: set[str] = set()
    for path in sorted(spec_dir.glob("*.json")):
        try:
            raw = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        needs = raw.get("needs") if isinstance(raw, dict) else None
        if isinstance(needs, list):
            found.update(name for name in needs if isinstance(name, str))
    return found


def export_document(entries: list[Entry], *, now: datetime, environ: Mapping[str, str],
                    run: detect.Runner = detect._run,
                    read_states: Callable[[], set[str]] = read_automatic,
                    read_needs: Callable[[], set[str]] = recipe_needs) -> tuple[str, int]:
    """The file's text (JSON, indent 2) and the number of apps in it, counted as the person sees them
    (applist.export_count). What is listed is applist.export_list's rule, over every entry the scan has. Reads files and runs
    dpkg-query: a worker thread."""

    automatic = read_states() | read_needs()
    data = applist.export_list(entries, caramos=applist.caramos_version(run), edition=applist.edition(environ),
                               now=now, automatic=automatic)
    return json.dumps(data, indent=2, ensure_ascii=False) + "\n", applist.export_count(entries, automatic)


def export_path(path: str) -> str:
    """The file an export writes: the name chosen, with .caramos-apps added when it lacks it (a double click opens
    only files with it)."""

    return path if path.lower().endswith(applist.EXTENSION) else path + applist.EXTENSION


def _free_name(target: Path) -> Path:
    """target, or "name (2).caramos-apps" and on when a file of that name is there."""

    stem = target.name[:-len(applist.EXTENSION)]
    for number in range(1, 1000):
        candidate = target if number == 1 else target.with_name(f"{stem} ({number}){applist.EXTENSION}")
        if not os.path.lexists(candidate):
            return candidate
    raise OSError(f"no free name for {target}")


def save_export(path: str, text: str) -> str:
    """Write the exported list and return the file written (export_path). The text goes to a temporary file in the
    same folder first, which then takes the file's name in one step (os.replace): a failed write leaves no half list.
    The file dialog asked before replacing only the name typed, so when .caramos-apps was added, a file of that name
    stays and the list takes a free name beside it (_free_name)."""

    target = Path(export_path(path))
    descriptor, temporary = tempfile.mkstemp(dir=target.parent, prefix=".caramos-apps-", suffix=".tmp")
    try:
        with os.fdopen(descriptor, "w", encoding="utf-8") as handle:
            handle.write(text)
            handle.flush()
            os.fsync(handle.fileno())
        try:
            os.chmod(temporary, 0o644)   # as a file written the usual way; a USB stick's file system may refuse
        except OSError:
            pass
        if str(target) != path:
            target = _free_name(target)
        os.replace(temporary, target)
    except BaseException:
        Path(temporary).unlink(missing_ok=True)
        raise
    return str(target)


# Sizes -------------------------------------------------------------------------------------------

def fetch_flathub(ids: list[str], fetch: Callable[[str], FlathubApp] = fetch_app) -> dict[str, FlathubApp | None]:
    """What Flathub says about each app (GET only), side by side; None for one it does not answer for. In a worker
    thread."""

    def ask(app_id: str) -> FlathubApp | None:
        try:
            return fetch(app_id)
        except Exception:   # noqa: BLE001 - a size is a nicety: whatever went wrong, the app's size is unknown
            return None

    if not ids:
        return {}
    with ThreadPoolExecutor(max_workers=FLATHUB_WORKERS) as pool:
        return dict(zip(ids, pool.map(ask, ids)))


def flathub_sizes(answers: Mapping[str, FlathubApp | None]) -> dict[str, int]:
    """The download sizes Flathub gave; an app without one (0) or without an answer is left out."""

    return {app_id: info.download_size for app_id, info in answers.items() if info is not None and info.download_size}


def apt_sizes_command(names: list[str]) -> list[str]:
    return ["nice", "-n", "10", sys.executable, "-m", "caramos_app_center.inventory", "--apt-sizes", *names]


def _run_sizes(args: list[str]) -> str:
    try:
        completed = subprocess.run(args, check=False, capture_output=True, text=True, timeout=SIZES_TIMEOUT,
                                   stdin=subprocess.DEVNULL)
    except (OSError, subprocess.TimeoutExpired):
        return ""
    return completed.stdout if completed.returncode == 0 else ""


def parse_apt_sizes(text: str) -> dict[str, int] | None:
    """{package: download bytes} from the child's one line; None when it is not that."""

    try:
        data = json.loads(text)
    except ValueError:
        return None
    if not isinstance(data, dict) or not all(isinstance(k, str) and type(v) is int and v >= 0 for k, v in data.items()):
        return None
    return data


def apt_sizes(names: list[str], run: Callable[[list[str]], str] = _run_sizes) -> dict[str, int] | None:
    """What apt would download for each package, from the scan module in a child process (it reads the apt cache and
    exits, so python3-apt's memory does not stay in the App Center). None when it could not tell. A worker thread."""

    if not names:
        return {}
    return parse_apt_sizes(run(apt_sizes_command(names)))


def item_sizes(plan: applist.ImportPlan, catalog: Catalog, flathub: Mapping[str, int] | None,
               apt: Mapping[str, int] | None) -> dict[str, int | None]:
    """The bytes each item downloads (the catalog's size, Flathub's, apt's), None where not known (yet)."""

    sizes: dict[str, int | None] = {}
    for kind, name in item_pairs(plan):
        if kind == "catalog":
            size = catalog.apps[name].size_mb * MB
        elif kind == "flathub":
            size = (flathub or {}).get(name)
        else:
            size = (apt or {}).get(name)
        sizes[item_key(kind, name)] = size
    return sizes


def size_total(sizes: Mapping[str, int | None], keys: Collection[str]) -> int | None:
    """The sum for the ticked items, None while any of them is unknown."""

    total = 0
    for key in keys:
        size = sizes.get(key)
        if size is None:
            return None
        total += size
    return total
