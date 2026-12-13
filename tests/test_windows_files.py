"""Windows installers opened on CaramOS (windows_files.py): the name rules shared with the VNLF app site, the version
information read from .exe files, the site's list of alternatives, what the App Center offers, and what a report sends."""

from __future__ import annotations

import json
import os
import struct
import tempfile
import unittest
from pathlib import Path

from caramos_app_center import windows_files as wf
from caramos_app_center.catalog import load_catalog

ROOT = Path(__file__).parents[1]
DATA = ROOT / "usr/share/caramos-app-center"


# --- A small PE file with a version resource, built the way linkers lay it out ------------------------------------

def _pad4(data: bytes) -> bytes:
    return data + b"\0" * (-len(data) % 4)


def _block(key: str, value: bytes = b"", children: list[bytes] = (), text: bool = False) -> bytes:
    key_part = _pad4(b"\0" * 6 + (key + "\0").encode("utf-16-le"))[6:]
    value_part = _pad4(value) if value else b""
    child_part = b"".join(_pad4(child) for child in children)
    total = 6 + len(key_part) + len(value_part) + len(child_part)
    value_length = len(value) // 2 if text else len(value)
    return struct.pack("<HHH", total, value_length, 1 if text else 0) + key_part + value_part + child_part


def version_info(strings: dict[str, str], table: str = "040904b0") -> bytes:
    string_blocks = [_block(key, (value + "\0").encode("utf-16-le"), text=True) for key, value in strings.items()]
    fixed = struct.pack("<13I", 0xFEEF04BD, 0x00010000, *([0] * 11))
    return _block("VS_VERSION_INFO", fixed, [
        _block("StringFileInfo", children=[_block(table, children=string_blocks, text=True)], text=True),
        _block("VarFileInfo", children=[_block("Translation", struct.pack("<HH", 0x409, 1200))], text=True),
    ])


def pe_file(strings: dict[str, str] | None, plus: bool = False) -> bytes:
    section_rva, section_raw = 0x1000, 0x400
    resource = b""
    if strings is not None:
        version = version_info(strings)
        # root (type 16) -> name 1 -> language 0x409 -> data entry -> data
        root = struct.pack("<IIHHHH", 0, 0, 0, 0, 0, 1) + struct.pack("<II", 16, 0x80000000 | 24)
        names = struct.pack("<IIHHHH", 0, 0, 0, 0, 0, 1) + struct.pack("<II", 1, 0x80000000 | 48)
        langs = struct.pack("<IIHHHH", 0, 0, 0, 0, 0, 1) + struct.pack("<II", 0x409, 72)
        data_entry = struct.pack("<IIII", section_rva + 88, len(version), 0, 0)
        resource = root + names + langs + data_entry + version
    optional_size = 240 if plus else 224
    coff = struct.pack("<HHIIIHH", 0x8664 if plus else 0x14C, 1, 0, 0, 0, optional_size, 0x0102)
    optional = bytearray(optional_size)
    struct.pack_into("<H", optional, 0, 0x20B if plus else 0x10B)
    directories, count_at = (112, 108) if plus else (96, 92)
    struct.pack_into("<I", optional, count_at, 16)
    if resource:
        struct.pack_into("<II", optional, directories + 16, section_rva, len(resource))
    section = struct.pack("<8sIIIIIIHHI", b".rsrc", len(resource), section_rva, len(_pad4(resource)) or 4,
                          section_raw, 0, 0, 0, 0, 0x40000040)
    header = bytearray(b"MZ" + b"\0" * 0x3E)
    struct.pack_into("<I", header, 0x3C, 0x80)
    header += b"\0" * (0x80 - len(header))
    header += b"PE\0\0" + coff + bytes(optional) + section
    header += b"\0" * (section_raw - len(header))
    return bytes(header) + _pad4(resource or b"\0\0\0\0")


class NameTests(unittest.TestCase):
    """The same cases as the site's backend/src/lib/names.test.ts."""

    def test_name_key(self) -> None:
        self.assertEqual("microsoftoffice", wf.name_key("Microsoft Office"))
        self.assertEqual("notepad++", wf.name_key("Notepad++"))
        self.assertEqual("coccoc", wf.name_key("Cốc Cốc"))
        self.assertEqual("dohoa", wf.name_key("Đồ hoạ"))
        self.assertEqual("7zip", wf.name_key("7-Zip"))

    def test_installer_file_names(self) -> None:
        for file_name, key in (("ZaloSetup-24.9.1.exe", "zalo"), ("UniKeyNT.exe", "unikeynt"), ("EVKey64.exe", "evkey"),
                               ("7z2408-x64.exe", "7z"), ("npp.8.6.4.Installer.x64.exe", "npp"),
                               ("Firefox Setup 133.0.exe", "firefox"), ("vlc-3.0.21-win64.exe", "vlc"),
                               ("UltraViewer_setup_6.6_vi.exe", "ultraviewer"),
                               ("TeamViewer_Setup_x64.exe", "teamviewer"),
                               ("OfficeSetup.exe", "office"), ("CocCocSetup.exe", "coccoc"),
                               ("GoogleDriveSetup.exe", "googledrive"), ("idman642build25.exe", "idman"),
                               ("AcroRdrDC2300820360_en_US.exe", "acrordrdc"),
                               ("FoxitPDFReader20232_enu_Setup_Prom.exe", "foxitpdfreader"),
                               ("LibreOffice_24.2.0_Win_x86-64.msi", "libreoffice"),
                               ("OBS-Studio-30.0-Full-Installer-x64.exe", "obsstudio")):
            self.assertIn(key, wf.lookup_keys(file_name), file_name)

    def test_longer_keys_first(self) -> None:
        keys = wf.lookup_keys("Microsoft 365 Apps for business")
        self.assertLess(keys.index("microsoft365"), keys.index("microsoft"))
        self.assertEqual("microsoft365appsforbusiness", keys[0])

    def test_bare_setup_and_product_name(self) -> None:
        self.assertEqual([], wf.lookup_keys("setup.exe"))
        self.assertEqual(["zalo"], wf.installer_keys("setup.exe", "Zalo"))
        self.assertEqual("zalo", wf.installer_keys("ZaloSetup-24.9.1.exe", "Zalo")[0])

    def test_group_key(self) -> None:
        self.assertEqual("zalo", wf.group_key("ZaloSetup-24.9.1.exe"))
        self.assertEqual("zalo", wf.group_key("ZaloSetup-24.10.0.exe"))
        self.assertEqual("app", wf.group_key("app2.exe"))
        self.assertEqual("openkey", wf.group_key("OpenKey64-v2.0.5.exe"))
        self.assertEqual("phanmemketoanx", wf.group_key("Phần mềm Kế toán X 2.1"))
        self.assertEqual("7zip", wf.group_key("7-Zip 24.08 (x64)"))

    def test_installer_names(self) -> None:
        for name in ("a.exe", "B.MSI", "x.msix", "y.appxbundle"):
            self.assertTrue(wf.is_installer_name(name), name)
        for name in ("a.zip", "exe", "a.exe.txt"):
            self.assertFalse(wf.is_installer_name(name), name)


class FileTests(unittest.TestCase):
    def setUp(self) -> None:
        self.dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.dir.cleanup)

    def write(self, name: str, data: bytes) -> str:
        path = os.path.join(self.dir.name, name)
        with open(path, "wb") as handle:
            handle.write(data)
        return path

    def test_reads_the_version_strings(self) -> None:
        for plus in (False, True):
            path = self.write("setup.exe", pe_file({"CompanyName": "VNG Corp", "FileDescription": "Zalo Setup",
                                                    "ProductName": "Zalo", "ProductVersion": "24.9.1"}, plus))
            found = wf.inspect_file(path)
            self.assertEqual(("setup.exe", "Zalo", "VNG Corp", "Zalo Setup"),
                             (found.file_name, found.product_name, found.vendor, found.description), plus)
            self.assertEqual(["zalo"], found.keys)
            self.assertEqual("Zalo", found.title)

    def test_vietnamese_and_messy_strings(self) -> None:
        path = self.write("x.exe", pe_file({"ProductName": "  Phần mềm   Kế toán\tX ", "CompanyName": "***"}))
        found = wf.inspect_file(path)
        self.assertEqual("Phần mềm Kế toán X", found.product_name)
        self.assertEqual("", found.vendor)

    def test_description_when_there_is_no_product_name(self) -> None:
        found = wf.inspect_file(self.write("setup.exe", pe_file({"FileDescription": "UltraViewer Setup"})))
        self.assertEqual("", found.product_name)
        self.assertEqual(["ultraviewer"], found.keys)

    def test_anything_else_gives_the_file_name(self) -> None:
        good = pe_file({"ProductName": "Zalo"})
        for name, data in (("no-resource.exe", pe_file(None)), ("empty.exe", b""), ("mz.exe", b"MZ"),
                           ("text.exe", b"hello world" * 100), ("truncated.exe", good[:len(good) - 40]),
                           ("bad-offset.exe", b"MZ" + b"\0" * 58 + struct.pack("<I", 0xFFFFFFF0)),
                           ("package.msi", b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1" + b"\0" * 504)):
            found = wf.inspect_file(self.write(name, data))
            self.assertEqual(name, found.file_name)
            self.assertEqual(name, found.title, name)
        self.assertEqual("", wf.inspect_file(os.path.join(self.dir.name, "missing.exe")).product_name)

    def test_a_huge_length_is_not_read(self) -> None:
        data = bytearray(pe_file({"ProductName": "Zalo"}))
        struct.pack_into("<I", data, 0x400 + 72 + 4, 500 * 1024 * 1024)  # the data entry's size
        self.assertEqual("", wf.inspect_file(self.write("big.exe", bytes(data))).product_name)


EXPORT = {
    "format": 1, "generated_at": "2026-12-02T04:01:19.383Z", "site": "https://apps.vietnamlinuxfamily.net",
    "software": [
        {"slug": "zalo", "name": "Zalo", "keys": ["zalo", "zalopc"], "alternatives": []},
        {"slug": "microsoft-office", "name": "Microsoft Office", "keys": ["microsoftoffice", "office", "office365"],
         "alternatives": [
             {"app_id": "org.libreoffice.LibreOffice", "slug": "org.libreoffice.LibreOffice", "name": "LibreOffice",
              "flatpak_id": "org.libreoffice.LibreOffice", "is_same": False, "score": 3},
             {"app_id": "x", "slug": "org.onlyoffice.desktopeditors", "name": "ONLYOFFICE",
              "flatpak_id": "org.onlyoffice.desktopeditors", "is_same": False, "score": 1},
             {"app_id": "y", "slug": "some-app", "name": "Some App", "flatpak_id": "io.github.some.App",
              "is_same": False, "score": 0},
             {"app_id": "z", "slug": "no-flatpak", "name": "No Flatpak", "flatpak_id": None, "is_same": False}]},
        {"slug": "coc-coc", "name": "Cốc Cốc", "keys": ["coccoc"],
         "alternatives": [{"app_id": "a", "slug": "org.mozilla.firefox", "name": "Firefox",
                           "flatpak_id": "org.mozilla.firefox", "is_same": False}]},
        {"slug": "spotify", "name": "Spotify", "keys": ["spotify"],
         "alternatives": [{"app_id": "b", "slug": "com.spotify.Client", "name": "Spotify",
                           "flatpak_id": "com.spotify.Client", "is_same": True}]},
        {"slug": "unikey", "name": "UniKey", "keys": ["unikey", "unikeynt"], "alternatives": []},
        {"slug": "Bad Slug", "name": "x", "keys": ["bad"], "alternatives": []},
        {"slug": "evil", "name": "Evil", "keys": ["zalo", "UPPER", "a"],
         "alternatives": [{"slug": "e", "name": "E", "flatpak_id": "not an id; rm -rf /"}]},
    ]}


class ExportTests(unittest.TestCase):
    def test_parse_and_find(self) -> None:
        alternatives = wf.parse_export(EXPORT)
        self.assertNotIn("Bad Slug", alternatives.software)
        self.assertEqual("zalo", alternatives.keys["zalo"])  # the first program keeps a key
        self.assertEqual("", alternatives.software["evil"].alternatives[0].flatpak_id)
        for file_name, product, slug in (("ZaloSetup-24.9.1.exe", "", "zalo"), ("setup.exe", "Zalo", "zalo"),
                                         ("OfficeSetup.exe", "", "microsoft-office"),
                                         ("UniKeyNT.exe", "", "unikey"), ("CocCocSetup.exe", "", "coc-coc")):
            found = alternatives.find(wf.WindowsFile(path="/x/" + file_name, file_name=file_name, product_name=product))
            self.assertEqual(slug, found.slug if found else None, file_name)
        self.assertIsNone(alternatives.find(wf.WindowsFile(path="/x/app2.exe", file_name="app2.exe")))
        self.assertEqual("https://apps.vietnamlinuxfamily.net/alternatives/zalo", alternatives.software["zalo"].url)

    def test_other_formats_are_refused(self) -> None:
        for data in (None, [], {"format": 2, "software": []}, {"format": 1}, {"format": 1, "software": []},
                     {"format": 1, "software": [{"slug": "x"}]}):
            with self.assertRaises(wf.ExportError, msg=repr(data)):
                wf.parse_export(data)

    def test_the_bundled_copy_reads(self) -> None:
        bundled = wf.parse_export(json.loads((DATA / "alternatives.json").read_text(encoding="utf-8")))
        self.assertGreater(len(bundled.software), 200)
        self.assertEqual("zalo", bundled.find(wf.WindowsFile(path="z", file_name="ZaloSetup-24.9.1.exe")).slug)

    def test_cache_then_network_then_copies(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            cache, bundled = Path(tmp) / "cache", Path(tmp) / "bundled.json"
            bundled.write_text(json.dumps(EXPORT))
            fetched = []
            newer = dict(EXPORT, generated_at="fresh")

            def fetch(url, limit):
                fetched.append(url)
                return json.dumps(newer).encode()

            result = wf.load_alternatives(bundled, cache, fetch=fetch, now=lambda: 1e10)
            self.assertEqual("fresh", result.generated_at)
            self.assertEqual([wf.EXPORT_URL], fetched)
            self.assertTrue((cache / "alternatives.json").exists())
            # A copy younger than a day: no network.
            mtime = (cache / "alternatives.json").stat().st_mtime
            wf.load_alternatives(bundled, cache, fetch=fetch, now=lambda: mtime + 60)
            self.assertEqual(1, len(fetched))

            def offline(url, limit):
                raise OSError("no network")

            # Old copy, no network: the old copy.
            self.assertEqual("fresh", wf.load_alternatives(bundled, cache, fetch=offline,
                                                           now=lambda: mtime + 3 * 86400).generated_at)
            # No copy, no network: the package's copy.
            (cache / "alternatives.json").unlink()
            self.assertEqual(EXPORT["generated_at"], wf.load_alternatives(bundled, cache, fetch=offline).generated_at)
            # A broken answer is not kept.
            wf.load_alternatives(bundled, cache, fetch=lambda url, limit: b"<html>", now=lambda: 1e10)
            self.assertFalse((cache / "alternatives.json").exists())
            bundled.unlink()
            with self.assertRaises(wf.ExportError):
                wf.load_alternatives(bundled, cache, fetch=offline)


class SuggestionTests(unittest.TestCase):
    def setUp(self) -> None:
        catalog = load_catalog(DATA / "catalog.json", recipe_dir=None)
        self.flatpaks = wf.catalog_flatpak_ids(catalog)
        self.ids = list(catalog.apps)
        self.alternatives = wf.parse_export(EXPORT)

    def offer(self, slug: str) -> list[wf.Suggestion]:
        return wf.suggestions(self.alternatives.software[slug], self.flatpaks, self.ids)

    def test_the_app_centers_own_apps_come_first(self) -> None:
        offer = self.offer("microsoft-office")
        self.assertEqual(["libreoffice", "onlyoffice", ""], [item.catalog_id for item in offer])
        self.assertEqual("io.github.some.App", offer[2].flatpak_id)

    def test_zalo_and_coc_coc_install_the_app_centers_way(self) -> None:
        self.assertEqual(["zalo-full"], [item.catalog_id for item in self.offer("zalo")])
        self.assertTrue(self.offer("zalo")[0].same)
        self.assertEqual("coccoc", self.offer("coc-coc")[0].catalog_id)
        self.assertEqual("firefox", self.offer("coc-coc")[1].catalog_id)

    def test_the_same_program(self) -> None:
        offer = self.offer("spotify")
        self.assertEqual(("spotify", True), (offer[0].catalog_id, offer[0].same))

    # Owner check 13/12: LINE's installer (LineInst.exe, ProductName "LineInstaller") offered Telegram and Signal, not
    # the App Center's own LINE. The site lists only other programs for LINE; the catalog app with the site's slug as its
    # id is the program itself and comes first.

    def site_list(self) -> wf.Alternatives:
        def alt(flatpak_id: str, name: str) -> wf.Alternative:
            return wf.Alternative(slug=flatpak_id, name=name, flatpak_id=flatpak_id, same=False)

        software = {
            "line": wf.Software("line", "Line", (alt("org.telegram.desktop", "Telegram"), alt("org.signal.Signal", "Signal"))),
            "teamviewer": wf.Software("teamviewer", "TeamViewer", (alt("com.anydesk.Anydesk", "AnyDesk"),)),
            "onedrive": wf.Software("onedrive", "OneDrive", (alt("com.nextcloud.desktopclient.nextcloud", "Nextcloud"),)),
            "gmail": wf.Software("gmail", "Gmail", (alt("org.mozilla.thunderbird", "Thunderbird"),)),
        }
        return wf.Alternatives(software=software, keys={slug: slug for slug in software} | {"lineinst": "line"})

    def test_the_programs_own_app_in_the_catalog_comes_first(self) -> None:
        catalog = load_catalog(DATA / "catalog.json", recipe_dir=None)
        site = self.site_list()
        line = wf.suggestions(site.software["line"], self.flatpaks, catalog.apps)
        self.assertEqual(["line", "telegram", "signal"], [item.catalog_id for item in line])
        # LINE is its Windows app through Wine, the OneDrive client a community build: first, not "made for Linux".
        self.assertFalse(line[0].same)
        self.assertFalse(wf.suggestions(site.software["onedrive"], self.flatpaks, catalog.apps)[0].same)
        teamviewer = wf.suggestions(site.software["teamviewer"], self.flatpaks, catalog.apps)
        self.assertEqual(("teamviewer", True), (teamviewer[0].catalog_id, teamviewer[0].same))
        # The ids alone (no apps to read the source from) still put it first.
        self.assertEqual("line", wf.suggestions(site.software["line"], self.flatpaks, self.ids)[0].catalog_id)
        look = wf.look_at(wf.WindowsFile(path="/tmp/LineInst.exe", file_name="LineInst.exe",
                                         product_name="LineInstaller", vendor="LY Corporation"),
                          site, self.flatpaks, catalog.apps)
        self.assertEqual(("line", "line"), (look.software.slug, look.suggestions[0].catalog_id))

    def test_a_flathub_id_in_other_case_is_the_catalogs_app(self) -> None:
        offer = wf.suggestions(self.site_list().software["gmail"], self.flatpaks, self.ids)
        self.assertEqual([("thunderbird", "org.mozilla.thunderbird")], [(o.catalog_id, o.flatpak_id) for o in offer])

    def test_vietnamese_typing(self) -> None:
        self.assertTrue(wf.types_vietnamese(self.alternatives.software["unikey"]))
        self.assertFalse(wf.types_vietnamese(self.alternatives.software["zalo"]))
        self.assertFalse(wf.types_vietnamese(None))
        self.assertEqual([], self.offer("unikey"))


class LookTests(unittest.TestCase):
    """What the page shows: an installer the list knows, one it does not, and a Windows file that is no installer."""

    setUp = SuggestionTests.setUp

    def look(self, file_name: str, product_name: str = "") -> wf.Look:
        windows_file = wf.WindowsFile(path="/tmp/" + file_name, file_name=file_name, product_name=product_name)
        return wf.look_at(windows_file, self.alternatives, self.flatpaks, self.ids)

    def test_a_known_installer(self) -> None:
        look = self.look("OfficeSetup.exe", "Microsoft Office")
        self.assertTrue(look.installer)
        self.assertEqual("microsoft-office", look.software.slug)
        self.assertEqual(["libreoffice", "onlyoffice", ""], [item.catalog_id for item in look.suggestions])
        self.assertFalse(look.vietnamese_input)

    def test_by_its_file_name_alone(self) -> None:
        look = self.look("ZaloSetup-24.10.1.exe")
        self.assertEqual(("zalo", "zalo-full"), (look.software.slug, look.suggestions[0].catalog_id))

    def test_an_unknown_installer_and_other_windows_files(self) -> None:
        look = self.look("HTKK_5.3.2_setup.msi")
        self.assertEqual((True, None, ()), (look.installer, look.software, look.suggestions))
        self.assertFalse(self.look("msvcp140.dll").installer)
        self.assertIsNone(self.look("msvcp140.dll").software)

    def test_vietnamese_typing(self) -> None:
        look = self.look("unikey46RC2-230919-win64.exe")
        self.assertTrue(look.vietnamese_input)

    def test_without_any_list(self) -> None:
        windows_file = wf.WindowsFile(path="/tmp/a.exe", file_name="ZaloSetup.exe")
        self.assertIsNone(wf.look_at(windows_file, None, self.flatpaks, self.ids).software)


class LauncherTests(unittest.TestCase):
    def test_windows_files_open_the_app_center(self) -> None:
        desktop = (ROOT / "usr/share/applications/caramos-app-center-windows.desktop").read_text(encoding="utf-8")
        lines = desktop.splitlines()
        self.assertIn("Exec=/usr/bin/caramos-app-center --windows-file %f", lines)
        self.assertIn("NoDisplay=true", lines)
        types = next(line for line in lines if line.startswith("MimeType=")).removeprefix("MimeType=").split(";")
        # .exe is application/x-msdownload (alias x-ms-dos-executable) in shared-mime-info, .msi application/x-msi.
        for mime in ("application/x-msdownload", "application/x-ms-dos-executable", "application/x-msi",
                     "application/vnd.microsoft.portable-executable", "application/msix"):
            self.assertIn(mime, types)
        install = (ROOT / "debian/install").read_text(encoding="utf-8")
        self.assertIn("usr/share/applications/caramos-app-center-windows.desktop usr/share/applications/", install)


class ReportTests(unittest.TestCase):
    FILE = wf.WindowsFile(path="/home/someone/Tải về/app2.exe", file_name="app2.exe", product_name="App Two",
                          vendor="Some Vendor", description="App Two Setup")

    def test_only_these_fields_are_sent(self) -> None:
        body = wf.report_body("asked", self.FILE, use="  phần mềm  kế toán \n của công ty ")
        self.assertEqual({"kind": "asked", "file_name": "app2.exe", "product_name": "App Two", "vendor": "Some Vendor",
                          "use": "phần mềm kế toán của công ty"}, body)
        self.assertNotIn("Tải về", json.dumps(body, ensure_ascii=False))
        software = wf.Software(slug="zalo", name="Zalo")
        bare = wf.WindowsFile(path="/a/ZaloSetup.exe", file_name="ZaloSetup.exe")
        self.assertEqual({"kind": "opened", "file_name": "ZaloSetup.exe", "software": "zalo"},
                         wf.report_body("opened", bare, software))
        with self.assertRaises(ValueError):
            wf.report_body("visited", bare)

    def test_answers(self) -> None:
        sent = []

        def post(url, body):
            sent.append((url, body))
            return {"request": {"id": "abc", "status": "pending",
                                "url": "https://apps.vietnamlinuxfamily.net/community-help/abc"}, "counted": True}

        answer = wf.send_report("asked", self.FILE, post=post)
        self.assertEqual(("https://apps.vietnamlinuxfamily.net/community-help/abc", False, "pending"),
                         (answer.url, answer.matched, answer.status))
        self.assertEqual(wf.REPORT_URL, sent[0][0])
        matched = wf.send_report("asked", self.FILE, post=lambda url, body: {
            "matched": {"slug": "zalo", "url": "https://apps.vietnamlinuxfamily.net/alternatives/zalo"}})
        self.assertTrue(matched.matched)
        for answer in ({}, None, {"request": {"url": "https://evil.example/x"}}, {"matched": {"url": "javascript:x"}}):
            with self.assertRaises(wf.ReportError, msg=repr(answer)):
                wf.send_report("asked", self.FILE, post=lambda url, body, answer=answer: answer)

    def test_always_send_is_off_until_chosen(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "conf" / "windows-files.json"
            self.assertFalse(wf.always_send(path))
            wf.set_always_send(True, path)
            self.assertTrue(wf.always_send(path))
            wf.set_always_send(False, path)
            self.assertFalse(wf.always_send(path))
            path.write_text("{broken")
            self.assertFalse(wf.always_send(path))
        self.assertEqual(Path("/h/.config/caramos-app-center/windows-files.json"), wf.settings_file({"HOME": "/h"}))
        self.assertEqual(Path("/c/caramos-app-center"), wf.cache_dir({"HOME": "/h", "XDG_CACHE_HOME": "/c"}))


if __name__ == "__main__":
    unittest.main()
