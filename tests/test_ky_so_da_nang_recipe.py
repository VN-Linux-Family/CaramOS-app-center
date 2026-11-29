"""The Ký số đa năng (FlyGo) recipe: which build it installs and how it checks it, the udev rule without the world-writable
mode, and what removing it takes away besides the package: FlyGo's root certificate in the trust store and in each
user's NSS database, and the PKCS#11 module file."""

from __future__ import annotations

import contextlib
import hashlib
import importlib.machinery
import importlib.util
import io
import os
import pwd
import shutil
import subprocess
import tempfile
import unittest
import urllib.error
from pathlib import Path
from unittest.mock import patch

RECIPE = Path(__file__).parents[1] / "usr/share/caramos-app-center/recipes/ky-so-da-nang"
_loader = importlib.machinery.SourceFileLoader("ky_so_da_nang_recipe", str(RECIPE))
recipe = importlib.util.module_from_spec(importlib.util.spec_from_loader(_loader.name, _loader))
_loader.exec_module(recipe)

# FlyGo's release.json on 2026-11-27.
RELEASE = {
    "version": "2026.11.02.1",
    "buildEpoch": "1793610175",
    "assets": [
        {"name": "Ky-so-da-nang-Windows-x64-Setup.exe", "bytes": 10818849,
         "sha256": "a9a8ac7dc143b6cfe21180ea53de916cd54d2fe4aa486a4a891e6231bace2ea1"},
        {"name": "ky-so-da-nang-linux-amd64.deb", "bytes": 10140934,
         "sha256": "1c165356939c8fc0b1915800205a1f128a973439f1c66288299a5f4a4814e991"},
        {"name": "ky-so-da-nang-linux-x86_64.rpm", "bytes": 13094143,
         "sha256": "f1b5de61fa5e0e1654edcb2f57e0ef21ac2ea9c3601856f55ab7a7e154de9e1c"},
    ],
}
# The package's udev rule (2026.11.02.1).
PACKAGE_RULE = """# Allow the active desktop user and pcscd to open the Feitian ePass2003
# composite device. Provider identity is still verified from the public
# certificate by the app before exposing a signer.
SUBSYSTEM=="usb", ATTR{idVendor}=="096e", ATTR{idProduct}=="080a", TAG+="uaccess", MODE="0666"
"""
CERTUTIL_LIST = """
Certificate Nickname                                         Trust Attributes
                                                             SSL,S/MIME,JAR/XPI

Vietnam USB Token Signer EPayment247 Local Root CA           C,,
My Bank Client Certificate                                   u,u,u
Renamed root                                                 C,,
"""


def done(code: int = 0, stdout: str = "") -> subprocess.CompletedProcess:
    return subprocess.CompletedProcess([], code, stdout, "")


class AssetTests(unittest.TestCase):
    def test_takes_the_linux_deb_that_release_json_names(self) -> None:
        self.assertEqual(recipe.PINNED, recipe.newest_asset(RELEASE))
        self.assertEqual("https://signer.flygo.vn/downloads/ky-so-da-nang-linux-amd64.deb", recipe.PINNED.url)

    def test_needs_a_version_a_size_and_a_sha256(self) -> None:
        deb = RELEASE["assets"][1]
        for broken in ({**RELEASE, "version": "latest"}, {**RELEASE, "version": None},
                       {**RELEASE, "assets": [RELEASE["assets"][0]]},
                       {**RELEASE, "assets": [{**deb, "bytes": "10140934"}]},
                       {**RELEASE, "assets": [{**deb, "bytes": True}]},
                       {**RELEASE, "assets": [{**deb, "bytes": 0}]},
                       {**RELEASE, "assets": [{**deb, "bytes": 10 ** 10}]},
                       {**RELEASE, "assets": [{**deb, "sha256": "1C16" + deb["sha256"][4:]}]},
                       {**RELEASE, "assets": [{**deb, "name": "../ky-so-da-nang-linux-amd64.deb"}]},
                       ["not", "an", "object"]):
            with self.subTest(release=broken), self.assertRaises(RuntimeError):
                recipe.newest_asset(broken)

    def test_the_reviewed_build_when_release_json_does_not_answer(self) -> None:
        failure = urllib.error.URLError("timed out")
        with patch.object(recipe, "fetch_release", side_effect=failure), contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(recipe.PINNED, recipe.choose_asset())

    def test_downloads_only_from_flygo_over_https(self) -> None:
        self.assertTrue(recipe.RELEASE_URL.startswith("https://signer.flygo.vn/downloads/"))
        self.assertTrue(recipe.newest_asset(RELEASE).url.startswith(recipe.DOWNLOAD_PREFIX))


class FakeResponse(io.BytesIO):
    def __enter__(self):
        return self

    def __exit__(self, *_exc) -> None:
        self.close()


class DownloadTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)

    def download(self, body: bytes, sha256: str, size: int) -> Path:
        fake = recipe.Asset(recipe.ASSET, recipe.DOWNLOAD_PREFIX + recipe.ASSET, sha256, size, "2099.01.01.1")
        with patch.object(recipe.urllib.request, "urlopen", return_value=FakeResponse(body)), \
                contextlib.redirect_stdout(io.StringIO()):
            return recipe.download(fake, Path(self.tmp.name))

    def test_a_file_that_matches_is_kept_and_one_that_does_not_is_deleted(self) -> None:
        body = b"debian package"
        self.assertEqual(body, self.download(body, hashlib.sha256(body).hexdigest(), len(body)).read_bytes())
        with self.assertRaisesRegex(RuntimeError, "does not match"):
            self.download(body, "0" * 64, len(body))
        with self.assertRaisesRegex(RuntimeError, "does not match"):
            self.download(body + b"more", hashlib.sha256(body).hexdigest(), len(body))
        self.assertEqual([], list(Path(self.tmp.name).iterdir()))

    def test_release_json_has_a_size_limit(self) -> None:
        with patch.object(recipe.urllib.request, "urlopen",
                          return_value=FakeResponse(b" " * (recipe.MAX_RELEASE_JSON + 1))), \
                self.assertRaisesRegex(RuntimeError, "too large"):
            recipe.fetch_release()


class UdevTests(unittest.TestCase):
    def setUp(self) -> None:
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)

    def test_the_world_writable_mode_goes_and_everything_else_stays(self) -> None:
        text = recipe.without_open_mode(PACKAGE_RULE)
        self.assertNotIn('MODE="0666"', text)
        self.assertIn('SUBSYSTEM=="usb", ATTR{idVendor}=="096e", ATTR{idProduct}=="080a", TAG+="uaccess"\n', text)
        self.assertTrue(text.startswith("# Allow the active desktop user"))
        self.assertIsNone(recipe.without_open_mode('SUBSYSTEM=="usb", TAG+="uaccess"\n'))
        self.assertIsNone(recipe.without_open_mode('# MODE="0666" in a comment\n'))
        self.assertEqual('KERNEL=="hidraw*", ATTRS{product}=="a, b", GROUP="plugdev"\n',
                         recipe.without_open_mode('KERNEL=="hidraw*", MODE="666", ATTRS{product}=="a, b", '
                                                  'GROUP="plugdev"\n'))

    def test_a_rule_of_the_same_name_takes_the_package_rule_s_place_and_goes_on_removal(self) -> None:
        package = self.root / "usr/lib/udev/rules.d/70-magic-sign-epass.rules"
        package.parent.mkdir(parents=True)
        package.write_text(PACKAGE_RULE, encoding="utf-8")
        harmless = self.root / "usr/lib/udev/rules.d/71-other.rules"
        harmless.write_text('SUBSYSTEM=="usb", TAG+="uaccess"\n', encoding="utf-8")
        rules = self.root / "etc/udev/rules.d"
        written = recipe.write_rules([package, harmless], rules)
        self.assertEqual([rules / "70-magic-sign-epass.rules"], written)
        text = written[0].read_text(encoding="utf-8")
        self.assertTrue(text.startswith(recipe.RULE_MARK))
        self.assertNotIn('MODE="0666"', text.split("\n", 3)[-1])
        self.assertEqual(0o644, written[0].stat().st_mode & 0o777)
        someone_elses = rules / "99-local.rules"
        someone_elses.write_text('# my own rule\n', encoding="utf-8")
        self.assertEqual(written, recipe.remove_rules(rules))
        self.assertEqual([someone_elses], list(rules.iterdir()))

    def test_the_package_rules_come_from_dpkg(self) -> None:
        listing = "/.\n/usr/lib/udev/rules.d\n/usr/lib/udev/rules.d/70-magic-sign-epass.rules\n/opt/magic-sign/magic_sign\n"
        with patch.object(recipe.subprocess, "run", return_value=done(0, listing)):
            self.assertEqual([Path("/usr/lib/udev/rules.d/70-magic-sign-epass.rules")], recipe.package_rules())


@unittest.skipIf(shutil.which("openssl") is None, "openssl not installed")
class RootCertificateTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        folder = tempfile.TemporaryDirectory()
        cls.addClassCleanup(folder.cleanup)
        cls.keys = Path(folder.name)
        cls.flygo = cls.certificate("/C=VN/O=Vietnam USB Token Signer/CN=Vietnam USB Token Signer EPayment247 Local Root CA")
        cls.other = cls.certificate("/C=VN/O=Some Bank/CN=Some Bank Root")

    @classmethod
    def certificate(cls, subject: str) -> str:
        name = hashlib.sha256(subject.encode()).hexdigest()[:8]
        subprocess.run(["openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes", "-days", "1", "-subj", subject,
                        "-keyout", str(cls.keys / f"{name}.key"), "-out", str(cls.keys / f"{name}.pem")],
                       check=True, capture_output=True)
        return (cls.keys / f"{name}.pem").read_text(encoding="utf-8")

    def setUp(self) -> None:
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        self.ca_dir = self.root / "ca-certificates"
        self.ca_dir.mkdir()
        self.bundle = self.root / "ca-certificates.crt"
        self.bundle.write_text(self.other, encoding="utf-8")

    def test_finds_flygo_s_root_by_file_name_fingerprint_or_organisation(self) -> None:
        (self.ca_dir / recipe.CA_FILE_NAME).write_text("not even a certificate", encoding="utf-8")
        (self.ca_dir / "renamed.crt").write_text(self.flygo, encoding="utf-8")
        (self.ca_dir / "company").mkdir()
        (self.ca_dir / "company/bank.crt").write_text(self.other, encoding="utf-8")
        (self.ca_dir / "link.crt").symlink_to(self.ca_dir / "renamed.crt")
        found = recipe.flygo_root_files(self.ca_dir)
        self.assertEqual([self.ca_dir / recipe.CA_FILE_NAME, self.ca_dir / "renamed.crt"], found)
        der = recipe.pem_certificates(self.other)[0]
        with patch.object(recipe, "CA_SHA256", hashlib.sha256(der).hexdigest()):
            self.assertTrue(recipe.is_flygo_root(der))
        self.assertFalse(recipe.is_flygo_root(der))
        self.assertEqual("Vietnam USB Token Signer", recipe.subject_organization(recipe.pem_certificates(self.flygo)[0]))

    def test_removing_it_rebuilds_the_trust_store_only_when_needed(self) -> None:
        with patch.object(recipe.subprocess, "run", wraps=subprocess.run) as run:
            self.assertEqual([], recipe.remove_system_root(self.ca_dir, self.bundle))
        self.assertNotIn(["update-ca-certificates", "--fresh"], [call.args[0] for call in run.call_args_list])

        (self.ca_dir / recipe.CA_FILE_NAME).write_text(self.flygo, encoding="utf-8")
        calls = []
        real_run = subprocess.run

        def fake_run(args, **kwargs):
            calls.append(args)
            return done() if args[0] == "update-ca-certificates" else real_run(args, **kwargs)

        with patch.object(recipe.subprocess, "run", side_effect=fake_run):
            self.assertEqual([self.ca_dir / recipe.CA_FILE_NAME], recipe.remove_system_root(self.ca_dir, self.bundle))
        self.assertIn(["update-ca-certificates", "--fresh"], calls)
        self.assertEqual([], list(self.ca_dir.iterdir()))

        # The file is gone already but the bundle still has the root: rebuild it.
        self.bundle.write_text(self.other + self.flygo, encoding="utf-8")
        der = recipe.pem_certificates(self.flygo)[0]
        calls.clear()
        with patch.object(recipe, "CA_SHA256", hashlib.sha256(der).hexdigest()), \
                patch.object(recipe.subprocess, "run", side_effect=fake_run):
            recipe.remove_system_root(self.ca_dir, self.bundle)
        self.assertIn(["update-ca-certificates", "--fresh"], calls)

    def test_each_user_s_nss_database_loses_the_root_whatever_its_nickname(self) -> None:
        home = self.root / "home/lan"
        (home / recipe.NSS_DIR).mkdir(parents=True)
        (home / recipe.NSS_DIR / "cert9.db").write_bytes(b"")
        user = pwd.struct_passwd(("lan", "x", 1000, 1000, "", str(home), "/bin/bash"))
        deletions = {"Vietnam USB Token Signer EPayment247 Local Root CA": 2, "Renamed root": 1}
        commands = []

        def fake_as_user(who, command):
            commands.append(command)
            self.assertEqual("lan", who.pw_name)
            if command[:2] == ["certutil", "-L"] and "-n" not in command:
                return done(0, CERTUTIL_LIST)
            if command[:2] == ["certutil", "-L"]:
                nickname = command[command.index("-n") + 1]
                return done(0, self.flygo if nickname == "Renamed root" else self.other)
            if command[:2] == ["certutil", "-D"]:
                nickname = command[command.index("-n") + 1]
                if deletions.get(nickname, 0) > 0:
                    deletions[nickname] -= 1
                    return done()
                return done(255)
            raise AssertionError(command)

        with patch.object(recipe, "as_user", side_effect=fake_as_user), \
                patch.object(recipe.shutil, "which", return_value="/usr/bin/certutil"):
            self.assertEqual(3, recipe.remove_user_roots(user))
        self.assertEqual({"Vietnam USB Token Signer EPayment247 Local Root CA": 0, "Renamed root": 0}, deletions)
        deleted = [command[command.index("-n") + 1] for command in commands if command[:2] == ["certutil", "-D"]]
        self.assertNotIn("My Bank Client Certificate", deleted)
        self.assertTrue(all(f"sql:{home / recipe.NSS_DIR}" in command for command in commands))

    def test_a_user_without_an_nss_database_is_left_alone(self) -> None:
        user = pwd.struct_passwd(("lan", "x", 1000, 1000, "", str(self.root), "/bin/bash"))
        with patch.object(recipe, "as_user", side_effect=AssertionError("must not run")):
            self.assertEqual(0, recipe.remove_user_roots(user))


class NicknameTests(unittest.TestCase):
    def test_reads_the_nicknames_of_certutil_l(self) -> None:
        self.assertEqual(["Vietnam USB Token Signer EPayment247 Local Root CA", "My Bank Client Certificate",
                          "Renamed root"], recipe.certutil_nicknames(CERTUTIL_LIST))


class MainTests(unittest.TestCase):
    def test_install_hands_the_checked_deb_to_apt_then_writes_the_udev_rule(self) -> None:
        calls = []

        def fake_run(args, **_kwargs):
            calls.append(args)
            return done()

        out = io.StringIO()
        with tempfile.TemporaryDirectory() as tmp:
            staged = Path(tmp) / recipe.ASSET
            staged.write_bytes(b"deb")
            with patch.object(recipe, "choose_asset", return_value=recipe.PINNED), \
                    patch.object(recipe, "download", return_value=staged), \
                    patch.object(recipe, "package_name", return_value="ky-so-da-nang"), \
                    patch.object(recipe, "package_rules", return_value=[Path("/usr/lib/udev/rules.d/x.rules")]), \
                    patch.object(recipe, "write_rules", return_value=[Path("/etc/udev/rules.d/x.rules")]) as write, \
                    patch.object(recipe.subprocess, "run", side_effect=fake_run), contextlib.redirect_stdout(out):
                self.assertEqual(0, recipe.main(["ky-so-da-nang", "install"]))
        write.assert_called_once_with([Path("/usr/lib/udev/rules.d/x.rules")])
        self.assertTrue(calls[0][calls[0].index("-y") + 1].endswith(recipe.ASSET))
        self.assertIn(["udevadm", "control", "--reload-rules"], calls)
        self.assertEqual("Ký số đa năng 2026.11.02.1 is installed.", out.getvalue().splitlines()[-1])

    def test_only_the_ky_so_da_nang_package_is_installed(self) -> None:
        out = io.StringIO()
        with tempfile.TemporaryDirectory() as tmp:
            staged = Path(tmp) / recipe.ASSET
            staged.write_bytes(b"deb")
            with patch.object(recipe, "choose_asset", return_value=recipe.PINNED), \
                    patch.object(recipe, "download", return_value=staged), \
                    patch.object(recipe, "package_name", return_value="evil"), \
                    patch.object(recipe.subprocess, "run", side_effect=AssertionError("apt must not run")), \
                    contextlib.redirect_stdout(out):
                self.assertEqual(1, recipe.main(["ky-so-da-nang", "install"]))
        self.assertIn("is not the ky-so-da-nang package", out.getvalue().splitlines()[-1])

    def test_remove_cleans_up_even_when_apt_fails(self) -> None:
        for apt_code, expected in ((0, 0), (100, 1)):
            with self.subTest(apt=apt_code):
                out = io.StringIO()
                with patch.object(recipe.subprocess, "run", return_value=done(apt_code)) as run, \
                        patch.object(recipe, "clean_up") as clean_up, contextlib.redirect_stdout(out):
                    self.assertEqual(expected, recipe.main(["ky-so-da-nang", "remove"]))
                clean_up.assert_called_once_with()
                self.assertEqual(["remove", "-y", "ky-so-da-nang"], run.call_args.args[0][-3:])

    def test_clean_up_tries_every_step_and_reports_what_failed(self) -> None:
        user = pwd.struct_passwd(("lan", "x", 1000, 1000, "", "/home/lan", "/bin/bash"))
        out = io.StringIO()
        with patch.object(recipe, "remove_rules", return_value=[]), \
                patch.object(recipe, "remove_system_root", side_effect=RuntimeError("update-ca-certificates failed")), \
                patch.object(recipe, "local_users", return_value=[user]), \
                patch.object(recipe, "remove_user_roots", return_value=1) as roots, \
                patch.object(recipe, "remove_module_file", return_value=True) as module, \
                contextlib.redirect_stdout(out), self.assertRaisesRegex(RuntimeError, "update-ca-certificates"):
            recipe.clean_up()
        roots.assert_called_once_with(user)
        module.assert_called_once_with(user)

    def test_the_module_file_is_removed_as_its_user(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            module = Path(tmp) / recipe.MODULE_FILE
            module.parent.mkdir(parents=True)
            module.write_text("module: /opt/magic-sign/libvietnam_usb_token_pkcs11.so\n", encoding="utf-8")
            user = pwd.struct_passwd(("lan", "x", 1000, 1000, "", tmp, "/bin/bash"))
            with patch.object(recipe, "as_user", return_value=done()) as as_user:
                self.assertTrue(recipe.remove_module_file(user))
            as_user.assert_called_once_with(user, ["rm", "-f", "--", str(module)])
            os.unlink(module)
            self.assertFalse(recipe.remove_module_file(user))

    def test_the_people_s_accounts_only(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            entries = [pwd.struct_passwd((name, "x", uid, uid, "", home, "/bin/sh"))
                       for name, uid, home in (("root", 0, tmp), ("lan", 1000, tmp), ("nobody", 65534, tmp),
                                               ("gone", 1001, f"{tmp}/missing"), ("syslog", 104, tmp))]
            with patch.object(recipe.pwd, "getpwall", return_value=entries):
                self.assertEqual(["lan"], [entry.pw_name for entry in recipe.local_users()])


if __name__ == "__main__":
    unittest.main()
