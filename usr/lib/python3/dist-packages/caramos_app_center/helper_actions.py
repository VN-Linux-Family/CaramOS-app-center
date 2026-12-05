"""The helper's verbs besides install and remove, and the parts of running them that run nothing: reading and checking
the request, the commands, and reading their answers. helper.Helper runs them and writes the events.

    pkg-upgrade|pkg-reinstall|pkg-remove|pkg-install <package>...     an exact list; name:arch for another architecture
    flathub-install|flathub-remove|flathub-update|flathub-reinstall <Flathub app id>...
    recipe-reinstall <catalog id>
    service start|stop|restart|enable|disable <unit>                a loaded .service or .timer
    service-log <unit>
    apt-refresh
    batch <verb>=<value>...                                          several groups, one password

The helper runs as root on the request of a program in the user's session, so the request is checked whole before any
command runs, and anything that is not exactly what is expected is a UsageError: a name that could be read as an option,
a path, a space, a duplicate, too many. Commands are argument lists (no shell), with -- before the names.

batch: polkit keeps the password for about 5 minutes, and "Cập nhật tất cả" or "Cài theo danh sách" can take longer;
separate helper runs would ask again.
"""

from __future__ import annotations

import re
import subprocess
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from pathlib import Path

# helper.py imports this module too: its names are only looked up when a function here runs, never at import.
from . import helper
from .catalog import DEB_RE, ID_RE, App
from .detect import Runner, parse_flatpak_list
from .flatpak_ops import FLATPAK, REMOTE
from .links import is_flathub_id
from .pkgdb import NATIVE_ARCHES, Package, parse_extended_states
from .protected import APT_SIM, LockContext, Protected, check_helper_removal, newest_kernel

PACKAGE_VERBS = ("pkg-upgrade", "pkg-reinstall", "pkg-remove", "pkg-install")
FLATHUB_VERBS = ("flathub-install", "flathub-remove", "flathub-update", "flathub-reinstall")
SERVICE_VERBS = ("start", "stop", "restart", "enable", "disable")
# A batch runs its groups in this order, each the way the verb alone runs.
BATCH_VERBS = ("install", "flathub-install", "pkg-install", "pkg-upgrade", "flathub-update", "recipe-reinstall")
MAX_PACKAGES = 2000
# Simulated with --no-remove first: a package that would need another one removed is left out (would-remove).
NO_REMOVE_VERBS = ("pkg-upgrade", "pkg-install")
# They keep apt's automatic marks of their packages. apt-get install can clear one (its auto-install pass when an
# upgrade pulls new dependencies), and the inventory would then show a library as installed by the user and stop
# offering it as an orphan. pkg-install's packages were asked for by name.
KEEP_AUTO_VERBS = ("pkg-upgrade", "pkg-reinstall")
# apt's automatic marks (apt-mark showauto), read before and after a run of KEEP_AUTO_VERBS.
EXTENDED_STATES = Path("/var/lib/apt/extended_states")
_APT_ARGS = {
    "pkg-upgrade": ["install", "--only-upgrade", "--no-remove"],
    "pkg-reinstall": ["install", "--reinstall", "--no-remove"],
    "pkg-install": ["install", "--no-remove"],
    "pkg-remove": ["remove"],
}
_ARCH_RE = re.compile(r"^[a-z0-9]+$")
# No "/", space, glob character or leading "-"; the backslash is systemd's own escape (dev-disk-by\x2duuid).
UNIT_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9:_.@\\-]*\.(service|timer)$")
MAX_UNIT = 256
QUERY_TIMEOUT = 120
REINSTALL_UNAVAILABLE = "is not possible, it cannot be downloaded"
# The desktops of protected.json's "session". pkexec gives the helper no desktop session to ask which one runs, so the
# session packages of every desktop stay locked here (fail closed).
SESSION_DESKTOPS = ("X-Cinnamon", "XFCE")
USAGE = ("usage: caramos-app-center-helper install|remove <app-id>... | flathub-install|flathub-remove|flathub-update|"
         "flathub-reinstall <flathub-app-id>... | pkg-upgrade|pkg-reinstall|pkg-remove|pkg-install <package>... | "
         "recipe-reinstall <app-id> | service start|stop|restart|enable|disable <unit> | service-log <unit> | "
         "apt-refresh | batch <verb>=<value>...")
# The English reason in the done event of an item refused with this code; the window words it from the code.
ERRORS = {
    "locked": "this would remove something the system needs",
    "changed": "the computer changed since the App Center looked",
    "simulation-failed": "apt-get could not say what this would do",
    "would-remove": "this needs other software removed",
    "not-installed": "it is not installed",
    "no-upgrade": "the Update Manager, Driver Check or the Update Center updates it",
    "not-available": "the software sources of this computer do not have it",
    "reinstall-unavailable": "the installed version can no longer be downloaded",
}

# recipe-reinstall runs a recipe's install again; a recipe whose install cannot run twice is removed first. What a
# second install does on a computer that has the app, checked for each recipe on 2026-12-05:
REINSTALL_STEPS: dict[str, tuple[str, ...]] = {
    # The same key and source file again, then apt-get install: nothing to do, or the newer version. (Its remove purges
    # /etc/anydesk, the computer's AnyDesk ID and password: never removed first.)
    "anydesk": ("install",),
    # Not repeatable: the package's postinst rewrites coccoc-browser.list as coccoc-browser.sources, and a second
    # install writes the .list again next to it (one source twice, or two Signed-By values, which stops apt). Its
    # remove takes both away; the browser profile stays in the home folder.
    "coccoc": ("remove", "install"),
    # The newest .deb, checked against its sha256: the installed version stays, a newer one upgrades.
    "exelearning": ("install",),
    # Google's current .deb: the installed version stays, a newer one upgrades. The source file is the package's own.
    "google-chrome": ("install",),
    # FlyGo's .deb, then the same udev rule again.
    "ky-so-da-nang": ("install",),
    # Like google-chrome.
    "microsoft-edge": ("install",),
    # The debconf answers again, apt-get install (nothing to do) and fc-cache.
    "ms-fonts": ("install",),
    # Takes the 4.7 pin away if there is one, then installs the Veyon packages the computer has (nothing to do at 4.11).
    "veyon-4-11": ("install",),
    # Writes the same pin, then installs 4.7.5 (nothing to do when it is there).
    "veyon-4-7": ("install",),
    # The newest .deb, checked against its sha256, with pcscd and libccid (there already).
    "vgca-xeonline": ("install",),
    # The same pinned .deb (nothing to do), then takes the zh_CN pack and wtool away again (rm -rf).
    "wps-office": ("install",),
    # The newest build in place of the AppImage, and the state file again.
    "zalo-full": ("install",),
    # zoom.us's latest .deb: the installed version stays, a newer one upgrades.
    "zoom": ("install",),
}


@dataclass(frozen=True)
class Request:
    action: str
    args: tuple[str, ...]


def is_package_name(name: object) -> bool:
    """A package name (catalog.DEB_RE), or name:arch for a copy of another architecture, as pkgdb keys them."""

    if not isinstance(name, str):
        return False
    base, colon, arch = name.partition(":")
    return bool(DEB_RE.fullmatch(base)) and (not colon or bool(_ARCH_RE.fullmatch(arch)))


def is_unit_name(unit: object) -> bool:
    return isinstance(unit, str) and len(unit) <= MAX_UNIT and bool(UNIT_RE.fullmatch(unit))


def _is_catalog_id(value: object) -> bool:
    return isinstance(value, str) and bool(ID_RE.fullmatch(value))


def _validator(verb: str) -> Callable[[object], bool]:
    if verb in PACKAGE_VERBS:
        return is_package_name
    if verb in FLATHUB_VERBS:
        return is_flathub_id
    if verb in ("install", "recipe-reinstall"):
        return _is_catalog_id
    raise helper.UsageError(f"unknown verb {verb!r}")


def check_values(verb: str, values: Sequence[str], limit: int = MAX_PACKAGES) -> None:
    """1 to limit values, each valid for verb, none twice; a UsageError otherwise."""

    valid = _validator(verb)
    if not 1 <= len(values) <= limit:
        raise helper.UsageError(f"{verb} takes 1 to {limit} names")
    for value in values:
        if not valid(value):
            raise helper.UsageError(f"invalid name for {verb}: {value!r}")
    if len(set(values)) != len(values):
        raise helper.UsageError(f"duplicate names for {verb}")


def batch_items(args: Sequence[str]) -> list[tuple[str, str]]:
    """batch's <verb>=<value> arguments as (verb, value)."""

    if not 1 <= len(args) <= MAX_PACKAGES:
        raise helper.UsageError(f"batch takes 1 to {MAX_PACKAGES} items")
    items = []
    for arg in args:
        verb, equals, value = arg.partition("=")
        if not equals or verb not in BATCH_VERBS:
            raise helper.UsageError(f"invalid batch item: {arg!r}")
        items.append((verb, value))
    return items


def batch_groups(items: Sequence[tuple[str, str]]) -> list[tuple[str, list[str]]]:
    """The items as (verb, values) in BATCH_VERBS order. Each value is checked like an argument of the verb alone, with
    no duplicate in a group; the count limit is the batch's (an imported list can name more catalog apps than
    helper.MAX_APPS). Catalog ids that the catalog does not have are reported when the group runs, as run does."""

    if not 1 <= len(items) <= MAX_PACKAGES:
        raise helper.UsageError(f"batch takes 1 to {MAX_PACKAGES} items")
    if any(verb not in BATCH_VERBS for verb, _ in items):
        raise helper.UsageError("unknown verb in batch")
    groups = []
    for verb in BATCH_VERBS:
        values = [value for name, value in items if name == verb]
        if values:
            check_values(verb, values)
            groups.append((verb, values))
    return groups


def parse_request(argv: list[str]) -> Request:
    """The helper's arguments as a Request, or a UsageError. install, remove and one-id flathub-install and
    flathub-remove keep their rules (helper.parse_args)."""

    action, args = (argv[0], list(argv[1:])) if argv else ("", [])
    if action in ("install", "remove") or (action in helper.FLATHUB_ACTIONS and len(args) == 1):
        old_action, ids = helper.parse_args(list(argv))
        return Request(old_action, tuple(ids))
    if action in PACKAGE_VERBS:
        check_values(action, args, MAX_PACKAGES)
    elif action in FLATHUB_VERBS:
        check_values(action, args, helper.MAX_APPS)
    elif action == "recipe-reinstall":
        check_values(action, args, 1)
    elif action == "service":
        if len(args) != 2 or args[0] not in SERVICE_VERBS or not is_unit_name(args[1]):
            raise helper.UsageError("usage: caramos-app-center-helper service start|stop|restart|enable|disable <unit>")
    elif action == "service-log":
        if len(args) != 1 or not is_unit_name(args[0]):
            raise helper.UsageError("usage: caramos-app-center-helper service-log <unit>")
    elif action == "apt-refresh":
        if args:
            raise helper.UsageError("apt-refresh takes no arguments")
    elif action == "batch":
        batch_groups(batch_items(args))
    else:
        raise helper.UsageError(USAGE)
    return Request(action, tuple(args))


def query(args: list[str]) -> str:
    """detect._run for the helper's simulations and questions: stdout only when the command exits 0, "" otherwise or
    after QUERY_TIMEOUT, so a failed answer refuses. With the recipes' environment, so apt answers in English whatever
    language pkexec passes on from the session (apt-cache policy is read as text)."""

    try:
        completed = subprocess.run(args, check=False, capture_output=True, encoding="utf-8", errors="replace",
                                   env=dict(helper.RECIPE_ENV), stdin=subprocess.DEVNULL, timeout=QUERY_TIMEOUT)
    except (OSError, subprocess.TimeoutExpired):
        return ""
    return completed.stdout if completed.returncode == 0 else ""


def stand_in(job_id: str) -> App:
    """An App that only carries the id of the events ("packages", a unit) to the Helper's steps that take an App, as
    catalog.flathub_app does for a Flathub app. It has no method: run_one refuses it."""

    return App(id=job_id, name=job_id, category="", method="", targets=(), summary={"vi": "", "en": ""},
               pros={"vi": [], "en": []}, cons={"vi": [], "en": []}, size_mb=1)


def apt_command(verb: str, packages: Sequence[str]) -> list[str]:
    """The apt-get run of a package verb. helper.APT_BASE waits up to 600 s for the dpkg lock (Mint's Update
    Manager)."""

    return [*helper.APT_BASE, *_APT_ARGS[verb], "--", *packages]


def simulation(verb: str, packages: Sequence[str]) -> list[str]:
    return [*APT_SIM, *_APT_ARGS[verb], "--", *packages]


def update_command() -> list[str]:
    """apt-get update, as the install of a catalog app runs it."""

    return ["apt-get", "-o", "DPkg::Lock::Timeout=600", "update"]


def split_no_remove(verb: str, pkgs: Sequence[str], run: Runner = query) -> tuple[list[str], list[str]]:
    """(kept, would_remove) for pkg-upgrade and pkg-install: all of them when their --no-remove simulation together is
    clean, otherwise the ones that are clean alone. Success is the simulation's exit (run gives "" for a failure)."""

    if verb not in NO_REMOVE_VERBS:
        raise ValueError(f"{verb} is not simulated with --no-remove")

    def clean(names: Sequence[str]) -> bool:
        return bool(run(simulation(verb, names)).strip())

    if not pkgs:
        return [], []
    if clean(pkgs):
        return list(pkgs), []
    kept = [name for name in pkgs if len(pkgs) > 1 and clean([name])]
    # Clean alone but not together (they conflict): no set of them was simulated clean, so none goes.
    if len(kept) == len(pkgs) or (len(kept) > 1 and not clean(kept)):
        kept = []
    return kept, [name for name in pkgs if name not in kept]


def installable(pkgs: Sequence[str], run: Runner = query) -> set[str]:
    """The packages apt has an installation candidate for, from `apt-cache policy` (English, through query)."""

    found: set[str] = set()
    name = ""
    for line in run(["apt-cache", "policy", "--", *pkgs]).splitlines():
        if line[:1].strip() and line.endswith(":"):
            name = line[:-1]
        elif name and line.strip().startswith("Candidate:"):
            if line.split(":", 1)[1].strip() not in ("", "(none)"):
                found.add(name)
            name = ""
    return found


def validate_packages(verb: str, pkgs: Sequence[str], packages: dict[str, Package], protected: Protected,
                      ctx: LockContext, run: Runner = query) -> str:
    """The helper's own check of a package request, as root, before anything runs: "" or the code that refuses it as
    a whole (the computer no longer matches the request, or the window would never send it).

    - pkg-remove: protected.check_helper_removal simulates again: locked, changed or simulation-failed.
    - pkg-upgrade and pkg-reinstall: every package is installed (not-installed); apt-get install --reinstall would
      install one that is not.
    - pkg-upgrade and pkg-install: no kernel, graphics driver or package of the Update Center (no-upgrade).
    - pkg-install: apt has a candidate for every package (not-available)."""

    if verb == "pkg-remove":
        return check_helper_removal(list(pkgs), packages, protected, ctx, run)
    for name in pkgs:
        if verb in ("pkg-upgrade", "pkg-reinstall") and name not in packages:
            return "not-installed"
        base = packages[name].name if name in packages else name.partition(":")[0]
        if verb in NO_REMOVE_VERBS and (protected.no_upgrade(base) or protected.update_center(base)):
            return "no-upgrade"
    if verb == "pkg-install":
        found = installable(pkgs, run)
        if any(name not in found for name in pkgs):
            return "not-available"
    return ""


def refusal(code: str) -> dict:
    """The fields of the done event of an item refused with code."""

    return {"ok": False, "error": ERRORS[code], "code": code}


def failure_code(lines: Sequence[str]) -> str:
    """The code of what apt-get printed (stdout and stderr together, in English): reinstall-unavailable when an
    installed version cannot be downloaded again. apt-get says so and exits 0."""

    return "reinstall-unavailable" if any(REINSTALL_UNAVAILABLE in line for line in lines) else ""


def reinstall_unavailable(lines: Sequence[str], pkgs: Sequence[str]) -> list[str]:
    """The packages apt-get could not reinstall: the ones it names ("Reinstallation of NAME is not possible, ..."), or
    all of them when it says so of a name written another way."""

    if not failure_code(lines):
        return []
    named = [name for name in pkgs
             if failure_code([line for line in lines if line.startswith(f"Reinstallation of {name} ")])]
    return named or list(pkgs)


def _bare(name: str) -> str:
    base, _, arch = name.rpartition(":")
    return base if base and arch in NATIVE_ARCHES else name


def action_done(verb: str, name: str, before: dict[str, Package], after: dict[str, Package],
                broken: Sequence[str]) -> bool:
    """After a failed apt-get run, whether it still did this package's part. dpkg goes on with the other packages when
    one cannot be configured, and apt-get then fails every run (an NVIDIA driver whose module does not build, ticket
    H-1094). `after` has installed packages only, so a package left half-configured is not done; an empty `after` is
    a package database that could not be read, so nothing is done."""

    if not after:
        return False
    if verb == "pkg-remove":
        return name not in after
    if name not in after:
        return False
    if verb == "pkg-upgrade":
        return name in before and after[name].version != before[name].version
    if verb == "pkg-install":
        return True
    return bool(broken) and name not in {_bare(other) for other in broken}  # pkg-reinstall: dpkg names what failed


def read_auto_marks(path: Path) -> set[str]:
    """The packages apt marks as automatically installed, keyed as pkgdb keys them (name:arch for another
    architecture's copy). Empty when the file cannot be read: before a run nothing is then set back, after it every
    package that had the mark gets it again (apt-mark auto changes nothing for a package that still has it)."""

    try:
        text = path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return set()
    return parse_extended_states(text)


def lost_auto_marks(pkgs: Sequence[str], before: set[str], after: set[str]) -> list[str]:
    """The packages of the run that had apt's automatic mark before it and no longer have it, in request order. A
    package that was manual stays manual."""

    return [name for name in pkgs if name in before and name not in after]


def apt_mark_auto_command(names: Sequence[str]) -> list[str]:
    return ["apt-mark", "auto", "--", *names]


def lock_context(packages: dict[str, Package], protected: Protected, running_kernel: str) -> LockContext:
    """The helper's LockContext: the running and the newest kernel, and the session packages of every desktop."""

    return LockContext(running_kernel, newest_kernel(packages), protected.session_metas(list(SESSION_DESKTOPS)))


def service_command(verb: str, unit: str) -> list[str]:
    return ["systemctl", verb, "--", unit]


def load_state_command(unit: str) -> list[str]:
    """Prints exactly "loaded" for a unit systemd has loaded (not-found, masked or an error otherwise)."""

    return ["systemctl", "show", "-p", "LoadState", "--value", "--", unit]


def names_command(unit: str) -> list[str]:
    """Every name of the unit: display-manager.service is another name of lightdm.service."""

    return ["systemctl", "show", "-p", "Names", "--value", "--", unit]


def journal_command(unit: str) -> list[str]:
    return ["journalctl", "-u", unit, "-n", "200", "-o", "short-iso", "--no-pager"]


def flatpak_command(verb: str, app_id: str) -> list[str]:
    """flathub-update or flathub-reinstall of one app of the system installation, where the App Center installs."""

    if verb == "flathub-update":
        return [str(FLATPAK), "update", "--system", "--noninteractive", "-y", "--", app_id]
    if verb == "flathub-reinstall":
        return [str(FLATPAK), "install", "--system", "--reinstall", "--noninteractive", "-y", "--", REMOTE, app_id]
    raise ValueError(f"no flatpak command for {verb}")


def installed_flatpaks(run: Runner = query) -> set[str]:
    """The apps of the system Flatpak installation."""

    return parse_flatpak_list(run([str(FLATPAK), "list", "--system", "--app", "--columns=application"]))


def reinstall_steps(recipe: str) -> tuple[str, ...]:
    return REINSTALL_STEPS.get(recipe, ("install",))
