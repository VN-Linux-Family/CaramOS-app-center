"""Lock lists and removal planning shared by the window and the root helper."""

from __future__ import annotations

import json
import tempfile
import subprocess
import unittest
from unittest import mock
from pathlib import Path

from caramos_app_center import protected
from caramos_app_center.pkgdb import Package
from caramos_app_center.protected import LockContext, load_protected

ROOT = Path(__file__).resolve().parent.parent
SHIPPED = ROOT / "usr/share/caramos-app-center/protected.json"


def pkg(name: str, essential: bool = False, priority: str = "optional") -> Package:
    return Package(name, name, "1", "amd64", 1, essential, priority, "misc", "")


def ctx(running: str = "6.14.0-37-generic", newest: str = "6.14.0-37-generic",
        metas: tuple[str, ...] = ("mint-meta-cinnamon", "cinnamon")) -> LockContext:
    return LockContext(running, newest, metas)


# Every simulation, the window's and the helper's (protected.APT_SIM).
SIM = ["apt-get", "-s", "-o", "Debug::NoLocking=1", "-o", "APT::Get::AutomaticRemove=false"]


def fake_run(table: dict[tuple[str, ...], str]):
    """A runner keyed by the apt-get arguments after SIM."""

    def run(args: list[str]) -> str:
        assert args[:len(SIM)] == SIM, args
        return table.get(tuple(args[len(SIM):]), "")
    return run


def remv(*names: str) -> str:
    return "Reading package lists...\n" + "".join(f"Remv {n} [1.0]\n" for n in names)


class LockTest(unittest.TestCase):
    def setUp(self) -> None:
        self.p = load_protected(SHIPPED)

    def test_essential_and_required_are_locked(self) -> None:
        self.assertEqual(self.p.package_lock(pkg("coreutils", essential=True), ctx()).reason, "essential")
        self.assertEqual(self.p.package_lock(pkg("libc6", priority="required"), ctx()).reason, "essential")
        self.assertIsNone(self.p.package_lock(pkg("firefox", priority="optional"), ctx()))

    def test_running_and_newest_kernel_locked_old_kernel_free(self) -> None:
        c = ctx(running="6.14.0-37-generic", newest="6.14.0-37-generic")
        self.assertEqual(self.p.package_lock(pkg("linux-image-6.14.0-37-generic"), c).reason, "kernel")
        self.assertIsNone(self.p.package_lock(pkg("linux-image-6.8.0-90-generic"), c))

    def test_kernel_headers_without_flavor_follow_the_kernel(self) -> None:
        c = ctx()
        self.assertEqual(self.p.package_lock(pkg("linux-hwe-6.14-headers-6.14.0-37"), c).reason, "kernel")
        self.assertIsNone(self.p.package_lock(pkg("linux-hwe-6.8-headers-6.8.0-90"), c))

    def test_newest_kernel_is_numeric_not_textual(self) -> None:
        pk = {n: pkg(n) for n in ("linux-image-6.8.0-9-generic", "linux-image-6.8.0-10-generic",
                                  "linux-image-generic-hwe-24.04", "firefox")}
        self.assertEqual(protected.newest_kernel(pk), "6.8.0-10-generic")
        self.assertEqual(protected.newest_kernel({}), "")

    def test_kernel_version_of(self) -> None:
        self.assertEqual(protected.kernel_version_of("linux-image-6.14.0-37-generic"), "6.14.0-37-generic")
        self.assertEqual(protected.kernel_version_of("linux-hwe-6.14-headers-6.14.0-37"), "6.14.0-37")
        self.assertEqual(protected.kernel_version_of("linux-generic-hwe-24.04"), "")
        self.assertEqual(protected.kernel_version_of("firefox"), "")

    def test_session_meta_locked_for_current_desktop_only(self) -> None:
        c = ctx(metas=self.p.session_metas(["X-Cinnamon"]))
        self.assertIsNone(self.p.package_lock(pkg("mint-meta-xfce"), c))
        self.assertEqual(self.p.package_lock(pkg("mint-meta-cinnamon"), c).reason, "session")
        self.assertIn("cinnamon", self.p.session_metas(["X-Cinnamon"]))
        self.assertIn("xfce4-session", self.p.session_metas(["XFCE"]))
        both = self.p.session_metas(["X-Cinnamon", "XFCE"])
        self.assertEqual(both, self.p.session_metas(["X-Cinnamon", "XFCE"]))
        self.assertEqual(len(both), len(set(both)))
        self.assertEqual(self.p.session_metas(["Unknown"]), ())

    def test_one_lock_context_for_the_helper_the_window_and_the_scan(self) -> None:
        # Ruling R62: pkexec gives the helper no desktop session, so it locks the session packages of every desktop;
        # the window's removal plan and the scan's lock marks use the same function, so a lock never shows only after
        # the password.
        packages = {n: pkg(n) for n in ("linux-image-6.8.0-90-generic", "linux-image-6.14.0-37-generic", "firefox")}
        found = protected.lock_context(packages, self.p, "6.8.0-90-generic")
        self.assertEqual(LockContext("6.8.0-90-generic", "6.14.0-37-generic",
                                     self.p.session_metas(["X-Cinnamon", "XFCE"])), found)
        self.assertLessEqual({"nemo", "xfce4-panel"}, set(found.session_metas))
        data = json.loads(SHIPPED.read_text(encoding="utf-8"))
        self.assertEqual(tuple(data["session"]), protected.SESSION_DESKTOPS)

    def test_caramos_packages_locked_by_name(self) -> None:
        self.assertEqual(self.p.package_lock(pkg("caramos-ota"), ctx()).reason, "caramos")
        self.assertEqual(self.p.package_lock(pkg("fcitx5-lotus"), ctx()).reason, "caramos")
        self.assertEqual(self.p.package_lock(pkg("xfce4-caramos-plugin"), ctx()).reason, "caramos")

    def test_catalog_caramos_app_not_locked(self) -> None:
        self.assertIsNone(self.p.package_lock(pkg("caramos-business"), ctx()))
        self.assertIsNone(self.p.package_lock(pkg("caramos-ky-so"), ctx()))
        self.assertIsNone(self.p.package_lock(pkg("fcitx5-chewing"), ctx()))

    def test_core_and_grub_locked(self) -> None:
        for name in ("grub2-common", "grub-pc", "shim-signed", "mint-meta-core", "apt", "network-manager"):
            self.assertEqual(self.p.package_lock(pkg(name), ctx()).reason, "core", name)

    def test_nvidia_driver_locked_as_driver(self) -> None:
        self.assertEqual(self.p.package_lock(pkg("nvidia-driver-580"), ctx()).reason, "driver")
        self.assertEqual(self.p.package_lock(pkg("libnvidia-gl-580"), ctx()).reason, "driver")

    def test_service_and_autostart_locks(self) -> None:
        self.assertEqual(self.p.service_lock("NetworkManager.service").reason, "core")
        self.assertEqual(self.p.service_lock("systemd-logind.service").reason, "core")
        self.assertEqual(self.p.service_lock("caramos-ota-check.timer").reason, "caramos")
        self.assertIsNone(self.p.service_lock("caramos-daily-wallpaper.timer"))
        self.assertIsNone(self.p.service_lock("nginx.service"))
        # dbus-* is for the D-Bus daemon's own units, by their own names; the D-Bus aliases of other services are
        # looked at by nobody (the helper asks for the unit's own name).
        # display-manager.service is only an alias: the login screen's own name is listed for every display manager.
        for unit in ("gdm.service", "gdm3.service", "sddm.service", "lxdm.service", "slim.service",
                     "NetworkManager-dispatcher.service"):
            self.assertEqual("core", self.p.service_lock(unit).reason, unit)
        for unit in ("dbus.service", "dbus-broker.service", "wpa_supplicant.service"):
            self.assertEqual("core", self.p.service_lock(unit).reason, unit)
        for unit in ("bluetooth.service", "ModemManager.service", "avahi-daemon.service", "cups.service"):
            self.assertIsNone(self.p.service_lock(unit), unit)
        self.assertIsNotNone(self.p.autostart_lock("nm-applet.desktop"))
        self.assertIsNotNone(self.p.autostart_lock("polkit-gnome-authentication-agent-1.desktop"))
        self.assertIsNotNone(self.p.autostart_lock("cinnamon-settings-daemon-power.desktop"))
        self.assertIsNotNone(self.p.autostart_lock("caramos-ota-notifier.desktop"))
        self.assertIsNone(self.p.autostart_lock("copyq.desktop"))
        self.assertIsNone(self.p.autostart_lock("caramos-driver-check.desktop"))
        self.assertIsNone(self.p.autostart_lock("blueman.desktop"))

    def test_no_upgrade_kernel_nvidia_and_update_center(self) -> None:
        for name in ("linux-image-6.14.0-37-generic", "nvidia-driver-580", "caramos-ota"):
            self.assertTrue(self.p.no_upgrade(name), name)
        self.assertFalse(self.p.no_upgrade("firefox"))
        self.assertTrue(self.p.update_center("caramos-ota"))
        self.assertFalse(self.p.update_center("firefox"))

    def test_kernel_metapackages_are_locked_but_versioned_kernels_are_not_by_pattern(self) -> None:
        for name in ("linux-generic-hwe-24.04", "linux-image-generic-hwe-24.04", "linux-headers-generic-hwe-24.04",
                     "linux-generic", "linux-image-generic", "linux-headers-generic"):
            self.assertEqual("kernel-updates", self.p.package_lock(pkg(name), ctx()).reason, name)
        # A kernel that is neither the running nor the newest one stays removable; the pattern never matches it.
        old = ctx(running="6.14.0-37-generic", newest="6.14.0-37-generic")
        for name in ("linux-image-6.8.0-90-generic", "linux-headers-6.8.0-90-generic", "linux-headers-6.8.0-90",
                     "linux-modules-6.8.0-90-generic"):
            self.assertIsNone(self.p.package_lock(pkg(name), old), name)
        for name in ("linux-image-6.14.0-37-generic", "linux-headers-6.14.0-37-generic"):
            self.assertEqual("kernel", self.p.package_lock(pkg(name), old).reason, name)

    def test_warnings(self) -> None:
        self.assertEqual(self.p.warning("ufw"), "firewall")
        self.assertEqual(self.p.warning("veyon-service"), "veyon")
        for name, kind in (("cups", "printing"), ("bluez", "bluetooth"), ("modemmanager", "modem"),
                           ("avahi-daemon", "discovery"), ("earlyoom", "memory"), ("gnome-keyring", "keyring"),
                           ("light-locker", "screen-lock")):
            self.assertEqual(self.p.warning(name), kind, name)
        self.assertEqual(self.p.warning("firefox"), "")
        # The kinds of several packages, in their order, each once.
        self.assertEqual(("printing", "bluetooth"), self.p.warnings(["firefox", "cups", "bluez", "cups"]))
        self.assertEqual((), self.p.warnings([]))

    def test_the_desktop_parts_the_lock_list_already_calls_needed_are_locked(self) -> None:
        # Final review F1: the Xfce power manager and notifications (their autostart files are locked), the login
        # screens, sound and gvfs (USB sticks, the Trash and network folders in Thunar), which nothing locked needs on
        # Xfce.
        for name in ("xfce4-power-manager", "xfce4-notifyd", "slick-greeter", "lightdm-gtk-greeter", "pipewire",
                     "pipewire-pulse", "wireplumber", "gvfs", "gvfs-daemons", "gvfs-backends"):
            self.assertEqual("session", self.p.package_lock(pkg(name), ctx(metas=())).reason, name)

    def test_what_the_computer_needs_to_start_and_show_its_desktop_is_locked(self) -> None:
        for name in ("cryptsetup", "cryptsetup-initramfs", "cryptsetup-bin", "lvm2", "dmsetup", "mdadm",
                     "initramfs-tools", "initramfs-tools-core", "initramfs-tools-bin", "btrfs-progs", "xfsprogs",
                     "efibootmgr", "mokutil", "xserver-xorg-core", "xserver-xorg", "xserver-xorg-input-libinput",
                     "xserver-xorg-input-all", "linux-firmware"):
            self.assertEqual("core", self.p.package_lock(pkg(name), ctx()).reason, name)

    def test_the_kept_removable_packages_stay_unlocked(self) -> None:
        for name in ("xorg", "casper", "secureboot-db", "openssh-client", "network-manager-openvpn",
                     "network-manager-openvpn-gnome", "console-setup", "man-db", "cups", "avahi-daemon"):
            self.assertIsNone(self.p.package_lock(pkg(name), ctx()), name)

    def test_the_packages_that_make_the_desktop_caramos_stay(self) -> None:
        # im-config, which caramos-desktop-* needs, would otherwise take it along.
        shipped = load_protected(Path(__file__).resolve().parents[1] / "usr/share/caramos-app-center/protected.json")
        for name in ("caramos-desktop-cinnamon", "caramos-desktop-xfce", "caramos-settings-common",
                     "caramos-settings-cinnamon", "caramos-settings-xfce", "caramos-branding", "caramos-artwork"):
            self.assertEqual("caramos", shipped.package_lock(pkg(name), ctx()).reason, name)
        self.assertIsNone(shipped.package_lock(pkg("caramos-waydroid"), ctx()))   # apps of the catalog can go

    def test_shipped_protected_json_loads_and_locks_core(self) -> None:
        self.assertEqual(self.p.package_lock(pkg("apt"), ctx()).reason, "core")
        self.assertEqual(self.p.package_lock(pkg("dpkg"), ctx()).reason, "core")
        self.assertEqual(self.p.package_lock(pkg("caramos-ota"), ctx()).reason, "caramos")
        self.assertEqual(self.p.service_lock("NetworkManager.service").reason, "core")


class AptSimRunTest(unittest.TestCase):
    """protected.apt_sim_run, the window's removal runner, with subprocess.run faked."""

    def run_with(self, code: int, out: str = "out\n", err: str = "err\n") -> str:
        done = subprocess.CompletedProcess(["apt-get"], code, out, err)
        with mock.patch.object(protected.subprocess, "run", return_value=done):
            return protected.apt_sim_run(["apt-get", "-s", "remove", "--", "cups"])

    def test_exit_100_gives_stdout_and_stderr(self) -> None:
        text = self.run_with(100, "The following packages have unmet dependencies:\n yelp : Depends: x\n",
                             "E: Error, pkgProblemResolver::Resolve generated breaks\n")
        self.assertIn("unmet dependencies", text)
        self.assertIn("E: Error, pkgProblemResolver", text)

    def test_apt_runs_in_english_whatever_the_session_language(self) -> None:
        done = subprocess.CompletedProcess(["apt-get"], 0, "", "")
        with mock.patch.dict(protected.os.environ, {"LANG": "vi_VN.UTF-8", "LANGUAGE": "vi"}), \
                mock.patch.object(protected.subprocess, "run", return_value=done) as run:
            protected.apt_sim_run(["apt-get", "-s", "autoremove"])
        env = run.call_args.kwargs["env"]
        self.assertEqual("C.UTF-8", env["LC_ALL"])
        self.assertEqual("vi", env["LANGUAGE"])   # LC_ALL wins over it, as checked on real apt

    def test_exit_0_gives_the_output(self) -> None:
        self.assertTrue(self.run_with(0, "Remv cups [1]\n", "").startswith("Remv cups"))

    def test_any_other_exit_code_gives_nothing(self) -> None:
        for code in (1, 2, 99, 101, 127):
            self.assertEqual("", self.run_with(code), code)

    def test_the_simulations_keep_the_old_orphans_and_wait_two_minutes(self) -> None:
        # Final review F6: a plain `remove` never takes the orphans that were there before, whatever apt.conf says.
        # F10: three simulations run in a row before the dialog, each slow on a hard disk.
        self.assertEqual(SIM, protected.APT_SIM)
        done = subprocess.CompletedProcess(["apt-get"], 0, "", "")
        with mock.patch.object(protected.subprocess, "run", return_value=done) as run:
            protected.apt_sim_run([*protected.APT_SIM, "autoremove"])
        self.assertEqual(120, run.call_args.kwargs["timeout"])

    def test_a_missing_program_or_a_timeout_gives_nothing(self) -> None:
        for error in (OSError("no apt"), subprocess.TimeoutExpired("apt-get", 20)):
            with mock.patch.object(protected.subprocess, "run", side_effect=error):
                self.assertEqual("", protected.apt_sim_run(["apt-get"]))

    def test_the_default_removal_runner_is_this_one_and_the_helper_keeps_detect_run(self) -> None:
        import inspect
        from caramos_app_center import rowmodel
        self.assertIs(protected.apt_sim_run, inspect.signature(rowmodel.entry_removal_plan).parameters["run"].default)
        self.assertIs(protected.detect._run, inspect.signature(protected.check_helper_removal).parameters["run"].default)


class LoadTest(unittest.TestCase):
    def load(self, text: str):
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / "protected.json"
            path.write_text(text)
            return load_protected(path)

    def good(self) -> dict:
        return json.loads(SHIPPED.read_text())

    def test_malformed_json_raises(self) -> None:
        for text in ("{not json", "[]", "", json.dumps({"schema": 2})):
            with self.assertRaises(protected.ProtectedError, msg=text):
                self.load(text)

    def test_missing_key_wrong_type_bad_reason_bad_warn_raise(self) -> None:
        data = self.good()
        del data["services"]
        with self.assertRaises(protected.ProtectedError):
            self.load(json.dumps(data))
        data = self.good()
        data["packages"] = ["apt"]
        with self.assertRaises(protected.ProtectedError):
            self.load(json.dumps(data))
        data = self.good()
        data["packages"]["apt"] = "bogus"
        with self.assertRaises(protected.ProtectedError):
            self.load(json.dumps(data))
        data = self.good()
        data["warn"]["ufw"] = "nope"
        with self.assertRaises(protected.ProtectedError):
            self.load(json.dumps(data))

    def test_missing_file_raises(self) -> None:
        with self.assertRaises(protected.ProtectedError):
            load_protected(Path("/nonexistent/protected.json"))


class PlanTest(unittest.TestCase):
    def setUp(self) -> None:
        self.p = load_protected(SHIPPED)
        self.packages = {n: pkg(n) for n in ("nginx", "nginx-common", "thunderbird", "cinnamon", "oldorphan",
                                             "libfoo", "linux-image-6.14.0-37-generic")}

    def table(self, plain: str, auto: str, both: str, pkgs=("nginx",)):
        return fake_run({("remove", "--", *pkgs): plain, ("autoremove",): auto,
                         ("remove", "--autoremove", "--", *pkgs): both})

    def test_plan_removal_collects_orphans_created_only(self) -> None:
        run = self.table(remv("nginx"), remv("oldorphan"), remv("nginx", "nginx-common", "oldorphan"))
        plan = protected.plan_removal(["nginx"], self.packages, self.p, ctx(), run)
        self.assertTrue(plan.ok)
        self.assertEqual(plan.removed, ("nginx",))
        self.assertEqual(plan.orphans, ("nginx-common",))
        self.assertEqual(plan.all_packages, ("nginx", "nginx-common"))

    def test_plan_removal_refuses_when_locked_pulled(self) -> None:
        run = self.table(remv("thunderbird", "cinnamon"), remv(), remv("thunderbird", "cinnamon"),
                         pkgs=("thunderbird",))
        plan = protected.plan_removal(["thunderbird"], self.packages, self.p,
                                      ctx(metas=("mint-meta-cinnamon", "cinnamon")), run)
        self.assertFalse(plan.ok)
        self.assertEqual(plan.error, "locked")
        self.assertIn(("cinnamon", "session"), plan.locked)

    def test_a_package_of_the_other_desktops_session_is_locked_in_the_plan(self) -> None:
        self.packages["xfce4-panel"] = pkg("xfce4-panel")
        run = self.table(remv("thunderbird", "xfce4-panel"), remv(), remv("thunderbird", "xfce4-panel"),
                         pkgs=("thunderbird",))
        plan = protected.plan_removal(["thunderbird"], self.packages, self.p,
                                      protected.lock_context(self.packages, self.p, "6.14.0-37-generic"), run)
        self.assertFalse(plan.ok)
        self.assertEqual("locked", plan.error)
        self.assertIn(("xfce4-panel", "session"), plan.locked)

    def test_a_removal_that_takes_the_xfce_notifications_is_locked(self) -> None:
        self.packages.update({n: pkg(n) for n in ("xfce4-notifyd", "xfce4-notifyd-extras")})
        run = self.table(remv("xfce4-notifyd-extras", "xfce4-notifyd"), remv(),
                         remv("xfce4-notifyd-extras", "xfce4-notifyd"), pkgs=("xfce4-notifyd-extras",))
        plan = protected.plan_removal(["xfce4-notifyd-extras"], self.packages, self.p,
                                      protected.lock_context(self.packages, self.p, "6.14.0-37-generic"), run)
        self.assertEqual("locked", plan.error)
        self.assertEqual((("xfce4-notifyd", "session"),), plan.locked)

    def test_the_plan_names_the_warnings_of_everything_it_takes(self) -> None:
        # Final review F8: a removal that takes cups along, as a dependent or an orphan, warns about printing.
        self.packages.update({n: pkg(n) for n in ("cups", "printer-app", "avahi-daemon")})
        run = self.table(remv("printer-app", "cups"), remv(), remv("printer-app", "cups", "avahi-daemon"),
                         pkgs=("printer-app",))
        plan = protected.plan_removal(["printer-app"], self.packages, self.p, ctx(), run)
        self.assertTrue(plan.ok)
        self.assertEqual(("discovery", "printing"), plan.warnings)   # avahi-daemon, cups: the package order
        quiet = protected.plan_removal(["nginx"], self.packages, self.p, ctx(),
                                       self.table(remv("nginx"), remv(), remv("nginx")))
        self.assertEqual((), quiet.warnings)

    def test_plan_removal_refuses_when_orphan_is_locked(self) -> None:
        run = self.table(remv("nginx"), remv(), remv("nginx", "linux-image-6.14.0-37-generic"))
        plan = protected.plan_removal(["nginx"], self.packages, self.p, ctx(), run)
        self.assertEqual(plan.error, "locked")
        self.assertIn(("linux-image-6.14.0-37-generic", "kernel"), plan.locked)

    def test_a_removal_that_takes_cryptsetup_with_lvm2_is_locked(self) -> None:
        self.packages.update({n: pkg(n) for n in ("lvm2", "cryptsetup")})
        run = self.table(remv("lvm2", "cryptsetup"), remv(), remv("lvm2", "cryptsetup"), pkgs=("lvm2",))
        plan = protected.plan_removal(["lvm2"], self.packages, self.p, ctx(), run)
        self.assertEqual("locked", plan.error)
        self.assertIn(("cryptsetup", "core"), plan.locked)
        self.assertIn(("lvm2", "core"), plan.locked)

    def test_plan_removal_fails_closed_when_simulation_empty(self) -> None:
        plan = protected.plan_removal(["nginx"], self.packages, self.p, ctx(), fake_run({}))
        self.assertFalse(plan.ok)
        self.assertEqual(plan.error, "simulation-failed")

    def test_plan_removal_fails_on_apt_error_line(self) -> None:
        run = self.table(remv("nginx") + "E: Unable to resolve\n", remv(), remv("nginx"))
        plan = protected.plan_removal(["nginx"], self.packages, self.p, ctx(), run)
        self.assertEqual(plan.error, "simulation-failed")

    def test_failed_autoremove_is_a_failed_plan_not_extra_orphans(self) -> None:
        # The real runner returns "" for a nonzero exit: oldorphan existed before and must not be swept up.
        run = self.table(remv("nginx"), "", remv("nginx", "nginx-common", "oldorphan"))
        plan = protected.plan_removal(["nginx"], self.packages, self.p, ctx(), run)
        self.assertEqual(plan.error, "simulation-failed")
        self.assertEqual(plan.all_packages, ())

    def test_failed_remove_autoremove_is_a_failed_plan(self) -> None:
        run = self.table(remv("nginx"), remv("oldorphan"), "")
        self.assertEqual(protected.plan_removal(["nginx"], self.packages, self.p, ctx(), run).error,
                         "simulation-failed")

    def test_removed_must_be_subset_of_remove_autoremove(self) -> None:
        run = self.table(remv("nginx", "libfoo"), remv(), remv("nginx"))
        self.assertEqual(protected.plan_removal(["nginx"], self.packages, self.p, ctx(), run).error,
                         "simulation-failed")

    def test_unknown_name_in_plan_means_stale_inventory(self) -> None:
        run = self.table(remv("nginx"), remv(), remv("nginx", "mystery"))
        plan = protected.plan_removal(["nginx"], self.packages, self.p, ctx(), run)
        self.assertEqual(plan.error, "changed")
        self.assertFalse(plan.ok)
        run = self.table(remv("nginx", "mystery"), remv(), remv("nginx", "mystery"))
        self.assertEqual(protected.plan_removal(["nginx"], self.packages, self.p, ctx(), run).error, "changed")

    def test_empty_inventory_cannot_hide_essential_packages(self) -> None:
        run = self.table(remv("nginx"), remv(), remv("nginx", "coreutils"))
        plan = protected.plan_removal(["nginx"], {}, self.p, ctx(), run)
        self.assertEqual(plan.error, "changed")

    def test_helper_unknown_name_is_changed(self) -> None:
        run = self.table(remv("nginx", "mystery"), "", "", pkgs=("nginx",))
        self.assertEqual(protected.check_helper_removal(["nginx"], self.packages, self.p, ctx(), run), "changed")

    def test_helper_empty_stdout_is_failed(self) -> None:
        run = self.table("", "", "", pkgs=("nginx",))
        self.assertEqual(protected.check_helper_removal(["nginx"], self.packages, self.p, ctx(), run),
                         "simulation-failed")

    def test_default_runner_is_stdout_only_on_success(self) -> None:
        from caramos_app_center import detect
        import inspect
        for fn in (protected.plan_removal, protected.check_helper_removal):
            self.assertIs(inspect.signature(fn).parameters["run"].default, detect._run)

    def test_arch_suffix_dropped_other_arch_kept(self) -> None:
        sim = "Remv nginx:amd64 [1.0]\nRemv libc6:i386 [1.0]\n"
        self.assertEqual(protected.parse_removals(sim), {"nginx", "libc6:i386"})

    def test_removal_that_takes_a_kernel_metapackage_is_locked(self) -> None:
        self.packages["linux-generic-hwe-24.04"] = pkg("linux-generic-hwe-24.04")
        run = self.table(remv("thunderbird", "linux-generic-hwe-24.04"), remv(),
                         remv("thunderbird", "linux-generic-hwe-24.04"), pkgs=("thunderbird",))
        plan = protected.plan_removal(["thunderbird"], self.packages, self.p, ctx(), run)
        self.assertEqual("locked", plan.error)
        self.assertIn(("linux-generic-hwe-24.04", "kernel-updates"), plan.locked)
        self.assertEqual("locked", protected.check_helper_removal(
            ["thunderbird"], self.packages, self.p, ctx(),
            self.table(remv("thunderbird", "linux-generic-hwe-24.04"), remv(), remv(), pkgs=("thunderbird",))))

    def test_apt_resolver_failure_is_needed_with_its_blockers(self) -> None:
        output = ("Reading package lists...\nThe following packages have unmet dependencies:\n"
                  " libgtk-3-0t64 : Depends: libcups2t64 (>= 2.3~b6) but it is not going to be installed\n"
                  " yelp : Depends: libwebkit2gtk-4.1-0 (>= 2.5.3) but it is not going to be installed\n"
                  "E: Error, pkgProblemResolver::Resolve generated breaks, this may be caused by held packages.\n")
        run = self.table(output, remv(), output)
        plan = protected.plan_removal(["nginx"], self.packages, self.p, ctx(), run)
        self.assertEqual("needed", plan.error)
        self.assertFalse(plan.ok)
        self.assertEqual(("libgtk-3-0t64 : Depends: libcups2t64 (>= 2.3~b6) but it is not going to be installed",
                          "yelp : Depends: libwebkit2gtk-4.1-0 (>= 2.5.3) but it is not going to be installed"),
                         plan.blockers)

    def test_unable_to_correct_problems_is_needed_and_blockers_are_cut_at_eight(self) -> None:
        lines = "".join(f" pkg{n} : Depends: x\n" for n in range(12))
        output = ("The following packages have unmet dependencies:\n" + lines +
                  "E: Unable to correct problems, you have held broken packages.\n")
        plan = protected.plan_removal(["nginx"], self.packages, self.p, ctx(), self.table(output, remv(), remv()))
        self.assertEqual("needed", plan.error)
        self.assertEqual(8, len(plan.blockers))
        bare = protected.plan_removal(["nginx"], self.packages, self.p, ctx(), self.table(
            "E: Unable to correct problems, you have held broken packages.\n", remv(), remv()))
        self.assertEqual(("needed", ()), (bare.error, bare.blockers))

    UNMET = ("Reading package lists...\nThe following packages have unmet dependencies:\n"
             " yelp : Depends: libwebkit2gtk-4.1-0 but it is not going to be installed\n")
    RESOLVER = "E: Error, pkgProblemResolver::Resolve generated breaks, this may be caused by held packages.\n"

    def test_a_clean_autoremove_with_a_resolver_failure_in_plain_is_needed_with_plains_blockers(self) -> None:
        other = self.UNMET.replace("yelp", "other") + self.RESOLVER
        run = self.table(self.UNMET + self.RESOLVER, remv(), other)
        plan = protected.plan_removal(["nginx"], self.packages, self.p, ctx(), run)
        self.assertEqual(("needed", ("yelp : Depends: libwebkit2gtk-4.1-0 but it is not going to be installed",)),
                         (plan.error, plan.blockers))

    def test_a_broken_autoremove_is_simulation_failed_not_needed(self) -> None:
        broken = (self.UNMET.replace("yelp", "wps-office") +
                  "E: Unmet dependencies. Try 'apt --fix-broken install' with no packages.\n")
        run = self.table(self.UNMET + self.RESOLVER, broken, self.UNMET + self.RESOLVER)
        plan = protected.plan_removal(["nginx"], self.packages, self.p, ctx(), run)
        self.assertEqual(("simulation-failed", ()), (plan.error, plan.blockers))
        resolver_only = self.table(self.UNMET + self.RESOLVER, "E: Unable to correct problems\n", remv())
        self.assertEqual("simulation-failed",
                         protected.plan_removal(["nginx"], self.packages, self.p, ctx(), resolver_only).error)

    def test_fix_broken_in_plain_is_simulation_failed(self) -> None:
        plain = self.UNMET + "E: Unmet dependencies. Try 'apt --fix-broken install' with no packages.\n"
        plan = protected.plan_removal(["nginx"], self.packages, self.p, ctx(), self.table(plain, remv(), remv()))
        self.assertEqual(("simulation-failed", ()), (plan.error, plan.blockers))

    def test_a_busy_lock_stays_simulation_failed(self) -> None:
        busy = "E: Could not get lock /var/lib/dpkg/lock-frontend. It is held by process 1234 (apt)\n"
        plan = protected.plan_removal(["nginx"], self.packages, self.p, ctx(), self.table(busy, remv(), remv()))
        self.assertEqual(("simulation-failed", ()), (plan.error, plan.blockers))

    def test_a_removal_plan_built_with_five_values_has_no_blockers(self) -> None:
        self.assertEqual((), protected.RemovalPlan(("a",), (), (), (), "x").blockers)

    def test_helper_check_detects_change(self) -> None:
        run = self.table(remv("nginx", "nginx-common", "libfoo"), remv(), remv(), pkgs=("nginx", "nginx-common"))
        self.assertEqual(protected.check_helper_removal(["nginx", "nginx-common"], self.packages, self.p,
                                                        ctx(), run), "changed")

    def test_helper_check_ok_locked_and_failed(self) -> None:
        args = ["nginx", "nginx-common"]
        ok = self.table(remv("nginx", "nginx-common"), remv(), remv(), pkgs=tuple(args))
        self.assertEqual(protected.check_helper_removal(args, self.packages, self.p, ctx(), ok), "")
        locked = self.table(remv("nginx", "nginx-common", "cinnamon"), remv(), remv(), pkgs=tuple(args))
        self.assertEqual(protected.check_helper_removal(args, self.packages, self.p, ctx(), locked), "locked")
        self.assertEqual(protected.check_helper_removal(args, self.packages, self.p, ctx(), fake_run({})),
                         "simulation-failed")


if __name__ == "__main__":
    unittest.main()
