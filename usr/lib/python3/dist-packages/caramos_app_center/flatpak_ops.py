"""System-wide Flatpak install and removal for the helper (runs as root).

libflatpak (gir1.2-flatpak-1.0, part of Linux Mint) reports real progress; the flatpak command is the
fallback when the bindings are missing.
"""

from __future__ import annotations

import re
import subprocess
from collections.abc import Callable
from pathlib import Path

REMOTE = "flathub"
ARCH = "x86_64"
BRANCH = "stable"
FLATPAK = Path("/usr/bin/flatpak")
# Flathub's own .flatpakrepo (dl.flathub.org/repo/flathub.flatpakrepo, signing key 6E5C05D979C76DAF93C081354184DD4D907A7CAE),
# shipped so that adding Flathub back trusts no download for its key.
FLATHUB_REPO_FILE = Path("/usr/share/caramos-app-center/flathub.flatpakrepo")
# What a computer has of Flatpak and Flathub: everything, no flatpak command, no system Flathub remote, or a disabled one.
READY, NO_FLATPAK, NO_REMOTE, REMOTE_DISABLED = "ready", "no-flatpak", "no-remote", "remote-disabled"

# A runtime of an installation, as libflatpak formats it: runtime/<id>/<arch>/<branch>.
_RUNTIME_REF = re.compile(r"^runtime/[A-Za-z0-9][A-Za-z0-9._-]*/[A-Za-z0-9_]+/[A-Za-z0-9][A-Za-z0-9._-]*$")

ProgressCallback = Callable[[int, str], None]
LogCallback = Callable[[str], None]


class FlatpakError(RuntimeError):
    pass


def app_ref(app_id: str) -> str:
    return f"app/{app_id}/{ARCH}/{BRANCH}"


def _load_flatpak():
    try:
        import gi

        gi.require_version("Flatpak", "1.0")
        from gi.repository import Flatpak, GLib
    except (ImportError, ValueError):
        return None, None
    return Flatpak, GLib


def _run_transaction(app_id: str, uninstall: bool, on_progress: ProgressCallback, on_log: LogCallback) -> None:
    Flatpak, GLib = _load_flatpak()
    if Flatpak is None:
        _run_cli(app_id, uninstall, on_progress, on_log)
        return
    installation = Flatpak.Installation.new_system(None)
    transaction = Flatpak.Transaction.new_for_installation(installation, None)
    transaction.set_no_interaction(True)
    if uninstall:
        transaction.add_uninstall(app_ref(app_id))
    else:
        transaction.add_install(REMOTE, app_ref(app_id), None)

    errors: list[str] = []

    def on_new_operation(tx, operation, progress):
        operations = tx.get_operations()
        index = next((i for i, op in enumerate(operations) if op.get_ref() == operation.get_ref()), 0)
        count = max(1, len(operations))
        name = operation.get_ref().split("/")[1] if "/" in operation.get_ref() else operation.get_ref()
        on_log(f"{'Removing' if uninstall else 'Installing'} {name}")

        def changed(progress_obj):
            overall = (index + progress_obj.get_progress() / 100) / count * 100
            on_progress(int(overall), progress_obj.get_status() or "")

        progress.set_update_frequency(500)
        progress.connect("changed", changed)

    def on_operation_error(_tx, operation, error, _details):
        errors.append(f"{operation.get_ref()}: {error.message}")
        return False  # stop the transaction

    transaction.connect("new-operation", on_new_operation)
    transaction.connect("operation-error", on_operation_error)
    try:
        transaction.run(None)
    except GLib.Error as exc:
        if exc.matches(Flatpak.error_quark(), Flatpak.Error.ALREADY_INSTALLED):
            on_log(f"{app_id} is already installed")
        elif exc.matches(Flatpak.error_quark(), Flatpak.Error.NOT_INSTALLED) and uninstall:
            on_log(f"{app_id} is not installed")
        else:
            raise FlatpakError(errors[0] if errors else exc.message) from exc
    on_progress(100, "")


def _run_cli(app_id: str, uninstall: bool, on_progress: ProgressCallback, on_log: LogCallback) -> None:
    args = ["flatpak", "uninstall" if uninstall else "install", "--system", "--noninteractive", "-y"]
    args += [app_id] if uninstall else [REMOTE, app_id]
    process = subprocess.Popen(args, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
    assert process.stdout is not None
    for line in process.stdout:
        on_log(line.rstrip())
    if process.wait() != 0:
        raise FlatpakError(f"flatpak exited with {process.returncode}")
    on_progress(100, "")


def parse_remotes(output: str) -> dict[str, bool]:
    """`flatpak remotes --system --columns=name,options`: remote name -> enabled."""

    remotes = {}
    for line in output.splitlines():
        if not line.strip():
            continue
        name, _, options = line.partition("\t")
        remotes[name.strip()] = "disabled" not in options.split(",")
    return remotes


def flathub_state(run: Callable[[list[str]], subprocess.CompletedProcess] | None = None,
                  flatpak: Path = FLATPAK) -> str:
    """READY, NO_FLATPAK, NO_REMOTE or REMOTE_DISABLED for the system installation (where the App Center installs)."""

    if not flatpak.exists():
        return NO_FLATPAK
    run = run or (lambda args: subprocess.run(args, check=False, capture_output=True, text=True, timeout=30))
    try:
        result = run([str(flatpak), "remotes", "--system", "--columns=name,options"])
    except (OSError, subprocess.SubprocessError):
        return NO_REMOTE
    remotes = parse_remotes(result.stdout if result.returncode == 0 else "")
    if REMOTE not in remotes:
        return NO_REMOTE
    return READY if remotes[REMOTE] else REMOTE_DISABLED


def flathub_setup_commands(state: str) -> list[list[str]]:
    """What turns Flathub on for the system installation once Flatpak is there (the helper runs them as root)."""

    if state == NO_REMOTE:
        return [[str(FLATPAK), "remote-add", "--system", "--if-not-exists", REMOTE, str(FLATHUB_REPO_FILE)]]
    if state == REMOTE_DISABLED:
        return [[str(FLATPAK), "remote-modify", "--system", "--enable", REMOTE]]
    return []


def is_runtime_ref(value: object) -> bool:
    return isinstance(value, str) and _RUNTIME_REF.fullmatch(value) is not None and ".." not in value


def _runtime_of(ref) -> str:
    """The runtime an installed app runs on ("org.freedesktop.Platform/x86_64/26.08"), from its metadata; "" when
    unreadable."""

    try:
        from gi.repository import GLib

        keyfile = GLib.KeyFile()
        data = ref.load_metadata(None).get_data()
        keyfile.load_from_data(data.decode(), len(data), GLib.KeyFileFlags.NONE)
        return keyfile.get_string("Application", "runtime")
    except Exception:  # noqa: BLE001 - an app whose metadata cannot be read keeps every runtime
        return "?"


def account_installation_dirs(passwd: Callable[[], list] | None = None) -> list[Path]:
    """The per-user Flatpak installations of every account (~/.local/share/flatpak), root's included: the helper runs
    as root and has to keep what any account's own Flatpak apps run on."""

    if passwd is None:
        import pwd

        passwd = pwd.getpwall
    found = []
    for entry in passwd():
        if entry.pw_uid != 0 and entry.pw_uid < 1000:
            continue
        folder = Path(entry.pw_dir) / ".local/share/flatpak"
        try:
            if folder.is_dir() and folder not in found:
                found.append(folder)
        except OSError:
            continue
    return found


def _account_installations(Flatpak) -> list:
    from gi.repository import Gio

    return [Flatpak.Installation.new_for_path(Gio.File.new_for_path(str(folder)), True, None)
            for folder in account_installation_dirs()]


def unused_runtimes(*, system=None, user=None, every_account: bool = False) -> list[tuple[str, int]]:
    """The runtimes of the system installation that nothing installed uses any more, as `flatpak uninstall --unused`
    sees them, biggest first: (ref, installed bytes). Removing the last Flathub app leaves its runtimes (often 1-2 GB),
    and an app's update to a newer runtime leaves the old one. It also keeps the runtimes that per-user Flatpak apps
    run on, and their extensions, which the system installation does not count: in the session those of the account
    (user), as root with every_account those of every account (root does not see them otherwise). Empty without
    libflatpak or when it fails, and when an app's runtime cannot be read."""

    Flatpak = None
    if system is None or user is None:
        Flatpak, _GLib = _load_flatpak()
        if Flatpak is None:
            return []
    try:
        system = system or Flatpak.Installation.new_system(None)
        unused = system.list_unused_refs(None, None)
        if user is not None:
            users = list(user) if isinstance(user, (list, tuple)) else [user]
        elif every_account:
            users = _account_installations(Flatpak)
        else:
            try:
                users = [Flatpak.Installation.new_user(None)]
            except Exception:  # noqa: BLE001 - no per-user installation: nothing of the account's to keep
                users = []
        kept = []
        for installation in users:
            for app in installation.list_installed_refs_by_kind(Flatpak.RefKind.APP if Flatpak else None, None):
                runtime = _runtime_of(app)
                if runtime == "?":
                    return []   # an app whose runtime is unknown: keep them all
                if runtime:
                    kept.append(runtime.split("/")[0])
    except Exception:  # noqa: BLE001 - libflatpak errors (GLib.Error), an unreadable account, odd bindings alike
        return []
    found = []
    for ref in unused:
        name = ref.format_ref()
        if not is_runtime_ref(name):
            continue
        runtime_id = name.split("/")[1]
        if any(runtime_id == base or runtime_id.startswith(base + ".") for base in kept):
            continue   # the runtime itself, or one of its extensions (GL.default, Locale, codecs)
        found.append((name, int(ref.get_installed_size())))
    return sorted(found, key=lambda item: -item[1])


def install(app_id: str, on_progress: ProgressCallback, on_log: LogCallback) -> None:
    _run_transaction(app_id, False, on_progress, on_log)


def uninstall(app_id: str, on_progress: ProgressCallback, on_log: LogCallback) -> None:
    _run_transaction(app_id, True, on_progress, on_log)
