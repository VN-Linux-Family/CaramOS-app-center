"""Tests for the App Center catalog: the shipped file and the validation rules."""

from __future__ import annotations

import copy
import json
import unittest
from pathlib import Path
from urllib.parse import urlparse

from caramos_app_center.catalog import CatalogError, load_catalog, localized, more_apps_url, parse_catalog
from caramos_app_center.plan import default_selection

ROOT = Path(__file__).parents[1]
DATA = ROOT / "usr/share/caramos-app-center"
CATALOG = DATA / "catalog.json"
RECIPES = DATA / "recipes"


class ShippedCatalogTests(unittest.TestCase):
    def setUp(self) -> None:
        self.catalog = load_catalog(CATALOG, RECIPES, codename="noble")

    def test_loads_with_every_recipe_present_and_executable(self) -> None:
        recipes = {app.recipe for app in self.catalog.apps.values() if app.method == "recipe"}
        self.assertEqual({"wps-office", "google-chrome", "coccoc", "microsoft-edge", "zalo-full", "zoom", "ms-fonts",
                          "exelearning", "anydesk", "vgca-xeonline", "ky-so-da-nang", "veyon-4-11", "veyon-4-7", "chitup-office", "nidooffice",
                          "line", "ventoy", "vscode", "lm-studio", "anythingllm", "zed", "claude-code", "codex", "notion",
                          "dbeaver", "beekeeper-studio", "pgadmin4", "mongodb-compass", "heidisql", "navicat-premium-lite",
                          "tableplus", "claude-desktop", "chatgpt", "cursor", "warp", "sublime-text", "sublime-merge",
                          "crush", "docker", "postman", "hoppscotch", "insomnia", "tabby", "termius", "devin-desktop",
                          "devin-cli", "kiro", "gitkraken", "goose", "opencode", "opencode-desktop", "signal",
                          "element", "mattermost", "slack", "rocketchat", "wechat", "teamviewer", "copilot-cli",
                          "kilo", "cline", "antigravity-cli", "antigravity-ide", "android-studio", "ollama", "drawio", "affine",
                          "clickup", "tailscale",
                          "webex", "dropbox", "mega", "seafile", "onedrive", "vibe", "pinokio",
                          "cherry-studio", "chatbox", "open-webui", "msty-studio", "stability-matrix", "waydroid"},
                         recipes)

    def test_first_run_steps_offer_the_choices_from_issue_46(self) -> None:
        steps = {step.id: step for step in self.catalog.steps}
        self.assertEqual(["office", "browser", "chat", "extras", "media", "education", "business", "signing", "ai", "dev",
                          "database", "devtools"],
                         [step.id for step in self.catalog.steps])
        self.assertEqual({"wps-office", "onlyoffice", "chitup-office", "nidooffice", "libreoffice"}, set(steps["office"].apps))
        self.assertIn("zalo-full", steps["chat"].apps)

    def test_chitup_office_is_second_in_office(self) -> None:
        self.assertEqual(next(step for step in self.catalog.steps if step.id == "office").apps, ("onlyoffice", "chitup-office", "nidooffice", "wps-office", "libreoffice"))
        app = self.catalog.app("chitup-office")
        self.assertEqual((app.name, app.method, app.recipe, app.badge), ("CHITUP Office", "recipe", "chitup-office", ""))
        self.assertEqual(dict(app.detect), {"appimage": "/opt/chitup-office/CHITUP-Office.AppImage"})
        raw = next(a for a in json.loads(CATALOG.read_text(encoding="utf-8"))["apps"] if a["id"] == "chitup-office")
        self.assertEqual(raw["licence"]["class"], "freeware")

    def test_every_step_takes_any_number_and_ticks_nothing(self) -> None:
        raw = json.loads(CATALOG.read_text(encoding="utf-8"))
        for step in raw["steps"]:
            self.assertEqual(step["choice"], "multi", step["id"])
            self.assertEqual(step["default"], [], step["id"])
            self.assertNotIn("allow_none", step, step["id"])
        self.assertEqual({step.id: () for step in self.catalog.steps}, {step.id: step.default for step in self.catalog.steps})
        # An account whose picker memory file is from 0.7.3 or 1.0 still gets nothing ticked.
        nothing = {step.id: set() for step in self.catalog.steps}
        self.assertEqual(nothing, default_selection(self.catalog, set(), unticked={"onlyoffice"}))
        self.assertEqual(nothing, default_selection(self.catalog, {"firefox", "vlc"}, unticked={"onlyoffice"}))

    def test_no_step_has_a_subtitle(self) -> None:
        data = json.loads((DATA / "catalog.json").read_text(encoding="utf-8"))
        self.assertEqual([], [step["id"] for step in data["steps"] if "subtitle" in step])

    def test_education_is_one_group(self) -> None:
        # One group since 1.2 (it was two). Veyon 4.11 and 4.7 (2/12/2026): a lab picks the new version or the one of
        # CaramOS 1.4.
        steps = {step.id: step for step in self.catalog.steps}
        self.assertNotIn("teaching", steps)
        education = steps["education"]
        self.assertEqual({"vi": "Giáo dục", "en": "Education"}, dict(education.title))
        self.assertEqual(["gcompris", "turbowarp", "geogebra", "tuxpaint", "kolourpaint", "ktouch", "klavaro", "tuxtype",
                          "minimouse", "klickety", "thecolor", "polypad-tangram", "kturtle", "thonny", "stellarium",
                          "leocad", "exelearning", "veyon-4-11", "veyon-4-7"], list(education.apps))
        self.assertEqual(set(education.apps), {app.id for app in self.catalog.apps_in("education")})
        self.assertEqual("education", education.web_category)
        self.assertEqual((), education.default)
        self.assertEqual("multi", education.choice)

    def test_learning_apps_for_school_computers(self) -> None:
        # A teacher's request (2026-11-17): CaramOS for school computer labs. Nothing is picked by default, so a
        # home install does not download them; apt where Ubuntu has a current version (lighter than Flatpak
        # runtimes on 2 GB lab computers), Flathub for Scratch 3 and GeoGebra 6.
        education = next(step for step in self.catalog.steps if step.id == "education")
        methods = {app_id: self.catalog.app(app_id).method for app_id in education.apps}
        self.assertEqual({"turbowarp": "flatpak", "geogebra": "flatpak", "leocad": "flatpak", "exelearning": "recipe",
                          "veyon-4-11": "recipe", "veyon-4-7": "recipe",
                          "minimouse": "web", "thecolor": "web", "polypad-tangram": "web"},
                         {app_id: method for app_id, method in methods.items() if method != "apt"})
        self.assertEqual(("org.turbowarp.TurboWarp",), self.catalog.app("turbowarp").targets)
        self.assertEqual(("gcompris-qt",), self.catalog.app("gcompris").targets)

    def test_windows_school_programs_have_a_replacement(self) -> None:
        # What each new app stands in for, in the words its card uses.
        replaces = {"klickety": "Clickomania", "ktouch": "Rapid Typing", "kolourpaint": "Paint", "exelearning": "iSpring"}
        for app_id, program in replaces.items():
            app = self.catalog.app(app_id)
            for language in ("vi", "en"):
                self.assertIn(program, " ".join([app.summary[language], *app.pros[language]]), (app_id, language))
        # Ubuntu's packages: KDE Frameworks 5 like KTurtle and GCompris already use, lighter than the KDE Flatpak runtime.
        self.assertEqual(("klickety",), self.catalog.app("klickety").apt_packages)
        self.assertEqual(("ktouch",), self.catalog.app("ktouch").apt_packages)
        self.assertEqual(("kolourpaint",), self.catalog.app("kolourpaint").apt_packages)
        self.assertEqual(("tuxtype",), self.catalog.app("tuxtype").apt_packages)   # not on Flathub
        # LeoCAD from Flathub (the owner's decision, 2026-11-25): LeoCAD's own 26.09 with its parts library, instead
        # of Ubuntu's 21.06 with a 2023 library.
        self.assertEqual("org.leocad.LeoCAD", self.catalog.app("leocad").flatpak_id)
        self.assertIsNone(self.catalog.app("leocad").detect)
        self.assertEqual({"deb": "exelearning"}, dict(self.catalog.app("exelearning").detect))
        self.assertEqual("vendor-deb", self.catalog.app("exelearning").source)

    def test_websites_as_apps(self) -> None:
        sites = {app.id: app for app in self.catalog.apps.values() if app.method == "web"}
        self.assertEqual({"thecolor", "minimouse", "polypad-tangram"}, set(sites))
        # Amplify's terms (2026-11-25, the owner's decision): Polypad opens in the user's browser, not in a window of
        # ours; the two ad-funded sites open in a window of their own with their ads blocked.
        self.assertFalse(sites["polypad-tangram"].web_window)
        self.assertTrue(sites["thecolor"].web_window and sites["minimouse"].web_window)
        for language in ("vi", "en"):
            self.assertIn("browser" if language == "en" else "trình duyệt", sites["polypad-tangram"].summary[language])
        self.assertEqual("https://www.thecolor.com/", sites["thecolor"].web_url)
        self.assertEqual(("thecolor.com",), sites["thecolor"].web_hosts)
        self.assertEqual("https://www.minimouse.us/", sites["minimouse"].web_url)
        self.assertEqual("https://polypad.amplify.com/tangram", sites["polypad-tangram"].web_url)
        self.assertEqual(("polypad.amplify.com",), sites["polypad-tangram"].web_hosts)
        # Amplify's terms: no portion of Polypad may be blocked or obscured. The ad-funded sites' terms do not
        # forbid it.
        self.assertFalse(sites["polypad-tangram"].block_ads)
        self.assertTrue(sites["thecolor"].block_ads and sites["minimouse"].block_ads)
        for app in sites.values():
            self.assertEqual("website", app.source)
            self.assertIsNone(app.detect)
            # Not the sites' logos: TheColor.com's terms forbid copying any part of the site, and Amplify allows its
            # logos only to partners. Icons of the icon theme instead.
            self.assertEqual("", app.icon, app.id)
            self.assertTrue(app.icon_name, app.id)
            for language in ("vi", "en"):
                self.assertIn("Internet", " ".join(app.cons[language]), app.id)

    def test_remote_help_and_the_workplace_vpn(self) -> None:
        steps = {step.id: step for step in self.catalog.steps}
        self.assertLess(steps["extras"].apps.index("rustdesk"), steps["extras"].apps.index("anydesk"))
        self.assertIn("openconnect", steps["extras"].apps)
        anydesk = self.catalog.app("anydesk")
        self.assertEqual(("recipe", "anydesk", {"deb": "anydesk"}), (anydesk.method, anydesk.recipe, dict(anydesk.detect)))
        openconnect = self.catalog.app("openconnect")
        self.assertEqual(("openconnect", "network-manager-openconnect-gnome"), openconnect.apt_packages)
        self.assertEqual({"deb": "network-manager-openconnect-gnome"}, dict(openconnect.detect))
        self.assertIn("Cisco AnyConnect", openconnect.summary["vi"])
        self.assertIn("Cisco AnyConnect", openconnect.summary["en"])

    def test_chinese_input_from_ubuntu_without_its_recommends(self) -> None:
        # Ticket H-1232: Pinyin for whoever needs it, nothing ticked. Linux Mint installs Recommends, and Pinyin's
        # bring a dictionary manager on Qt WebEngine: 59 packages and 105 MB on CaramOS instead of 17 and 37 MB.
        # Ctrl+Shift+F needs the chttrans module; quick phrases come with fcitx5-modules already, and naming that
        # virtual package here would make a removal take fcitx5-modules, and Lotus with it.
        steps = {step.id: step for step in self.catalog.steps}
        self.assertIn("chinese-input", steps["extras"].apps)
        self.assertEqual((), steps["extras"].default)
        app = self.catalog.app("chinese-input")
        self.assertEqual(("apt", "ubuntu", "tools"), (app.method, app.source, app.category))
        self.assertEqual(("fcitx5-chinese-addons", "fcitx5-pinyin", "fcitx5-table", "fcitx5-module-chttrans",
                          "fcitx5-module-fullwidth", "fcitx5-module-pinyinhelper"), app.apt_packages)
        self.assertNotIn("fcitx5-module-quickphrase", app.apt_packages)
        self.assertFalse(app.recommends)
        self.assertEqual({"deb": "fcitx5-pinyin"}, dict(app.detect))
        self.assertEqual(("", "preferences-desktop-locale"), (app.icon, app.icon_name))
        for language in ("vi", "en"):
            text = " ".join(app.pros[language] + app.cons[language])
            for words in ("Pinyin", "Ctrl+Shift+F", "Fcitx 5", "Lotus"):
                self.assertIn(words, text, language)
        # The names the menu shows for the settings window of Fcitx 5 (fcitx5-configtool.desktop). Pinyin is in its
        # list only once "Only Show Current Language" is unticked, a box that has no Vietnamese translation yet
        # (fcitx5-configtool 5.1 on caramxfce1.5.2, 2026-11-30), so both languages quote it as the window shows it.
        self.assertIn("Cấu hình Fcitx 5", " ".join(app.cons["vi"]))
        self.assertIn("Fcitx 5 Configuration", " ".join(app.cons["en"]))
        for language in ("vi", "en"):
            self.assertIn("“Only Show Current Language”", " ".join(app.cons[language]), language)
        self.assertTrue(all(other.recommends for other in self.catalog.apps.values() if other.id != app.id))

    def test_no_website_goes_through_a_download_mirror(self) -> None:
        """The website button opens the maker's own site, never a stranger's proxy in front of GitHub."""
        self.assertEqual("https://github.com/fcitx/fcitx5-chinese-addons", self.catalog.apps["chinese-input"].website)
        for app in self.catalog.apps.values():
            host = urlparse(app.website).hostname or ""
            with self.subTest(app=app.id, host=host):
                self.assertNotRegex(host, r"^(gh|ghp|ghproxy|gh-proxy|mirror)\.|ghproxy|gh-proxy|\.cloudns\.")

    def test_every_app_can_be_reached_in_the_picker_or_by_search(self) -> None:
        # The store list is hidden (window.py). The picker offers the well-known apps; the others of a kind (twenty AI
        # coding tools, 12/12) are found by search, which lists the catalog's matches first (apps_api.catalog_matches).
        from caramos_app_center.apps_api import catalog_matches

        in_steps = [app_id for step in self.catalog.steps for app_id in step.apps]
        self.assertEqual(len(in_steps), len(set(in_steps)), "an app is in one step only")
        for app in self.catalog.apps.values():
            if app.id not in in_steps:
                with self.subTest(app=app.id):
                    self.assertIn(app, catalog_matches(self.catalog, app.name))

    def test_spotify_from_flathub_and_no_steam(self) -> None:
        # A user's report (2026-11-25): Spotify and Steam installed straight from their makers did not run. Spotify from
        # Flathub, with the music and video apps, nothing ticked. No Steam: Vietnam blocks it (since May 2024), so it
        # cannot update or sign in however it is installed (the owner's decision, 2026-11-25).
        steps = {step.id: step for step in self.catalog.steps}
        self.assertIn("spotify", steps["media"].apps)
        self.assertEqual((), steps["media"].default)
        app = self.catalog.app("spotify")
        self.assertEqual(("com.spotify.Client", "media"), (app.flatpak_id, app.category))
        for language in ("vi", "en"):
            self.assertIn("Spotify", " ".join(app.cons[language]))
        icon = DATA / "icons" / app.icon
        self.assertEqual(b"\x89PNG", icon.read_bytes()[:4])
        self.assertEqual((128, 128), (int.from_bytes(icon.read_bytes()[16:20], "big"),
                                      int.from_bytes(icon.read_bytes()[20:24], "big")))
        self.assertNotIn("steam", self.catalog.apps)
        self.assertNotIn("com.valvesoftware.Steam", {app.flatpak_id for app in self.catalog.apps.values()})
        self.assertFalse((DATA / "icons" / "steam.png").exists())

    def test_veyon_hides_the_veyon_of_ubuntus_archive(self) -> None:
        # Veyon Master from Ubuntu's archive would replace the Veyon the App Center installs for Computer Lab.
        for app_id in ("veyon-4-11", "veyon-4-7"):
            app = self.catalog.app(app_id)
            self.assertIn("veyon-master", app.archive_packages)
            self.assertIn("quản lý học sinh", app.keywords["vi"])

    def test_onedrive_is_the_community_client(self) -> None:
        app = self.catalog.app("onedrive")
        self.assertEqual("community", app.source)
        self.assertIn("onedrive", app.archive_packages)    # Ubuntu's 2.4: too old, the project says
        for words in ("Alex Braunegg", "Norbert Preining", "Microsoft không hỗ trợ"):
            self.assertIn(words, app.warning.body["vi"])
        self.assertIn("systemctl --user enable --now onedrive", " ".join(app.warning.points["vi"]))
        # Ubuntu's caja-dropbox is a second Dropbox launcher, for MATE's file manager.
        self.assertEqual(("caja-dropbox",), self.catalog.app("dropbox").archive_packages)

    def test_photos_video_and_design(self) -> None:
        steps = {step.id: step for step in self.catalog.steps}
        self.assertEqual(("vlc", "spotify", "obs-studio", "kdenlive", "gimp", "inkscape"), steps["media"].apps)
        self.assertEqual(("ms-fonts", "thunderbird", "obsidian", "notion", "affine", "clickup", "drawio", "rustdesk",
                          "anydesk", "teamviewer", "ventoy", "openconnect", "tailscale", "chinese-input"),
                         steps["extras"].apps)
        self.assertEqual("audiovideo", steps["media"].web_category)

    def test_every_app_has_an_icon_and_both_languages(self) -> None:
        for app in self.catalog.apps.values():
            if app.icon:
                self.assertTrue((DATA / "icons" / app.icon).is_file(), app.id)
            else:
                self.assertTrue(app.icon_name, app.id)
            for language in ("vi", "en"):
                self.assertTrue(app.summary[language], app.id)
                self.assertTrue(app.pros[language] and app.cons[language], app.id)

    def test_install_sources_follow_the_flathub_first_rule(self) -> None:
        # Flathub where the publisher-verified app exists, the publisher's package otherwise.
        methods = {app.id: app.method for app in self.catalog.apps.values()}
        for app_id in ("onlyoffice", "libreoffice", "brave", "telegram", "discord", "obs-studio"):
            self.assertEqual("flatpak", methods[app_id], app_id)
        for app_id in ("wps-office", "google-chrome", "microsoft-edge", "coccoc", "zoom"):
            self.assertEqual("recipe", methods[app_id], app_id)
        self.assertEqual("preinstalled", methods["firefox"])

    def test_each_card_says_where_the_app_comes_from(self) -> None:
        # Zalo for Linux is built by VN-Linux-Family/zalo-for-linux, not by Zalo: its card must not say
        # "From the developer". The others say what they install (owner, 2026-12-11: the source label).
        sources = {app.id: app.source for app in self.catalog.apps.values()}
        self.assertEqual("community", sources["zalo-full"])
        for app_id in ("wps-office", "google-chrome", "microsoft-edge", "zoom", "exelearning", "vgca-xeonline",
                       "ky-so-da-nang"):
            self.assertEqual("vendor-deb", sources[app_id], app_id)
        self.assertEqual("vendor-apt", sources["coccoc"])      # coccoc-browser.list
        self.assertEqual("vendor-apt", sources["anydesk"])     # anydesk-stable.list
        self.assertEqual("vendor-appimage", sources["chitup-office"])
        self.assertEqual("vendor-archive", sources["ventoy"])  # the Linux .tar.gz of ventoy/Ventoy
        self.assertEqual("ubuntu", sources["ms-fonts"])        # Ubuntu's ttf-mscorefonts-installer
        self.assertEqual("website", sources["thecolor"])
        self.assertEqual("flathub", sources["telegram"])
        self.assertEqual("ubuntu", sources["vlc"])
        self.assertEqual("caramos", sources["firefox"])
        self.assertEqual("caramos-package", sources["caramos-business"])  # from the CaramOS PPA, not Ubuntu's
        self.assertEqual("caramos-package", sources["caramos-ky-so"])
        self.assertEqual("wine", sources["line"])  # LINE's own Windows app, not a Linux version
        self.assertEqual("vendor-apt", sources["waydroid"])  # repo.waydro.id, Waydroid's own repository

    def test_business_apps(self) -> None:
        # CaramOS Doanh nghiệp: the company's wallpaper and shared folders, a package of the CaramOS PPA.
        app = self.catalog.apps["caramos-business"]
        self.assertEqual("business", app.category)
        self.assertEqual(("caramos-business",), app.apt_packages)
        self.assertEqual({"deb": "caramos-business"}, dict(app.detect))

    def test_remmina_reaches_windows_only_software(self) -> None:
        # The Windows migration kit: MISA SME and HTKK run only on Windows, so an office keeps one Windows computer
        # or server and its staff open it from CaramOS over RDP. Remmina from Ubuntu, with the RDP and VNC plugins
        # and the keyring plugin (a Recommends, which Mint does not install) that saves the password.
        app = self.catalog.apps["remmina"]
        self.assertEqual("business", app.category)
        self.assertEqual(("remmina", "remmina-plugin-rdp", "remmina-plugin-vnc", "remmina-plugin-secret"),
                         app.apt_packages)
        self.assertEqual({"deb": "remmina"}, dict(app.detect))
        self.assertEqual("ubuntu", app.source)
        for language in ("vi", "en"):
            text = " ".join([app.summary[language], *app.pros[language], *app.cons[language]])
            self.assertIn("Windows", text)
            self.assertIn("MISA SME", text)
            self.assertIn("HTKK", text)
        icon = DATA / "icons" / app.icon
        self.assertEqual(b"\x89PNG", icon.read_bytes()[:4])
        self.assertEqual((128, 128), (int.from_bytes(icon.read_bytes()[16:20], "big"),
                                      int.from_bytes(icon.read_bytes()[20:24], "big")))

    def test_the_digital_signature_step(self) -> None:
        # The owner's plan (2026-11-28): a Chữ ký số step with what CaramOS offers (its own Ký số CaramOS, which brings
        # the token software from Ubuntu along), the open-source project and the company's program, each with a short
        # description; the step links to the CaramOS page that explains them, and installing one of the two that
        # CaramOS did not make first asks Cancel / Learn more / Install.
        step = next(step for step in self.catalog.steps if step.id == "signing")
        self.assertEqual(("caramos-ky-so", "vgca-xeonline", "ky-so-da-nang"), step.apps)
        self.assertEqual(("multi", False, ()), (step.choice, step.allow_none, step.default))
        self.assertEqual("Chữ ký số", step.title["vi"])
        self.assertEqual({"vi": "https://caramos.vietnamlinuxfamily.net/chu-ky-so/",
                          "en": "https://caramos.vietnamlinuxfamily.net/en/digital-signatures/"}, dict(step.link.url))
        self.assertEqual("Tìm hiểu về chữ ký số trên CaramOS", step.link.label_text({"LANG": "vi_VN.UTF-8"}))
        self.assertEqual({app.id for app in self.catalog.apps_in("signing")}, set(step.apps))

        # One package of the CaramOS PPA; it depends on pcscd, libccid, opensc and opensc-pkcs11, which the old "Hỗ trợ
        # USB token" entry installed one by one. The page's "Ký số CaramOS" block (#ky-so-caramos) explains it.
        own = self.catalog.app("caramos-ky-so")
        self.assertEqual(("caramos-ky-so",), own.apt_packages)
        self.assertEqual({"deb": "caramos-ky-so"}, dict(own.detect))
        self.assertEqual("caramos-package", own.source)
        self.assertIsNone(own.warning)      # CaramOS's own: installed without the three-button question
        self.assertEqual("", own.badge)
        self.assertTrue(own.website.endswith("/chu-ky-so/#ky-so-caramos"))
        self.assertEqual("caramos-ky-so.png", own.icon)  # the package's own icon (caramos-ky-so), 128 px as the others
        self.assertTrue((DATA / "icons" / own.icon).is_file())
        self.assertNotIn("usb-token", self.catalog.apps)

        anchors = {"vgca-xeonline": "#vgca-xeonline", "ky-so-da-nang": "#ky-so-da-nang"}
        for app_id, anchor in anchors.items():
            app = self.catalog.app(app_id)
            with self.subTest(app=app_id):
                self.assertEqual("", app.badge)
                self.assertEqual("vendor-deb", app.source)
                self.assertEqual(step.link.url["vi"] + anchor, app.warning.learn_more["vi"])
                self.assertEqual(step.link.url["en"] + anchor, app.warning.learn_more["en"])
                for language in ("vi", "en"):
                    self.assertTrue(app.warning.heading[language].endswith("?"))
                    self.assertGreaterEqual(len(app.warning.points[language]), 4)
                # The owner (2026-11-28): the points are VNLF's own reading and may be out of date, said right before
                # them.
                # No-break spaces keep "có thể đã cũ." together, so neither "cũ." nor "đã cũ." ends up alone on the
                # last line (it did in the XeOnline dialog).
                self.assertTrue(app.warning.body["vi"].endswith(
                    "Bọn mình chưa thử nó với token thật. Các điểm dưới đây là phân tích chủ quan của Vietnam Linux "
                    "Family, có\u00a0thể\u00a0đã\u00a0cũ."))
                self.assertTrue(app.warning.body["en"].endswith(
                    "We have not tried it with a real token. The points below are Vietnam Linux Family's own analysis "
                    "and may be out of date."))
        self.assertEqual({"deb": "vgca-signer"}, dict(self.catalog.app("vgca-xeonline").detect))
        self.assertEqual({"deb": "ky-so-da-nang"}, dict(self.catalog.app("ky-so-da-nang").detect))
        xeonline = self.catalog.app("vgca-xeonline").warning
        self.assertIn("không phải phần mềm của Ban Cơ yếu Chính phủ", xeonline.body["vi"])
        self.assertIn("khóa", " ".join(xeonline.points["vi"]))
        flygo = self.catalog.app("ky-so-da-nang").warning
        self.assertIn("Công ty TNHH Công nghệ FlyGo", flygo.body["vi"])
        self.assertIn("chứng thư gốc", " ".join(flygo.points["vi"]))
        self.assertIn("ePass2003", " ".join(flygo.points["vi"]))
        # No maker's logo without a licence: XeOnline's icon is Ban Cơ yếu's VGCA logo, and FlyGo states no licence
        # for its own. Both show a generic icon of the theme (Tela-circle has these two); not application-pdf, whose
        # Tela-circle picture is the Adobe Acrobat mark.
        self.assertEqual(("", "x-office-document"), (self.catalog.app("vgca-xeonline").icon,
                                                     self.catalog.app("vgca-xeonline").icon_name))
        self.assertEqual(("", "application-certificate"), (self.catalog.app("ky-so-da-nang").icon,
                                                           self.catalog.app("ky-so-da-nang").icon_name))
        self.assertFalse((DATA / "icons/ky-so-da-nang.png").exists())

    def test_more_apps_link_goes_to_the_vnlf_app_site(self) -> None:
        # from=caramos: the site knows the visitor runs CaramOS and shows its "Cài trên CaramOS" buttons.
        self.assertEqual("https://apps.vietnamlinuxfamily.net/browse?from=caramos", more_apps_url())
        self.assertEqual("https://apps.vietnamlinuxfamily.net/browse?q=k%E1%BA%BF+to%C3%A1n&from=caramos",
                         more_apps_url(" kế toán "))
        self.assertEqual("https://apps.vietnamlinuxfamily.net/browse?category=network&from=caramos",
                         more_apps_url(category="network"))

    def test_every_step_links_to_a_category_of_the_vnlf_app_site(self) -> None:
        # Slugs of https://apps-api.vietnamlinuxfamily.net/api/categories.
        site = {"network", "development", "graphics", "audiovideo", "office", "game", "system", "education",
                "security", "communication", "science", "utility"}
        for step in self.catalog.steps:
            self.assertIn(step.web_category, site, step.id)

    def test_localized_follows_the_session_language(self) -> None:
        text = {"vi": "Văn phòng", "en": "Office"}
        self.assertEqual("Văn phòng", localized(text, {"LANG": "vi_VN.UTF-8"}))
        self.assertEqual("Office", localized(text, {"LANG": "en_US.UTF-8"}))


class ValidationTests(unittest.TestCase):
    def setUp(self) -> None:
        self.data = json.loads(CATALOG.read_text(encoding="utf-8"))

    def broken(self, mutate) -> None:
        data = copy.deepcopy(self.data)
        mutate(data)
        with self.assertRaises(CatalogError):
            parse_catalog(data, RECIPES)

    def test_rejects_bad_ids_and_methods(self) -> None:
        self.broken(lambda d: d["apps"][0].update(id="../etc"))
        self.broken(lambda d: d["apps"][0].update(install={"flatpak": "org.x.Y", "apt": ["x"]}))
        self.broken(lambda d: d["apps"][0].update(install={"flatpak": "not a ref"}))
        self.broken(lambda d: d["apps"][0].update(install={"apt": ["bad name!"]}))
        self.broken(lambda d: d["apps"][1].update(install={"recipe": "does-not-exist"}))
        self.broken(lambda d: d["apps"][0].update(caramos="yes"))
        self.broken(lambda d: d["apps"][0].update(install={"flatpak": "org.x.Y"}, caramos=True))  # only apt

    def test_rejects_inconsistent_steps(self) -> None:
        self.broken(lambda d: d["steps"][0].update(apps=["unknown-app"]))
        self.broken(lambda d: d["steps"][0].update(default=["telegram"]))
        self.broken(lambda d: d["steps"][0].update(choice="single", default=["onlyoffice", "libreoffice"]))  # one at most
        self.broken(lambda d: d["steps"][0].update(web_category="office&x=1"))

    def test_rejects_missing_translation(self) -> None:
        self.broken(lambda d: d["apps"][0]["summary"].pop("en"))
        self.broken(lambda d: d["apps"][0]["pros"].update(vi=[]))
        self.broken(lambda d: d["apps"][0].update(keywords={"vi": ["văn bản"]}))
        self.broken(lambda d: d["apps"][0].update(keywords={"vi": "văn bản", "en": "text"}))

    def test_rejects_bad_archive_packages(self) -> None:
        self.broken(lambda d: d["apps"][0].update(archive_packages="veyon-master"))
        self.broken(lambda d: d["apps"][0].update(archive_packages=["bad name!"]))

    def test_rejects_websites_outside_their_hosts(self) -> None:
        def site(**web):
            def mutate(d):
                app = next(a for a in d["apps"] if a["id"] == "thecolor")
                app["install"] = {"web": {"url": "https://www.thecolor.com/", "hosts": ["thecolor.com"], **web}}
            return mutate

        self.broken(site(url="http://www.thecolor.com/"))            # https only
        self.broken(site(url="https://thecolor.com.example.net/"))   # not one of its hosts
        self.broken(site(url="https://user@www.thecolor.com/"))
        self.broken(site(hosts=[]))
        self.broken(site(hosts=["thecolor.com/"]))
        self.broken(site(block_ads="yes"))
        self.broken(site(open="tab"))
        self.broken(site(open="browser", block_ads=True))          # only a window of ours can block anything
        self.broken(site(script="https://example.net/x.js"))          # nothing but url, hosts, block_ads
        self.broken(lambda d: next(a for a in d["apps"] if a["id"] == "thecolor").update(detect={"deb": "x"}))

    def test_rejects_bad_warnings_and_step_links(self) -> None:
        def app(app_id):
            return lambda d: next(a for a in d["apps"] if a["id"] == app_id)

        def warning(**changes):
            def mutate(d):
                app("ky-so-da-nang")(d)["warning"].update(changes)
            return mutate

        self.broken(warning(learn_more={"vi": "http://caramos.vietnamlinuxfamily.net/", "en": "https://x.example/"}))
        self.broken(warning(learn_more={"vi": "https://user@x.example/", "en": "https://x.example/"}))
        self.broken(warning(points={"vi": [], "en": ["x"]}))
        self.broken(warning(heading={"vi": "Cài?"}))
        self.broken(warning(extra={"vi": "x", "en": "x"}))                     # nothing but its four parts
        self.broken(lambda d: app("ky-so-da-nang")(d)["warning"].pop("body"))
        self.broken(lambda d: app("firefox")(d).update(warning=app("ky-so-da-nang")(d)["warning"]))  # never installed
        # Never ticked for the user, and only in a step that takes any number (a radio button cannot be unticked).
        self.broken(lambda d: next(s for s in d["steps"] if s["id"] == "signing").update(default=["ky-so-da-nang"]))

        def single(d):
            step = next(s for s in d["steps"] if s["id"] == "signing")
            step.update(choice="single", default=[])
        self.broken(single)

        def link(**changes):
            def mutate(d):
                next(s for s in d["steps"] if s["id"] == "signing")["link"].update(changes)
            return mutate

        self.broken(link(url={"vi": "javascript:alert(1)", "en": "https://x.example/"}))
        self.broken(link(label={"vi": "", "en": "x"}))
        self.broken(link(extra="x"))
        self.broken(lambda d: next(s for s in d["steps"] if s["id"] == "signing")["link"].pop("label"))

    def test_appimage_detection_needs_a_path_under_opt_alone(self) -> None:
        def detect(value):
            return lambda d: next(a for a in d["apps"] if a["id"] == "vlc").update(detect=value)

        good = copy.deepcopy(self.data)
        detect({"appimage": "/opt/x/X.AppImage"})(good)
        self.assertEqual({"appimage": "/opt/x/X.AppImage"}, dict(parse_catalog(good, RECIPES).app("vlc").detect))
        self.broken(detect({"appimage": "/usr/local/bin/X.AppImage"}))
        self.broken(detect({"appimage": "/opt/x/x.deb"}))
        self.broken(detect({"appimage": "/opt/../tmp/X.AppImage"}))   # not under /opt once resolved
        self.broken(detect({"appimage": "/opt/x/./X.AppImage"}))
        self.broken(detect({"appimage": "/opt//x/X.AppImage"}))
        self.broken(detect({"appimage": 3}))
        self.broken(detect({"appimage": "/opt/x/X.AppImage", "deb": "x"}))
        self.broken(detect({"appimage": "/opt/x/X.AppImage", "file": "/etc/x"}))

    def test_a_single_choice_step_still_works_in_the_schema(self) -> None:
        # The shipped catalog takes any number in every step, but the schema keeps single and allow_none.
        data = copy.deepcopy(self.data)
        step = next(s for s in data["steps"] if s["id"] == "office")
        step.update(choice="single", allow_none=True, default=["onlyoffice"])
        parsed = next(s for s in parse_catalog(data, RECIPES).steps if s.id == "office")
        self.assertEqual(("single", True, ("onlyoffice",)), (parsed.choice, parsed.allow_none, parsed.default))

    def test_community_is_a_flag_of_recipes(self) -> None:
        self.broken(lambda d: d["apps"][0].update(community=True))   # ONLYOFFICE, from Flathub
        self.broken(lambda d: d["apps"][1].update(community="yes"))

    def test_every_recipe_says_what_it_installs(self) -> None:
        # Owner, 2026-12-11: every app has a source label. A recipe names its source; a community build has none (it
        # is not the developer's) and asks first, saying who packages it.
        def app(app_id):
            return lambda d: next(a for a in d["apps"] if a["id"] == app_id)

        self.broken(lambda d: app("zoom")(d).pop("source"))
        self.broken(lambda d: app("zoom")(d).update(source="developer"))
        self.broken(lambda d: app("zoom")(d).update(source="flathub"))
        self.broken(lambda d: app("onlyoffice")(d).update(source="vendor-deb"))     # Flathub: no recipe source
        self.broken(lambda d: app("zalo-full")(d).update(source="vendor-appimage"))  # community: not the developer's
        self.broken(lambda d: app("zalo-full")(d).pop("warning"))
        self.broken(lambda d: app("chitup-office")(d).update(community=True))        # a source and community

    def test_the_community_build_says_who_packages_it(self) -> None:
        catalog = parse_catalog(self.data, RECIPES)
        community = [a for a in catalog.apps.values() if a.source == "community"]
        self.assertEqual(["zalo-full", "onedrive"], [a.id for a in community])
        zalo = community[0]
        self.assertIsNone(next((s for s in catalog.steps if zalo.id in s.default), None))
        vi, en = {"LANGUAGE": "vi", "LANG": "vi_VN.UTF-8"}, {"LANGUAGE": "en", "LANG": "en_US.UTF-8"}
        body = zalo.warning.body_text(vi)
        self.assertIn("Vietnam Linux Family", body)
        self.assertIn("không phải của Zalo", body)
        self.assertIn("Zalo không hỗ trợ", body)
        self.assertTrue(zalo.warning.learn_more_url(vi).startswith("https://github.com/VN-Linux-Family/zalo-for-linux"))
        self.assertIn("Zalo does not support it", zalo.warning.body_text(en))

    def test_recommends_is_a_flag_of_apt_packages(self) -> None:
        self.broken(lambda d: d["apps"][0].update(recommends=False))   # ONLYOFFICE, from Flathub
        self.broken(lambda d: next(a for a in d["apps"] if a["id"] == "chinese-input").update(recommends="no"))

    def test_rejects_duplicate_ids(self) -> None:
        self.broken(lambda d: d["apps"].append(copy.deepcopy(d["apps"][0])))


if __name__ == "__main__":
    unittest.main()
