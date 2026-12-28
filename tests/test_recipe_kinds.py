"""The recipe kinds (recipe_kinds/): the specs, finding the newest release, and install and remove of every kind in a
folder of their own, with fake commands and a fake network (docs/recipes.md)."""

import base64
import contextlib
import gzip
import hashlib
import io
import json
import os
import shutil
import subprocess
import tarfile
import tempfile
import unittest
import zipfile
from dataclasses import replace
from pathlib import Path
from unittest.mock import patch

from caramos_app_center import recipe_updates, rowmodel, ubuntu, updates
from caramos_app_center.catalog import RECIPE_SOURCES, load_catalog
from caramos_app_center.model import Entry, Kind, Origin, Tab, UpdateInfo
from caramos_app_center.recipe_kinds import install, latest, run, spec, system
from caramos_app_center.recipe_kinds.spec import SpecError, parse

ROOT = Path(__file__).parents[1]
DATA = ROOT / "usr/share/caramos-app-center"
SPECS = DATA / "recipes" / "specs"
CATALOG = DATA / "catalog.json"


def setUpModule():
    """A CaramOS 1.x computer, wherever the tests run; ReleaseTests name the release themselves."""

    noble = patch.object(ubuntu, "codename", lambda: "noble")
    noble.start()
    unittest.addModuleCleanup(noble.stop)


def raw_spec(name):
    return json.loads((SPECS / f"{name}.json").read_text(encoding="utf-8"))


class FakeFetch:
    """The developer's servers: url -> bytes, url -> (final url, size) for HEAD, url -> JSON."""

    def __init__(self, data=None, heads=None, json_data=None):
        self.data_by_url = dict(data or {})
        self.heads = dict(heads or {})
        self.json_by_url = dict(json_data or {})
        self.asked = []

    def data(self, url):
        self.asked.append(url)
        if url not in self.data_by_url:
            raise latest.ReleaseError(f"404 {url}")
        return self.data_by_url[url]

    def text(self, url):
        return self.data(url).decode()

    def json(self, url):
        self.asked.append(url)
        return self.json_by_url[url]

    def page(self, url):
        return self.data(url).decode()

    def head(self, url):
        self.asked.append(url)
        return self.heads[url]


class FakeSystem:
    """The commands a recipe runs: dpkg-query, apt-get, dpkg-deb, debconf-set-selections, flatpak, node, npm,
    apparmor_parser. apt-get install of a package "installs" it; on_install may write files the package's scripts
    write."""

    def __init__(self, root):
        self.root = root
        self.installed = set()
        self.leftover = set()      # removed, not purged
        self.needs_apt_key = ()    # packages whose postrm stops a purge without apt-key (Dropbox)
        self.calls = []
        self.deb_fields = {}
        self.on_install = None
        self.fail = set()
        self.remotes = {}
        self.flatpaks = {}  # app -> origin
        self.node = "v18.19.1"
        self.users = set()
        # apt's lists are a week old: apt-get install fails with a 404 until apt-get update ran (stale), or with a dpkg
        # error whatever the lists (broken).
        self.stale = False
        self.broken = False

    def __call__(self, args, *, input=None, capture=False, on_line=None):
        self.calls.append(list(args))
        program = args[0]
        if program in self.fail:
            return system.Done(100, "")
        if program == "dpkg-query":
            known = "installed" if args[-1] in self.installed else "config-files" if args[-1] in self.leftover else ""
            return system.Done(0 if known else 1, known)
        if program == "dpkg-deb":
            return system.Done(0, "".join(f"{k}: {v}\n" for k, v in self.deb_fields.items()))
        if program == "apt-get":
            words = [a for a in args if not a.startswith("-") and "=" not in a and "::" not in a]
            if "update" in words and not any(a.startswith("Dir::Etc::sourceparts=") for a in args):
                self.stale = False
            if "install" in words and (self.stale or self.broken):
                if on_line:
                    on_line("E: Failed to fetch http://archive.ubuntu.com/ubuntu/pool/main/p/postgresql-16/"
                            "libpq5_16.10-0ubuntu0.24.04.1_amd64.deb  404  Not Found [IP: 91.189.91.83 80]"
                            if self.stale else "E: Sub-process /usr/bin/dpkg returned an error code (1)")
                return system.Done(100)
            if "install" in words:
                names = [w for w in args[args.index("--") + 1:]]
                for name in names:
                    self.installed.add(self.deb_fields.get("Package", name) if name.endswith(".deb") else name)
                if self.on_install:
                    self.on_install(names)
            elif "remove" in words:
                for name in args[args.index("--") + 1:]:
                    self.installed.discard(name)
                    self.leftover.add(name)
            elif "purge" in words:
                for name in args[args.index("--") + 1:]:
                    self.installed.discard(name)
                    if (name in self.needs_apt_key and not (Path(self.root) / "usr/bin/apt-key").exists()
                            and (Path(self.root) / f"var/lib/dpkg/info/{name}.postrm").exists()):
                        self.leftover.add(name)
                        return system.Done(100)
                    self.leftover.discard(name)
            if on_line:
                on_line("pmstatus:x:50.0:Installing")
            return system.Done(0)
        if program == "flatpak":
            return self.flatpak(args)
        if program == "getent":
            return system.Done(0 if args[-1] in self.users else 2, f"{args[-1]}:x:999:999::/:/bin/false\n")
        if program == "useradd":
            self.users.add(args[-1])
            home = Path(self.root) / args[args.index("-d") + 1].lstrip("/")
            home.mkdir(parents=True, exist_ok=True)
            return system.Done(0)
        if program == "userdel":
            self.users.discard(args[-1])
            return system.Done(0)
        if program == "node":
            return system.Done(0, self.node + "\n")
        if program == "npm":
            prefix = Path(args[args.index("--prefix") + 1])
            (prefix / "bin").mkdir(parents=True, exist_ok=True)
            (prefix / "bin" / "tool").write_text("#!/bin/sh\n")
            return system.Done(0)
        return system.Done(0)

    def flatpak(self, args):
        verb = args[1]
        if verb == "remotes":
            return system.Done(0, "".join(f"{name}\t{url}\n" for name, url in self.remotes.items()))
        if verb == "remote-add":
            self.remotes[args[-2]] = args[-1]
        elif verb == "remote-delete":
            self.remotes.pop(args[-1], None)
        elif verb == "install":
            self.flatpaks[args[-1].split("//")[0]] = args[-2]
        elif verb == "info":
            return system.Done(0 if args[-1].split("//")[0] in self.flatpaks else 1)
        elif verb == "list":
            return system.Done(0, "\n".join(self.flatpaks.values()) + "\n")
        elif verb == "uninstall":
            self.flatpaks.pop(args[-1].split("//")[0], None)
        return system.Done(0)

    def ran(self, *words):
        return [call for call in self.calls if all(word in call for word in words)]


class KindCase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.fake = FakeSystem(self.root)
        self.fetch = FakeFetch()
        self.lines = []
        self.downloads = {}  # url -> bytes the "download" writes
        self.ctx = system.Context(root=self.root, runner=self.fake, fetch=self.fetch, out=self.lines.append,
                                  fetch_file=self.fetch_file, read_key=self.read_key, now=lambda: 1_800_000_000)
        self.keys = {}  # key bytes -> fingerprints

    def tearDown(self):
        self.tmp.cleanup()

    def fetch_file(self, ctx, url, dest, hosts, size):
        final, data = self.downloads[url]
        dest.write_bytes(data)
        return final

    def read_key(self, data):
        return self.keys.get(data, ["0" * 40])

    def file(self, path):
        return self.ctx.path(path)

    def write(self, path, text):
        target = self.file(path)
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(text)


class SpecTests(unittest.TestCase):
    def test_the_shipped_specs_load_and_match_the_catalog(self):
        catalog = load_catalog(CATALOG, recipe_dir=DATA / "recipes")
        names = sorted(p.stem for p in SPECS.glob("*.json"))
        self.assertEqual(["affine", "android-studio", "antigravity-cli", "antigravity-ide", "anythingllm",
                          "beekeeper-studio", "chatbox", "chatgpt", "cherry-studio", "claude-code", "claude-desktop",
                          "clickup", "cline", "codex", "copilot-cli", "crush", "cursor", "dbeaver", "devin-cli",
                          "devin-desktop", "docker", "drawio", "dropbox", "element", "gitkraken", "goose", "heidisql",
                          "hoppscotch", "insomnia", "kilo", "kiro", "lm-studio", "mattermost", "mega",
                          "mongodb-compass", "msty-studio", "navicat-premium-lite", "nidooffice", "notion", "ollama", "onedrive",
                          "open-webui", "opencode", "opencode-desktop", "pgadmin4", "pinokio", "postman",
                          "rocketchat", "seafile", "signal", "slack", "stability-matrix", "sublime-merge", "sublime-text",
                          "tabby", "tableplus", "tailscale", "teamviewer", "termius", "vibe", "vscode", "warp", "webex", "wechat",
                          "zed"],
                         names)
        by_recipe = {app.recipe: app for app in catalog.apps.values() if app.method == "recipe"}
        for name in names:
            with self.subTest(spec=name):
                loaded = spec.load(SPECS / f"{name}.json")
                app = by_recipe[name]
                if app.community:   # OneDrive: someone else's build, labelled as such whatever its kind
                    self.assertEqual("community", app.source)
                else:
                    self.assertEqual(loaded.source_label, app.source)
                    self.assertIn(app.source, RECIPE_SOURCES)
                self.assertFalse((DATA / "recipes" / name).exists(), "a spec and a script of one name")
                if loaded.launcher is not None:
                    self.assertTrue((DATA / "icons" / loaded.launcher.icon).is_file())

    def test_the_flathub_copies_are_the_vendors_apps(self):
        # The developer's own package comes first (owner 12/12), and its Flathub copy is the other source its page lists
        # (owner 14/12, sources.py): the Flathub id still opens this app.
        catalog = load_catalog(CATALOG, recipe_dir=DATA / "recipes")
        for flathub_id, app_id in (("com.visualstudio.code", "vscode"), ("ai.lmstudio.lm-studio", "lm-studio"),
                                   ("dev.zed.Zed", "zed"), ("com.notion.app.desktop.notion", "notion"),
                                   ("io.dbeaver.DBeaverCommunity", "dbeaver"), ("io.beekeeperstudio.Studio", "beekeeper-studio"),
                                   ("org.pgadmin.pgadmin4", "pgadmin4"), ("com.mongodb.Compass", "mongodb-compass"),
                                   ("com.sublimehq.SublimeText", "sublime-text"), ("com.sublimemerge.App", "sublime-merge"),
                                   ("com.getpostman.Postman", "postman"), ("rest.insomnia.Insomnia", "insomnia"),
                                   ("com.termius.Termius", "termius"), ("com.axosoft.GitKraken", "gitkraken"),
                                   ("ai.opencode.opencode", "opencode-desktop"),
                                   ("org.signal.Signal", "signal"), ("im.riot.Riot", "element"),
                                   ("com.mattermost.Desktop", "mattermost"), ("com.slack.Slack", "slack"),
                                   ("chat.rocket.RocketChat", "rocketchat"), ("com.tencent.WeChat", "wechat"),
                                   ("com.google.AndroidStudio", "android-studio"),
                                   ("com.jgraph.drawio.desktop", "drawio"),
                                   ("com.dropbox.Client", "dropbox"), ("com.seafile.Client", "seafile"),
                                   ("com.cherry_ai.CherryStudio", "cherry-studio"), ("com.openwebui.open-webui", "open-webui")):
            self.assertEqual(app_id, catalog.app_for_flathub_id(flathub_id).id)
            self.assertEqual(app_id, catalog.app_for_site(flathub_id, "x").id)
        self.assertEqual({"flatpak": "com.notion.app.desktop.notion"}, dict(catalog.app("notion").detect))
        self.assertEqual("vendor-flatpak", catalog.app("notion").source)

    def test_the_pilots(self):
        vscode = spec.load(SPECS / "vscode.json")
        self.assertEqual(("BC528686B50D79E339D3721CEB3E94ADBE1229CF",), vscode.key.fingerprints)
        self.assertEqual(("code code/add-microsoft-repo boolean false",), vscode.debconf)
        self.assertTrue(vscode.source.deb822)
        claude = spec.load(SPECS / "claude-code.json")
        self.assertEqual(("31DDDE24DDFAB679F42D7BD2BAA929FF1A7ECACE",), claude.key.fingerprints)
        self.assertTrue(claude.launcher.terminal)
        self.assertFalse(claude.checks_updates)   # apt updates it
        self.assertTrue(spec.load(SPECS / "lm-studio.json").checks_updates)
        self.assertTrue(spec.load(SPECS / "anythingllm.json").apparmor)
        self.assertEqual({"zed": "zed.app/bin/zed"}, spec.load(SPECS / "zed.json").commands)
        codex = spec.load(SPECS / "codex.json")
        self.assertIn("check_for_update_on_startup = false", codex.files[0].content)
        notion = spec.load(SPECS / "notion.json")
        self.assertEqual(("7B67273DAE0520508D6B8B0E1BF8637650053829",), notion.fingerprints)

    def broken(self, name, change):
        raw = raw_spec(name)
        change(raw)
        with self.assertRaises(SpecError):
            parse(name, raw)

    def test_what_a_spec_may_not_say(self):
        self.broken("vscode", lambda r: r.update(unknown=1))
        self.broken("vscode", lambda r: r["key"].update(url="http://packages.microsoft.com/keys/microsoft.asc"))
        self.broken("vscode", lambda r: r["key"].update(fingerprints=["bc528686b50d79e339d3721ceb3e94adbe1229cf"]))
        self.broken("vscode", lambda r: r["key"].update(path="/etc/apt/trusted.gpg.d/x.asc"))
        self.broken("vscode", lambda r: r["source"].update(path="/etc/apt/sources.list.d/../sources.list"))
        self.broken("vscode", lambda r: r.update(vendor_files=["/etc/passwd"]))
        self.broken("vscode", lambda r: r.update(debconf=["code code/x boolean true; rm -rf /"]))
        self.broken("vscode", lambda r: r.update(purge=["/home/user"]))
        self.broken("vscode", lambda r: r.pop("packages"))
        self.broken("lm-studio", lambda r: r["download"].update(hosts=["example.com"]))
        self.broken("lm-studio", lambda r: r["download"]["version"].update(pattern="no group"))
        self.broken("android-studio", lambda r: r["download"]["page"].update(url="https://evil.example/studio"))
        self.broken("android-studio", lambda r: r["download"]["page"].update(sha512="([0-9a-f]{128})"))
        self.broken("android-studio", lambda r: r["download"]["page"].pop("sha256"))
        self.broken("android-studio", lambda r: r["download"]["page"].update(file="no group"))
        self.broken("android-studio", lambda r: r["download"].update(url="https://developer.android.com/x"))
        self.broken("chatbox", lambda r: r["download"]["feed"].update(url="https://evil.example/latest-linux.yml"))
        self.broken("chatbox", lambda r: r["download"]["feed"].update(file="Chatbox-(["))
        self.broken("chatbox", lambda r: r["download"]["feed"].update(sha512="([0-9a-f]{128})"))
        self.broken("chatbox", lambda r: r["download"]["feed"].pop("file"))
        self.broken("chatbox", lambda r: r["download"].update(url="https://download.chatboxai.app/x.AppImage"))
        self.broken("stability-matrix", lambda r: r.update(executable=["../StabilityMatrix.AppImage"]))
        self.broken("stability-matrix", lambda r: r.update(executable=[]))
        self.broken("anythingllm", lambda r: r.update(executable=["AnythingLLMDesktop.AppImage"]))
        self.broken("lm-studio", lambda r: r["download"].update(url="https://lmstudio.ai/{version}/x.deb"))
        self.broken("kiro", lambda r: r["download"].update(url="https://prod.download.desktop.kiro.dev/{name}.deb"))
        self.broken("codex", lambda r: r["launcher"].update(terminal=False))
        self.broken("codex", lambda r: r.update(npm={"package": "x"}))
        self.broken("codex", lambda r: r.update(check="../bin/codex"))
        self.broken("codex", lambda r: r["files"][0].update(path="/usr/bin/codex"))
        self.broken("codex", lambda r: r["files"][0].update(path="/usr/local/bin/codex"))
        self.broken("zed", lambda r: r["download"]["github"].update(asset="zed.deb"))
        self.broken("zed", lambda r: r.update(env={"PATH": "/tmp"}))
        self.broken("zed", lambda r: r.update(env={"ZED_X": "a'b"}))
        self.broken("zed", lambda r: r["launcher"].update(exec="/home/x/zed"))
        self.broken("anythingllm", lambda r: r["launcher"].update(exec="other.AppImage"))
        self.broken("notion", lambda r: r.update(flatpakref="https://example.com/notion.flatpakref"))
        self.broken("notion", lambda r: r.update(app="notion"))
        # A flat repository (suites ending in /) has no components; any other has them.
        self.broken("dbeaver", lambda r: r["source"].update(components="main"))
        self.broken("vscode", lambda r: r["source"].pop("components"))

    def test_apt_sources_of_other_shapes(self):
        # Sublime HQ's is a flat repository (apt/stable/, no components); Charm's is "* *".
        sublime = spec.load(SPECS / "sublime-text.json")
        self.assertEqual(("apt/stable/", ""), (sublime.source.suites, sublime.source.components))
        self.assertEqual(3, len(sublime.key.fingerprints))
        crush = spec.load(SPECS / "crush.json")
        self.assertEqual(("*", "*"), (crush.source.suites, crush.source.components))
        self.assertEqual(("cursor cursor/add-cursor-repo boolean false",), spec.load(SPECS / "cursor.json").debconf)
        self.broken("sublime-text", lambda r: r["source"].update(components="main"))
        self.broken("vscode", lambda r: r["source"].pop("components"))
        self.broken("crush", lambda r: r["source"].update(suites="*/../x"))
        self.broken("crush", lambda r: r["source"].update(components="main *"))

    def test_an_npm_cli(self):
        raw = raw_spec("codex")
        raw.pop("download")
        raw["npm"] = {"package": "@scope/tool", "node": 20}
        loaded = parse("tool", raw)
        self.assertEqual(("@scope/tool", 20, False), (loaded.npm.package, loaded.npm.node, loaded.npm.scripts))
        self.assertTrue(loaded.checks_updates)


class LatestTests(unittest.TestCase):
    def test_version_from_the_address_a_download_leads_to(self):
        download = spec.load(SPECS / "lm-studio.json").download
        final = "https://installers.lmstudio.ai/linux/x64/0.4.31-1/LM-Studio-0.4.31-1-x64.deb"
        fetch = FakeFetch(heads={download.url: (final, 839340976)})
        self.assertEqual(latest.Release("0.4.31", final, "", 839340976), latest.newest(download, fetch))
        fetch = FakeFetch(heads={download.url: ("https://evil.example/LM-Studio-9.9.9-1-x64.deb", 1)})
        with self.assertRaises(latest.ReleaseError):
            latest.newest(download, fetch)

    def test_version_from_a_text_file_and_the_sha256_file(self):
        download = spec.load(SPECS / "anythingllm.json").download
        sha = "ef166570c0dff34c360629987df1d774a44606f6b1e33548bf2a084c858d8137"
        fetch = FakeFetch(data={download.version.url: b"1.21.0",
                                download.sha256_url: f"{sha}  AnythingLLMDesktop.AppImage\n".encode()})
        self.assertEqual(latest.Release("1.21.0", download.url, sha), latest.newest(download, fetch))

    def test_an_address_that_holds_the_version(self):
        # Kiro: a JSON file names the version, the .deb's address holds it twice.
        download = spec.load(SPECS / "kiro.json").download
        fetch = FakeFetch(data={download.version.url: b'{"currentRelease":"1.7.25","releases":[{"version":"1.7.24"}]}'},
                          heads={})
        fetch.head = lambda url: (_ for _ in ()).throw(latest.ReleaseError("no HEAD"))
        release = latest.newest(download, fetch)
        self.assertEqual("1.7.25", release.version)
        self.assertEqual("https://prod.download.desktop.kiro.dev/releases/stable/linux-x64/signed/1.7.25/deb/"
                         "kiro-ide-1.7.25-stable-linux-x64.deb", release.url)
        gitkraken = spec.load(SPECS / "gitkraken.json").download
        text = b'{"name":"12.7.1","url_deb":"https://api.gitkraken.dev/releases/production/linux/x64/12.7.1/gitkraken-amd64.deb"}'
        fetch = FakeFetch(data={gitkraken.version.url: text}, heads={})
        fetch.head = lambda url: (_ for _ in ()).throw(latest.ReleaseError("no HEAD"))
        self.assertEqual("https://api.gitkraken.dev/releases/production/linux/x64/12.7.1/gitkraken-amd64.deb",
                         latest.newest(gitkraken, fetch).url)
        raw = raw_spec("kiro")
        raw["download"]["sha256"] = {"url": "https://prod.download.desktop.kiro.dev/{version}/SHA256SUMS"}
        sums = parse("kiro", raw).download
        fetch = FakeFetch(data={download.version.url: b'{"currentRelease":"1.7.25"}',
                                "https://prod.download.desktop.kiro.dev/1.7.25/SHA256SUMS":
                                    f"{'a' * 64}  kiro-ide-1.7.25-stable-linux-x64.deb\n".encode()}, heads={})
        fetch.head = lambda url: (url, 5)
        self.assertEqual("a" * 64, latest.newest(sums, fetch).sha256)

    def test_version_from_the_download_page(self):
        # WeChat has no version file: its download page says the version of the .deb at the fixed address.
        download = spec.load(SPECS / "wechat.json").download
        page = ('<div class="main-section__bd-title" data-v-1556f5f1>Weixin for Linux</div>'
                '<div class="main-section__bd-version" data-v-1556f5f1>4.1.13</div>').encode()
        release = latest.newest(download, FakeFetch(data={download.version.url: page},
                                                    heads={download.url: (download.url, 231889724)}))
        self.assertEqual(("4.1.13", download.url), (release.version, release.url))
        with self.assertRaises(latest.ReleaseError):
            latest.newest(download, FakeFetch(data={download.version.url: b"<div>Weixin for Linux</div>"}))

    STUDIO_PAGE = """<tr>
      <td>Linux<br>(64-bit)</td>
      <td>
        <button class="devsite-dialog-button"
            data-modal-dialog-id="studio_linux_bundle_download"
            >android-studio-rabbit3-linux.tar.gz</button>
      </td>
      <td>1.6 GB</td>
      <td>{linux}</td>
    </tr>
    <tr>
      <td>ChromeOS</td>
      <td>
        <button>android-studio-rabbit3-cros.deb</button>
      </td>
      <td>1.2 GB</td>
      <td>{cros}</td>
    </tr>
    <a class="button" href="https://edgedl.me.gvt1.com/android/studio/ide-zips/2026.2.3.6/android-studio-rabbit3-linux.tar.gz"
       id="agree-button__studio_linux_bundle_download">Download</a>"""

    def test_a_page_names_the_file_and_its_sum(self):
        # Android Studio: the address on Google's page, the sha256 in the table row of that file, not the next one.
        download = spec.load(SPECS / "android-studio.json").download
        page = self.STUDIO_PAGE.format(linux="a" * 64, cros="b" * 64)
        fetch = FakeFetch(data={download.page.url: page.encode()},
                          heads={"https://edgedl.me.gvt1.com/android/studio/ide-zips/2026.2.3.6/"
                                 "android-studio-rabbit3-linux.tar.gz": ("x", 1575864130)})
        release = latest.newest(download, fetch)
        self.assertEqual(("2026.2.3.6", "a" * 64, "", 1575864130),
                         (release.version, release.sha256, release.sha512, release.size))
        self.assertTrue(release.url.endswith("/ide-zips/2026.2.3.6/android-studio-rabbit3-linux.tar.gz"))
        for bad in (page.replace("a" * 64, "not a sum"), page.replace("rabbit3-linux.tar.gz</button>", "x</button>"),
                    page.replace("https://edgedl.me.gvt1.com", "https://evil.example"), "<html></html>"):
            with self.subTest(bad=bad[:40]), self.assertRaises(latest.ReleaseError):
                latest.newest(download, FakeFetch(data={download.page.url: bad.encode()}, heads={}))
        # The Antigravity IDE's update JSON: a space in the file name, a sha256; the CLI's manifest: a sha512.
        ide = spec.load(SPECS / "antigravity-ide.json").download
        text = ('{"version":"e71","productVersion":"1.107.0","sha256hash":"' + "c" * 64 + '","url":"https://edgedl.me'
                '.gvt1.com/edgedl/release2/j0qc3/antigravity/stable/2.10.0-5643617398816768/linux-x64/Antigravity IDE.tar.gz"}')
        fetch = FakeFetch(data={ide.page.url: text.encode()}, heads={})
        fetch.head = lambda url: (_ for _ in ()).throw(latest.ReleaseError("no HEAD"))
        release = latest.newest(ide, fetch)
        self.assertEqual(("2.10.0", "c" * 64), (release.version, release.sha256))
        self.assertTrue(release.url.endswith("/linux-x64/Antigravity%20IDE.tar.gz"), release.url)
        cli = spec.load(SPECS / "antigravity-cli.json").download
        text = ('{"version": "1.5.30", "url": "https://storage.googleapis.com/antigravity-public/antigravity-cli/'
                '1.5.30-6546581994995712/linux-x64/cli_linux_x64.tar.gz", "sha512": "' + "d" * 128 + '"}')
        release = latest.newest(cli, FakeFetch(data={cli.page.url: text.encode()}, heads={
            "https://storage.googleapis.com/antigravity-public/antigravity-cli/1.5.30-6546581994995712/linux-x64/"
            "cli_linux_x64.tar.gz": ("x", 10)}))
        self.assertEqual(("1.5.30", "", "d" * 128), (release.version, release.sha256, release.sha512))
        with self.assertRaises(latest.ReleaseError):
            latest.newest(cli, FakeFetch(data={cli.page.url: text.replace("d" * 128, "d" * 64).encode()}, heads={}))

    FEED = """version: {version}
files:
  - url: {first}
    sha512: {first_sum}
    size: 199532659
    blockMapSize: 209031
  - url: {second}
    sha512: {second_sum}
    size: 154041900
path: {first}
sha512: {first_sum}
releaseDate: '2026-12-10T14:38:32.145Z'
"""

    def feed(self, version="1.25.0", first="Chatbox-1.25.0-x86_64.AppImage", first_sum=None,
             second="Chatbox-1.25.0-amd64.deb", second_sum=None):
        def b64(byte):
            return base64.b64encode(bytes([byte]) * 64).decode()

        return self.FEED.format(version=version, first=first, first_sum=first_sum or b64(0xAB), second=second,
                                second_sum=second_sum or b64(0xCD)).encode()

    def test_an_electron_builder_feed_names_the_file_and_its_sha512(self):
        # Chatbox, ClickUp and Msty Studio: latest-linux.yml, the file their own updater reads. Its addresses are
        # relative to the feed and its sums are base64 sha512s.
        chatbox = spec.load(SPECS / "chatbox.json").download
        self.assertEqual("https://download.chatboxai.app/releases/latest-linux.yml", chatbox.feed.url)
        release = latest.newest(chatbox, FakeFetch(data={chatbox.feed.url: self.feed()}))
        self.assertEqual(latest.Release("1.25.0", "https://download.chatboxai.app/releases/Chatbox-1.25.0-x86_64.AppImage",
                                        "", 199532659, "ab" * 64), release)
        # Msty Studio's .deb is the second file; its name holds no version, the feed's "version" says it.
        msty = spec.load(SPECS / "msty-studio.json").download
        feed = self.feed(version="3.0.2", first="MstyStudio_x86_64.AppImage", second="MstyStudio_amd64.deb")
        release = latest.newest(msty, FakeFetch(data={msty.feed.url: feed}))
        self.assertEqual(("3.0.2", "https://next-assets.msty.studio/app/latest/v3/linux/MstyStudio_amd64.deb", "cd" * 64,
                          154041900), (release.version, release.url, release.sha512, release.size))
        # ClickUp's file name holds a build number no rule can guess.
        clickup = spec.load(SPECS / "clickup.json").download
        feed = self.feed(version="3.5.452", first="desktop-3.5.452-build-261201b6psn2xzb-x86_64.AppImage",
                         second="desktop-3.5.452-build-261201b6psn2xzb-arm64.AppImage")
        release = latest.newest(clickup, FakeFetch(data={clickup.feed.url: feed}))
        self.assertEqual(("3.5.452", "https://download.todesktop.com/221003ra4tebclw/"
                          "desktop-3.5.452-build-261201b6psn2xzb-x86_64.AppImage", "ab" * 64),
                         (release.version, release.url, release.sha512))
        # A version is text, not a number: 3.10 stays 3.10.
        self.assertEqual("3.10", latest.newest(chatbox, FakeFetch(data={chatbox.feed.url: self.feed(
            version="3.10", first="Chatbox-3.10-x86_64.AppImage")})).version)

    def test_a_feed_that_does_not_say_one_file_and_its_sum(self):
        chatbox = spec.load(SPECS / "chatbox.json").download
        hex_sum = "ab" * 64
        short = base64.b64encode(b"x" * 32).decode()
        for bad in (self.feed(first_sum=hex_sum), self.feed(first_sum=short), self.feed(first_sum="not base64!"),
                    self.feed(first="Chatbox-1.25.0-arm64.AppImage"),
                    self.feed(second="Chatbox-1.25.1-x86_64.AppImage"),
                    self.feed(first="https://evil.example/Chatbox-1.25.0-x86_64.AppImage"),
                    self.feed(first="http://download.chatboxai.app/releases/Chatbox-1.25.0-x86_64.AppImage"),
                    self.feed(version="1.26.0-beta.1"), self.feed(version=""),
                    b"<html>Not found</html>", b"version: 1.25.0\n", b"files: [\n"):
            with self.subTest(bad=bad[:60]), self.assertRaises(latest.ReleaseError):
                latest.newest(chatbox, FakeFetch(data={chatbox.feed.url: bad}))

    def test_sha256_files(self):
        sha = "a" * 64
        self.assertEqual(sha, latest.sha256_from(f"{sha}  x.tar.gz\n{'b' * 64}  y.tar.gz\n", "x.tar.gz"))
        self.assertEqual(sha, latest.sha256_from(f"{sha} *x.tar.gz", "x.tar.gz"))
        self.assertEqual(sha, latest.sha256_from(f"{sha}\n", "x.tar.gz"))
        for text in (f"{'b' * 64}  y.tar.gz\n", "not a sum  x.tar.gz", ""):
            with self.assertRaises(latest.ReleaseError):
                latest.sha256_from(text, "x.tar.gz")

    def github(self, tag="v1.32.0", asset="zed-linux-x86_64.tar.gz", digest="sha256:" + "c" * 64, url=None):
        return {"tag_name": tag, "draft": False, "prerelease": False, "assets": [
            {"name": "other.tar.gz", "browser_download_url": "https://github.com/zed-industries/zed/releases/download/"
                                                            f"{tag}/other.tar.gz", "digest": "sha256:" + "d" * 64},
            {"name": asset, "size": 93778525, "digest": digest,
             "browser_download_url": url or f"https://github.com/zed-industries/zed/releases/download/{tag}/{asset}"}]}

    def test_a_github_release(self):
        download = spec.load(SPECS / "zed.json").download
        api = latest.GITHUB_API.format(repo="zed-industries/zed")
        release = latest.newest(download, FakeFetch(json_data={api: self.github()}))
        self.assertEqual(("1.32.0", "c" * 64, 93778525), (release.version, release.sha256, release.size))
        self.assertTrue(release.url.endswith("/v1.32.0/zed-linux-x86_64.tar.gz"))
        for bad in (self.github(tag="v1.33.0-pre"), self.github(digest=""), self.github(asset="zed-mac.tar.gz"),
                    self.github(url="https://evil.example/zed-linux-x86_64.tar.gz"), {**self.github(), "prerelease": True}):
            with self.subTest(bad=bad["tag_name"]), self.assertRaises(latest.ReleaseError):
                latest.newest(download, FakeFetch(json_data={api: bad}))

    def test_the_codex_tag(self):
        download = spec.load(SPECS / "codex.json").download
        api = latest.GITHUB_API.format(repo="openai/codex")
        name = "codex-package-x86_64-unknown-linux-musl.tar.gz"
        data = {"tag_name": "rust-v0.177.3", "assets": [{"name": name, "size": 5, "digest": "sha256:" + "e" * 64,
                "browser_download_url": f"https://github.com/openai/codex/releases/download/rust-v0.177.3/{name}"}]}
        self.assertEqual("0.177.3", latest.newest(download, FakeFetch(json_data={api: data})).version)


class VendorAptTests(KindCase):
    def setUp(self):
        super().setUp()
        self.vscode = spec.load(SPECS / "vscode.json")
        self.key = b"-----BEGIN PGP PUBLIC KEY BLOCK-----\nkey\n"
        self.fetch.data_by_url[self.vscode.key.url] = self.key
        self.keys[self.key] = list(self.vscode.key.fingerprints)

    def test_install_writes_one_source_and_the_key_and_remove_takes_them(self):
        self.write("/etc/apt/sources.list.d/vscode.list", "deb [signed-by=/usr/share/keyrings/microsoft.gpg] "
                                                          "https://packages.microsoft.com/repos/code stable main\n")
        self.write("/usr/share/keyrings/microsoft.gpg", "key")
        install.install(self.ctx, self.vscode)
        self.assertFalse(self.file("/etc/apt/sources.list.d/vscode.list").exists())
        source = self.file("/etc/apt/sources.list.d/vscode.sources").read_text()
        self.assertIn("URIs: https://packages.microsoft.com/repos/code\nSuites: stable\nComponents: main\n"
                      "Architectures: amd64\nSigned-By: /etc/apt/keyrings/vscode.asc\n", source)
        self.assertEqual(self.key, self.file("/etc/apt/keyrings/vscode.asc").read_bytes())
        self.assertEqual(["debconf-set-selections"], self.fake.ran("debconf-set-selections")[0])
        update, = [c for c in self.fake.ran("apt-get", "update")]
        self.assertTrue(any(a.startswith("Dir::Etc::sourceparts=") for a in update))
        apt, = self.fake.ran("apt-get", "install")
        self.assertIn("--no-remove", apt)  # never takes other software away (Docker's packages and docker.io)
        self.assertIn("code", self.fake.installed)
        self.assertIn("PROGRESS 100", self.lines)
        install.remove(self.ctx, self.vscode)
        self.assertNotIn("code", self.fake.installed)
        for path in ("/etc/apt/sources.list.d/vscode.sources", "/etc/apt/keyrings/vscode.asc",
                     "/usr/share/keyrings/microsoft.gpg", "/var/lib/caramos-app-center/recipes/vscode.json"):
            self.assertFalse(self.file(path).exists(), path)

    def test_old_ubuntu_lists_are_read_again_when_a_dependency_is_gone(self):
        # Only the developer's repository is read before the install; its Ubuntu dependencies come from the lists the
        # computer has, a week old on a computer that was off.
        self.fake.stale = True
        install.install(self.ctx, self.vscode)
        vendor, everything = self.fake.ran("apt-get", "update")
        self.assertTrue(any(a.startswith("Dir::Etc::sourceparts=") for a in vendor))
        self.assertFalse(any(a.startswith("Dir::Etc::sourceparts=") for a in everything))
        self.assertEqual(2, len(self.fake.ran("apt-get", "install")))
        self.assertIn("code", self.fake.installed)

    def test_docker_keeps_images_and_takes_its_runtime_folder(self):
        # docs.docker.com/engine/install/ubuntu: these packages, and on uninstall /var/lib/docker and /var/lib/containerd
        # stay unless the person deletes them (the remove note says how). containerd makes /opt/containerd itself.
        docker = spec.load(SPECS / "docker.json")
        self.assertEqual(("docker-ce", "docker-ce-cli", "containerd.io", "docker-buildx-plugin", "docker-compose-plugin",
                          "docker-ce-rootless-extras"), docker.packages)
        key = b"-----BEGIN PGP PUBLIC KEY BLOCK-----\ndocker\n"
        self.fetch.data_by_url[docker.key.url] = key
        self.keys[key] = list(docker.key.fingerprints)
        install.install(self.ctx, docker)
        self.assertIn("URIs: https://download.docker.com/linux/ubuntu\nSuites: noble\nComponents: stable\n",
                      self.file("/etc/apt/sources.list.d/docker.sources").read_text())
        for name in ("/opt/containerd/bin", "/var/lib/docker/image", "/var/lib/containerd/io.containerd.content.v1"):
            self.file(name).mkdir(parents=True)
        install.remove(self.ctx, docker)
        self.assertFalse(self.file("/opt/containerd").exists())
        self.assertTrue(self.file("/var/lib/docker/image").is_dir())
        self.assertTrue(self.file("/var/lib/containerd/io.containerd.content.v1").is_dir())
        self.assertFalse(self.file("/etc/apt/sources.list.d/docker.sources").exists())
        self.assertFalse(self.file("/etc/apt/keyrings/docker.asc").exists())

    def test_a_source_the_package_writes_on_install_goes(self):
        def package_writes_its_source(_names):
            self.write("/etc/apt/sources.list.d/vscode.list", "deb https://packages.microsoft.com/repos/code stable main\n")
        self.fake.on_install = package_writes_its_source
        install.install(self.ctx, self.vscode)
        self.assertFalse(self.file("/etc/apt/sources.list.d/vscode.list").exists())

    def test_someone_elses_source_of_the_repository_stops_the_install(self):
        self.write("/etc/apt/sources.list.d/mine.list", "deb https://packages.microsoft.com/repos/code/ stable main\n")
        with self.assertRaises(system.RecipeError):
            install.install(self.ctx, self.vscode)
        self.assertFalse(self.file("/etc/apt/sources.list.d/vscode.sources").exists())
        self.assertEqual([], self.fake.ran("apt-get"))

    def test_a_wrong_key_stops_the_install(self):
        self.keys[self.key] = ["F" * 40]
        with self.assertRaises(system.RecipeError):
            install.install(self.ctx, self.vscode)
        self.assertFalse(self.file("/etc/apt/keyrings/vscode.asc").exists())
        self.keys[self.key] = list(self.vscode.key.fingerprints) + ["F" * 40]
        with self.assertRaises(system.RecipeError):
            install.install(self.ctx, self.vscode)

    def test_a_failed_install_takes_the_source_away_again(self):
        self.fake.fail.add("apt-get")
        with self.assertRaises(system.RecipeError):
            install.install(self.ctx, self.vscode)
        self.assertFalse(self.file("/etc/apt/sources.list.d/vscode.sources").exists())
        self.assertFalse(self.file("/etc/apt/keyrings/vscode.asc").exists())

    def test_a_key_another_source_uses_stays(self):
        install.install(self.ctx, self.vscode)
        self.write("/usr/share/keyrings/microsoft.gpg", "key")
        self.write("/etc/apt/sources.list.d/edge.list", "deb [signed-by=/usr/share/keyrings/microsoft.gpg] "
                                                        "https://packages.microsoft.com/repos/edge stable main\n")
        install.remove(self.ctx, self.vscode)
        self.assertTrue(self.file("/usr/share/keyrings/microsoft.gpg").exists())
        self.assertTrue(self.file("/etc/apt/sources.list.d/edge.list").exists())

    def with_key(self, name):
        loaded = spec.load(SPECS / f"{name}.json")
        key = f"-----BEGIN PGP PUBLIC KEY BLOCK-----\n{name}\n".encode()
        self.fetch.data_by_url[loaded.key.url] = key
        self.keys[key] = list(loaded.key.fingerprints)
        return loaded

    def test_a_flat_repository_and_one_named_star(self):
        sublime = self.with_key("sublime-text")
        install.install(self.ctx, sublime)
        source = self.file("/etc/apt/sources.list.d/sublime-text.sources").read_text()
        self.assertIn("URIs: https://download.sublimetext.com/\nSuites: apt/stable/\nArchitectures: amd64\n", source)
        self.assertNotIn("Components", source)
        crush = self.with_key("crush")
        install.install(self.ctx, crush)
        self.assertIn("deb [arch=amd64 signed-by=/etc/apt/keyrings/charm.asc] https://repo.charm.sh/apt/ * *\n",
                      self.file("/etc/apt/sources.list.d/charm.list").read_text())

    def test_two_apps_of_one_repository_share_its_source(self):
        text, merge = self.with_key("sublime-text"), self.with_key("sublime-merge")
        install.install(self.ctx, text)
        install.install(self.ctx, merge)
        self.assertEqual({"sublime-text", "sublime-merge"}, self.fake.installed)
        install.remove(self.ctx, text)
        self.assertEqual({"sublime-merge"}, self.fake.installed)
        self.assertTrue(self.file("/etc/apt/sources.list.d/sublime-text.sources").exists())
        self.assertTrue(self.file("/etc/apt/keyrings/sublimehq-pub.asc").exists())
        self.assertIn("/etc/apt/sources.list.d/sublime-text.sources stays: sublime-merge uses it too", self.lines)
        # A failed install of the other one leaves the source of the installed one too.
        self.fake.fail.add("apt-get")
        with self.assertRaises(system.RecipeError):
            install.install(self.ctx, text)
        self.assertTrue(self.file("/etc/apt/sources.list.d/sublime-text.sources").exists())
        self.fake.fail.clear()
        install.remove(self.ctx, merge)
        self.assertFalse(self.file("/etc/apt/sources.list.d/sublime-text.sources").exists())
        self.assertFalse(self.file("/etc/apt/keyrings/sublimehq-pub.asc").exists())

    def test_claude_code_gets_a_terminal_menu_entry(self):
        claude = spec.load(SPECS / "claude-code.json")
        key = b"-----BEGIN PGP PUBLIC KEY BLOCK-----\nclaude\n"
        self.fetch.data_by_url[claude.key.url] = key
        self.keys[key] = list(claude.key.fingerprints)
        install.install(self.ctx, claude)
        self.assertIn("deb [arch=amd64 signed-by=/etc/apt/keyrings/claude-code.asc] "
                      "https://downloads.claude.ai/claude-code/apt/stable stable main\n",
                      self.file("/etc/apt/sources.list.d/claude-code.list").read_text())
        entry = self.file("/usr/share/applications/caramos-claude-code.desktop").read_text()
        self.assertIn("Exec=x-terminal-emulator -e /usr/bin/claude\n", entry)
        self.assertIn("Icon=/usr/share/caramos-app-center/icons/claude-code.png\n", entry)
        self.assertIn("Terminal=false\n", entry)
        install.remove(self.ctx, claude)
        self.assertFalse(self.file("/usr/share/applications/caramos-claude-code.desktop").exists())


    def test_a_flat_repository_has_no_components(self):
        dbeaver = spec.load(SPECS / "dbeaver.json")
        self.assertTrue(dbeaver.source.flat)
        key = b"-----BEGIN PGP PUBLIC KEY BLOCK-----\ndbeaver\n"
        self.fetch.data_by_url[dbeaver.key.url] = key
        self.keys[key] = list(dbeaver.key.fingerprints)
        install.install(self.ctx, dbeaver)
        self.assertIn("deb [arch=amd64 signed-by=/etc/apt/keyrings/dbeaver.asc] https://dbeaver.io/debs/dbeaver-ce /\n",
                      self.file("/etc/apt/sources.list.d/dbeaver.list").read_text())
        self.assertIn("dbeaver-ce", self.fake.installed)
        source = replace(dbeaver.source, path="/etc/apt/sources.list.d/dbeaver.sources")
        self.assertIn("Suites: /\nArchitectures: amd64\n", install._source_text(replace(dbeaver, source=source)))
        install.remove(self.ctx, dbeaver)
        self.assertFalse(self.file("/etc/apt/sources.list.d/dbeaver.list").exists())

    def test_beekeepers_own_source_file_keeps_its_script_from_adding_another(self):
        # Its postinst stops at once when /etc/apt/sources.list.d/beekeeper-studio-app.list is there; otherwise it adds
        # its key to apt's old global keyring with apt-key and writes that file itself.
        beekeeper = spec.load(SPECS / "beekeeper-studio.json")
        self.assertEqual("/etc/apt/sources.list.d/beekeeper-studio-app.list", beekeeper.source.path)
        key = b"-----BEGIN PGP PUBLIC KEY BLOCK-----\nbeekeeper\n"
        self.fetch.data_by_url[beekeeper.key.url] = key
        self.keys[key] = list(beekeeper.key.fingerprints)
        self.write("/etc/apt/sources.list.d/beekeeper-studio.list", "deb https://deb.beekeeperstudio.io stable main\n")
        install.install(self.ctx, beekeeper)
        self.assertFalse(self.file("/etc/apt/sources.list.d/beekeeper-studio.list").exists())
        self.assertIn("https://deb.beekeeperstudio.io stable main\n",
                      self.file("/etc/apt/sources.list.d/beekeeper-studio-app.list").read_text())

    def test_slack_turns_its_daily_job_off_and_takes_the_place_of_its_source(self):
        # Slack's .deb has a daily cron job that adds Slack's repository (slack.list) and its keys, unless
        # /etc/default/slack says it has done so already. The App Center adds the repository itself.
        slack = spec.load(SPECS / "slack.json")
        key = b"-----BEGIN PGP PUBLIC KEY BLOCK-----\nslack\n"
        self.fetch.data_by_url[slack.key.url] = key
        self.keys[key] = list(slack.key.fingerprints)
        self.write("/etc/apt/sources.list.d/slack.list", "### THIS FILE IS AUTOMATICALLY CONFIGURED ###\n"
                   "deb https://packagecloud.io/slacktechnologies/slack/debian/ jessie main\n")
        self.write("/etc/apt/trusted.gpg.d/slack-desktop.gpg", "key")
        install.install(self.ctx, slack)
        self.assertFalse(self.file("/etc/apt/sources.list.d/slack.list").exists())
        self.assertIn("URIs: https://packagecloud.io/slacktechnologies/slack/debian/\nSuites: jessie\nComponents: main\n",
                      self.file("/etc/apt/sources.list.d/slack-desktop.sources").read_text())
        self.assertIn('repo_add_once="false"\nrepo_reenable_on_distupgrade="false"\n',
                      self.file("/etc/default/slack").read_text())
        install.remove(self.ctx, slack)
        for path in ("/etc/apt/sources.list.d/slack-desktop.sources", "/etc/apt/keyrings/slack.asc", "/etc/default/slack",
                     "/etc/apt/trusted.gpg.d/slack-desktop.gpg"):
            self.assertFalse(self.file(path).exists(), path)

    def test_dropbox_with_its_nemo_part_and_signature_checks(self):
        # Dropbox's .deb adds its repository only on Ubuntu or Debian (lsb_release), so the App Center adds it. Linux
        # Mint's nemo-dropbox comes along; python3-gpg lets the launcher check the signature of the daemon it downloads.
        dropbox = spec.load(SPECS / "dropbox.json")
        key = b"-----BEGIN PGP PUBLIC KEY BLOCK-----\ndropbox\n"
        self.fetch.data_by_url[dropbox.key.url] = key
        self.keys[key] = list(dropbox.key.fingerprints)
        install.install(self.ctx, dropbox)
        self.assertIn("https://linux.dropbox.com/ubuntu noble main\n",
                      self.file("/etc/apt/sources.list.d/dropbox.list").read_text())
        self.assertLessEqual({"dropbox", "nemo-dropbox", "python3-gpg"}, set(self.fake.installed))
        # Dropbox has no window: its own menu entry shows nothing while it runs (H-1291). This one opens the folder.
        entry = self.file("/usr/local/share/applications/dropbox.desktop")
        self.assertIn("\nExec=/usr/lib/caramos-app-center/caramos-dropbox %k\n", entry.read_text())
        # The copy Dropbox makes in ~/.config/autostart is skipped once Dropbox is gone.
        self.assertIn("\nTryExec=/usr/bin/dropbox\n", entry.read_text())
        install.remove(self.ctx, dropbox)
        self.assertFalse(entry.exists())
        self.assertNotIn("dropbox", self.fake.installed)
        self.assertNotIn("nemo-dropbox", self.fake.installed)
        self.assertIn("python3-gpg", self.fake.installed)   # a need stays
        self.assertFalse(self.file("/etc/apt/sources.list.d/dropbox.list").exists())

    def dropbox_installed(self):
        """Dropbox as its package leaves it, with the script that stops a purge where apt-key is missing."""

        dropbox = spec.load(SPECS / "dropbox.json", codename="resolute")
        self.fake.needs_apt_key = ("dropbox",)
        key = b"-----BEGIN PGP PUBLIC KEY BLOCK-----\ndropbox\n"
        self.fetch.data_by_url[dropbox.key.url] = key
        self.keys[key] = list(dropbox.key.fingerprints)
        install.install(self.ctx, dropbox)
        for name in ("dropbox", "nemo-dropbox"):
            self.write(f"/var/lib/dpkg/info/{name}.postrm", "#!/bin/sh\n")
        self.write("/var/lib/update-notifier/user.d/dropbox-start-required", "Name: Dropbox Start Required\n")
        return dropbox

    def nothing_of_dropbox_is_left(self):
        self.assertFalse({"dropbox", "nemo-dropbox"} & (self.fake.installed | self.fake.leftover))
        for path in ("/etc/apt/sources.list.d/dropbox.list", "/etc/apt/keyrings/dropbox.asc",
                     "/usr/local/share/applications/dropbox.desktop", "/var/lib/caramos-app-center/recipes/dropbox.json",
                     "/var/lib/update-notifier/user.d/dropbox-start-required"):
            self.assertFalse(self.file(path).exists(), path)

    def test_dropbox_goes_whole_where_ubuntu_has_no_apt_key(self):
        # Ubuntu 26.04: the package's postrm stops at `which apt-key` when it is purged, and dropbox stayed half removed.
        dropbox = self.dropbox_installed()
        install.remove(self.ctx, dropbox)
        self.nothing_of_dropbox_is_left()
        self.assertEqual(["remove", "purge"], [next(w for w in call if w in ("remove", "purge"))
                                               for call in self.fake.ran("apt-get") if {"remove", "purge"} & set(call)])
        self.assertTrue(self.file("/var/lib/dpkg/info/nemo-dropbox.postrm").exists(), "only Dropbox's own script")

    def test_dropbox_is_purged_as_before_where_apt_key_is(self):
        dropbox = self.dropbox_installed()
        self.write("/usr/bin/apt-key", "#!/bin/sh\n")
        install.remove(self.ctx, dropbox)
        self.nothing_of_dropbox_is_left()
        self.assertEqual([], self.fake.ran("apt-get", "remove"))
        self.assertTrue(self.file("/var/lib/dpkg/info/dropbox.postrm").exists())

    def test_a_dropbox_left_half_removed_goes_too(self):
        dropbox = self.dropbox_installed()
        self.fake.installed -= {"dropbox", "nemo-dropbox"}
        self.fake.leftover.add("dropbox")
        install.remove(self.ctx, dropbox)
        self.nothing_of_dropbox_is_left()

    def test_a_failed_remove_keeps_dropboxs_script(self):
        dropbox = self.dropbox_installed()
        self.fake.fail.add("apt-get")
        with self.assertRaises(system.RecipeError):
            install.remove(self.ctx, dropbox)
        self.assertTrue(self.file("/var/lib/dpkg/info/dropbox.postrm").exists())
        self.assertTrue(self.file("/etc/apt/sources.list.d/dropbox.list").exists())

    def test_a_dropbox_of_before_gets_the_menu_entry_with_the_app_centers_update(self):
        path = str(SPECS / "dropbox.json")
        dropbox = spec.load(SPECS / "dropbox.json")
        entry = self.file("/usr/local/share/applications/dropbox.desktop")
        self.assertEqual(0, run.main(["recipe", path, "refresh"], self.ctx))
        self.assertFalse(entry.exists(), "Dropbox was never installed")
        before = {"files": [], "needs_added": ["python3-gpg"], "installed": "2026-12-01T00:00:00+00:00"}
        system.write_state(self.ctx, dropbox, **before)
        self.assertEqual(0, run.main(["recipe", path, "refresh"], self.ctx))
        self.assertFalse(entry.exists(), "the package went without the App Center")
        self.write("/usr/share/applications/dropbox.desktop", "[Desktop Entry]\nName=Dropbox\n")
        self.assertEqual(0, run.main(["recipe", path, "refresh"], self.ctx))
        self.assertIn("caramos-dropbox", entry.read_text())
        state = system.read_state(self.ctx, dropbox)
        self.assertEqual({**before, "files": ["/usr/local/share/applications/dropbox.desktop"]},
                         {key: state[key] for key in before})
        self.assertEqual([], self.fake.ran("apt-get"))   # dpkg runs it: nothing may be installed here
        install.remove(self.ctx, dropbox)
        self.assertFalse(entry.exists())

    def test_the_menu_entry_goes_with_a_dropbox_removed_outside_the_app_center(self):
        # "Uninstall" of the Start menu, or apt: dpkg tells the App Center that Dropbox's own entry is gone.
        path, dropbox = str(SPECS / "dropbox.json"), spec.load(SPECS / "dropbox.json")
        entry = self.file("/usr/local/share/applications/dropbox.desktop")
        own = self.file("/usr/share/applications/dropbox.desktop")
        self.write("/usr/share/applications/dropbox.desktop", "[Desktop Entry]\nName=Dropbox\n")
        system.write_state(self.ctx, dropbox, files=[], needs_added=["python3-gpg"])
        install.refresh(self.ctx, dropbox)
        self.assertTrue(entry.exists())
        own.unlink()
        self.assertEqual(0, run.main(["recipe", path, "refresh"], self.ctx))
        self.assertFalse(entry.exists())
        state = system.read_state(self.ctx, dropbox)
        self.assertEqual(([], ["python3-gpg"]), (state["files"], state["needs_added"]))
        self.write("/usr/share/applications/dropbox.desktop", "[Desktop Entry]\nName=Dropbox\n")   # and back with apt
        install.refresh(self.ctx, dropbox)
        self.assertTrue(entry.exists())

    def test_a_menu_entry_somebody_else_made_stays(self):
        dropbox = spec.load(SPECS / "dropbox.json")
        self.write("/usr/share/applications/dropbox.desktop", "[Desktop Entry]\nName=Dropbox\n")
        self.write("/usr/local/share/applications/dropbox.desktop", "[Desktop Entry]\nName=Mine\n")
        system.write_state(self.ctx, dropbox, files=[])
        install.refresh(self.ctx, dropbox)
        self.assertIn("Name=Mine", self.file("/usr/local/share/applications/dropbox.desktop").read_text())
        self.assertEqual([], system.read_state(self.ctx, dropbox)["files"])

    def tailscale_installed(self):
        tailscale = spec.load(SPECS / "tailscale.json", codename="noble")
        self.fetch.data_by_url[tailscale.key.url] = b"tailscale"
        self.keys[b"tailscale"] = list(tailscale.key.fingerprints)
        built = {}

        def build(ctx, spec_, directory):
            built["deb"] = directory / "caramos-tailscale.deb"
            return built["deb"]

        with patch.object(install.menu_package, "build", build):
            install.install(self.ctx, tailscale)
        return tailscale, str(built["deb"])

    def test_tailscales_menu_entry_belongs_to_a_package_that_needs_it(self):
        # The Start menu's "Uninstall" removes the package of the entry and what only that one needs: an entry nobody
        # owned went alone, and Tailscale stayed with its service.
        tailscale, deb = self.tailscale_installed()
        asked = next(call for call in self.fake.ran("apt-get", "install") if "tailscale" in call)
        self.assertIn(deb, asked)
        self.assertEqual([["apt-mark", "auto", "tailscale", "tailscale-archive-keyring"]], self.fake.ran("apt-mark"))
        self.fake.installed.add("caramos-tailscale")
        install.remove(self.ctx, tailscale)
        self.assertFalse({"caramos-tailscale", "tailscale", "tailscale-archive-keyring"} & self.fake.installed)

    def test_tailscale_removed_in_the_start_menu_leaves_no_repository(self):
        tailscale, _deb = self.tailscale_installed()
        left = [self.file(path) for path in ("/etc/apt/sources.list.d/tailscale.list", "/etc/apt/keyrings/tailscale.gpg",
                                             "/var/lib/caramos-app-center/recipes/tailscale.json")]
        self.assertEqual([True] * 3, [path.exists() for path in left])
        before = len(self.fake.ran("apt-get"))
        self.assertEqual(0, run.main(["recipe", str(SPECS / "tailscale.json"), "forget"], self.ctx))
        self.assertEqual([False] * 3, [path.exists() for path in left])
        self.assertEqual(before, len(self.fake.ran("apt-get")))   # its package's prerm runs it: dpkg is at work
        self.assertEqual(2, run.main(["recipe", str(SPECS / "lm-studio.json"), "forget"], self.ctx))

    @unittest.skipUnless(shutil.which("dpkg-deb"), "needs dpkg-deb")
    def test_the_package_of_a_menu_entry(self):
        tailscale = spec.load(SPECS / "tailscale.json", codename="noble")
        with tempfile.TemporaryDirectory() as tmp:
            ctx = system.Context(root=Path(tmp))
            deb = install.menu_package.build(ctx, tailscale, Path(tmp))
            field = lambda name: subprocess.run(["dpkg-deb", "-f", deb, name], capture_output=True, text=True).stdout.strip()
            self.assertEqual(("caramos-tailscale", "tailscale, tailscale-archive-keyring"), (field("Package"), field("Depends")))
            subprocess.run(["dpkg-deb", "-R", deb, f"{tmp}/out"], check=True)
            entry = Path(tmp, "out/usr/share/applications/caramos-tailscale.desktop")
            self.assertEqual(tailscale.menu_entry, entry.read_text(encoding="utf-8"))
            prerm = Path(tmp, "out/DEBIAN/prerm")
            self.assertIn("specs/tailscale.json forget", prerm.read_text())
            self.assertEqual(0, subprocess.run(["sh", "-n", prerm]).returncode)

    def test_onedrive_from_its_packagers_flat_repository(self):
        # The abraunegg/onedrive client as Norbert Preining builds it on the OpenSUSE Build Service, as the project's
        # own install guide says; Ubuntu's onedrive 2.4 is too old for it.
        onedrive = spec.load(SPECS / "onedrive.json")
        self.assertTrue(onedrive.source.flat)
        key = b"-----BEGIN PGP PUBLIC KEY BLOCK-----\nonedrive\n"
        self.fetch.data_by_url[onedrive.key.url] = key
        self.keys[key] = list(onedrive.key.fingerprints)
        install.install(self.ctx, onedrive)
        self.assertIn("/repositories/home:/npreining:/debian-ubuntu-onedrive/xUbuntu_24.04 ./\n",
                      self.file("/etc/apt/sources.list.d/onedrive.list").read_text())
        install.remove(self.ctx, onedrive)
        self.assertFalse(self.file("/etc/apt/sources.list.d/onedrive.list").exists())


class ReleaseTests(unittest.TestCase):
    """Addresses that name the Ubuntu release: one App Center for CaramOS 1.x (noble) and 2.x (resolute)."""

    ONEDRIVE = "https://download.opensuse.org/repositories/home:/npreining:/debian-ubuntu-onedrive/xUbuntu_"
    # What App Center 1.4.5 had, letter for letter; and the same for 26.04.
    ADDRESSES = {
        "noble": {
            "pgadmin4": ("https://ftp.postgresql.org/pub/pgadmin/pgadmin4/apt/noble", "pgadmin4"),
            "mega": "https://mega.nz/linux/repo/xUbuntu_24.04/amd64/megasync-xUbuntu_24.04_amd64.deb",
            "onedrive": (ONEDRIVE + "24.04", "./"),
            "docker": ("https://download.docker.com/linux/ubuntu", "noble"),
            "dropbox": ("https://linux.dropbox.com/ubuntu", "noble"),
            "tailscale": ("https://pkgs.tailscale.com/stable/ubuntu", "noble"),
        },
        "resolute": {
            "pgadmin4": ("https://ftp.postgresql.org/pub/pgadmin/pgadmin4/apt/resolute", "pgadmin4"),
            "mega": "https://mega.nz/linux/repo/xUbuntu_26.04/amd64/megasync-xUbuntu_26.04_amd64.deb",
            "onedrive": (ONEDRIVE + "26.04", "./"),
            "docker": ("https://download.docker.com/linux/ubuntu", "resolute"),
            "dropbox": ("https://linux.dropbox.com/ubuntu", "resolute"),
            "tailscale": ("https://pkgs.tailscale.com/stable/ubuntu", "resolute"),
        },
    }

    def test_each_release_has_its_addresses(self):
        for codename, addresses in self.ADDRESSES.items():
            for name, address in addresses.items():
                with self.subTest(codename, app=name):
                    loaded = spec.load(SPECS / f"{name}.json", codename=codename)
                    found = (loaded.download.url if loaded.download is not None
                             else (loaded.source.uris, loaded.source.suites))
                    self.assertEqual(address, found)
            onedrive = spec.load(SPECS / "onedrive.json", codename=codename)
            self.assertEqual(addresses["onedrive"][0] + "/Release.key", onedrive.key.url)

    def test_the_other_recipes_name_no_release(self):
        for path in sorted(SPECS.glob("*.json")):
            with self.subTest(path.stem):
                same = spec.load(path, codename="noble") == spec.load(path, codename="resolute")
                self.assertEqual(path.stem not in self.ADDRESSES["noble"], same)
                self.assertNotRegex(path.read_text(encoding="utf-8"), r"noble|24\.04|resolute|26\.04")

    def test_another_release_is_refused_in_plain_words(self):
        for codename in ("", "plucky", "noble2", "../noble"):
            with self.subTest(codename), self.assertRaisesRegex(spec.UnknownReleaseError, "this version of CaramOS"):
                spec.load(SPECS / "docker.json", codename=codename)
            self.assertEqual("Slack", spec.load(SPECS / "slack.json", codename=codename).name)
        lines = io.StringIO()
        with patch.object(ubuntu, "codename", lambda: "plucky"), contextlib.redirect_stdout(lines):
            self.assertEqual(1, run.main(["recipe", str(SPECS / "docker.json"), "install"]))
        self.assertEqual("Nothing was changed: the App Center does not know the download address for this version of "
                         "CaramOS (Ubuntu plucky) yet.\n", lines.getvalue())

    def test_a_placeholder_elsewhere_is_no_address(self):
        raw = raw_spec("mega")
        raw["package"] = "megasync-{ubuntu}"
        with self.assertRaises(SpecError):
            parse("mega", spec.for_release(raw, "noble"))
        raw = raw_spec("mega")
        raw["download"]["url"] = "https://mega.nz/{ubuntu_name}.deb"
        with self.assertRaises(SpecError):
            parse("mega", spec.for_release(raw, "noble"))

    def test_purge_needs_names_a_package_and_a_program(self):
        for value in ({}, {"other": "/usr/bin/apt-key"}, {"dropbox": "apt-key"}, {"dropbox": "/etc/x"}, ["dropbox"]):
            raw = spec.for_release(raw_spec("dropbox"), "noble")
            raw["purge_needs"] = value
            with self.subTest(value), self.assertRaises(SpecError):
                parse("dropbox", raw)


class VendorDebTests(KindCase):
    def setUp(self):
        super().setUp()
        self.lms = spec.load(SPECS / "lm-studio.json")
        self.final = "https://installers.lmstudio.ai/linux/x64/0.4.31-1/LM-Studio-0.4.31-1-x64.deb"
        self.fetch.heads[self.lms.download.url] = (self.final, 10)
        self.downloads[self.final] = (self.final, b"deb")
        self.fake.deb_fields = {"Package": "lm-studio", "Architecture": "amd64", "Version": "0.4.31+1"}

    def test_install_checks_the_package_and_installs_it(self):
        install.install(self.ctx, self.lms)
        apt, = self.fake.ran("apt-get", "install")
        self.assertTrue(apt[-1].endswith("/lm-studio.deb"))
        self.assertIn("--no-remove", apt)
        self.assertIn("lm-studio", self.fake.installed)
        state = json.loads(self.file("/var/lib/caramos-app-center/recipes/lm-studio.json").read_text())
        self.assertEqual(("0.4.31", self.final, "0.4.31+1"), (state["version"], state["url"], state["package_version"]))
        self.assertFalse(self.file("/var/cache/caramos-app-center/recipes").exists())
        install.remove(self.ctx, self.lms)
        self.assertNotIn("lm-studio", self.fake.installed)
        self.assertFalse(self.file("/var/lib/caramos-app-center/recipes/lm-studio.json").exists())

    def test_a_dependency_old_lists_no_longer_find_is_fetched_after_an_update(self):
        self.fake.stale = True
        install.install(self.ctx, self.lms)
        self.assertEqual(2, len(self.fake.ran("apt-get", "install")))
        self.assertEqual(1, len(self.fake.ran("apt-get", "update")))
        self.assertIn("lm-studio", self.fake.installed)

    def test_the_source_termius_adds_later_goes_on_remove(self):
        # Termius' daily cron job adds its repository (deb.termius.com) and keys after the install; no package owns them.
        termius = spec.load(SPECS / "termius.json")
        final = "https://download.termius.com/linux/Termius.deb"
        self.fetch.heads[termius.download.url] = (final, 10)
        self.downloads[termius.download.url] = (final, b"deb")
        self.fake.deb_fields = {"Package": "termius-app", "Architecture": "amd64", "Version": "10.4.1"}
        install.install(self.ctx, termius)
        self.assertIn("termius-app", self.fake.installed)
        self.write("/etc/apt/sources.list.d/termius.list", "deb [arch=amd64 signed-by=/usr/share/keyrings/termius-2026.gpg,"
                   "/usr/share/keyrings/termius-2029.gpg] https://deb.termius.com squeeze main\n")
        for name in ("/usr/share/keyrings/termius-2026.gpg", "/usr/share/keyrings/termius-2029.gpg",
                     "/etc/default/termius-apt"):
            self.write(name, "x")
        install.remove(self.ctx, termius)
        self.assertNotIn("termius-app", self.fake.installed)
        for name in termius.vendor_files:
            self.assertFalse(self.file(name).exists(), name)

    def test_another_package_is_refused(self):
        self.fake.deb_fields["Package"] = "other"
        with self.assertRaises(system.RecipeError):
            install.install(self.ctx, self.lms)
        self.fake.deb_fields.update(Package="lm-studio", Architecture="arm64")
        with self.assertRaises(system.RecipeError):
            install.install(self.ctx, self.lms)
        self.assertEqual([], self.fake.ran("apt-get", "install"))

    def test_a_package_that_adds_its_own_repository(self):
        # TeamViewer's .deb holds its source (a conffile) and its script makes the key; apt updates it from there.
        teamviewer = spec.load(SPECS / "teamviewer.json")
        self.assertFalse(teamviewer.checks_updates)
        final = "https://dl.teamviewer.com/download/linux/version_15x/teamviewer_15.84.8_amd64.deb"
        self.downloads[teamviewer.download.url] = (final, b"deb")
        self.fake.deb_fields = {"Package": "teamviewer", "Architecture": "amd64", "Version": "15.84.8"}
        source, key = "/etc/apt/sources.list.d/teamviewer.list", "/usr/share/keyrings/teamviewer-keyring.gpg"

        def package_scripts(_names):
            self.write(source, f"deb [signed-by={key}] https://linux.teamviewer.com/deb stable main\n")
            self.write(key, "key")
        self.fake.on_install = package_scripts
        install.install(self.ctx, teamviewer)
        self.assertTrue(self.file(source).exists())
        runner = self.ctx.runner

        def purge_takes_the_conffile(args, **kwargs):
            if args[0] == "apt-get" and "purge" in args:
                self.file(source).unlink()
            return runner(args, **kwargs)
        self.ctx.runner = purge_takes_the_conffile
        install.remove(self.ctx, teamviewer)
        self.assertFalse(self.file(key).exists())   # the package's purge leaves it

    def test_megas_package_writes_a_source_its_purge_leaves(self):
        mega = spec.load(SPECS / "mega.json")
        self.downloads[mega.download.url] = (mega.download.url, b"deb")
        self.fake.deb_fields = {"Package": "megasync", "Architecture": "amd64", "Version": "7.0.0-2.1"}
        source, key = "/etc/apt/sources.list.d/megaio.sources", "/etc/apt/keyrings/meganz-archive-keyring.gpg"

        def package_scripts(_names):
            self.write(source, f"Types: deb\nURIs: https://mega.nz/linux/repo/xUbuntu_24.04/\nSuites: ./\nSigned-By: {key}\n")
            self.write(key, "key")
        self.fake.on_install = package_scripts
        install.install(self.ctx, mega)
        install.remove(self.ctx, mega)
        self.assertFalse(self.file(source).exists())
        self.assertFalse(self.file(key).exists())

    def test_webex_gets_the_apparmor_rule_its_package_writes_only_on_ubuntu(self):
        # Webex's postinst writes /etc/apparmor.d/webex only when /etc/os-release says Ubuntu, and not when
        # /etc/apparmor.d/Webex is there; its prerm deletes the lower-case one.
        webex = spec.load(SPECS / "webex.json")
        self.assertFalse(webex.checks_updates)
        self.downloads[webex.download.url] = (webex.download.url, b"deb")
        self.fake.deb_fields = {"Package": "webex", "Architecture": "amd64", "Version": "46.10.0.36042"}
        install.install(self.ctx, webex)
        self.assertIn("profile caramos-webex /opt/Webex/bin/CiscoCollabHost flags=(unconfined) {\n  userns,\n}\n",
                      self.file("/etc/apparmor.d/Webex").read_text())
        install.remove(self.ctx, webex)
        self.assertFalse(self.file("/etc/apparmor.d/Webex").exists())

    def test_a_published_sha256_is_checked(self):
        raw = raw_spec("lm-studio")
        raw["download"]["sha256"] = {"url": "https://installers.lmstudio.ai/sums.txt"}
        checked = parse("lm-studio", raw)
        self.fetch.data_by_url["https://installers.lmstudio.ai/sums.txt"] = (
            f"{'0' * 64}  LM-Studio-0.4.31-1-x64.deb\n".encode())
        with self.assertRaises(system.RecipeError):
            install.install(self.ctx, checked)
        self.fetch.data_by_url["https://installers.lmstudio.ai/sums.txt"] = (
            f"{hashlib.sha256(b'deb').hexdigest()}  LM-Studio-0.4.31-1-x64.deb\n".encode())
        install.install(self.ctx, checked)


def appimage_bytes():
    return b"\x7fELF\x02\x01\x01\x00AI\x02" + b"\0" * (1024 * 1024)


class AppImageTests(KindCase):
    def setUp(self):
        super().setUp()
        self.allm = spec.load(SPECS / "anythingllm.json")
        data = appimage_bytes()
        self.fetch.data_by_url[self.allm.download.version.url] = b"1.21.0"
        self.fetch.data_by_url[self.allm.download.sha256_url] = (
            f"{hashlib.sha256(data).hexdigest()}  AnythingLLMDesktop.AppImage\n".encode())
        self.downloads[self.allm.download.url] = (self.allm.download.url, data)
        self.fake.installed.add("libfuse2t64")

    def test_install_and_remove(self):
        install.install(self.ctx, self.allm)
        app = self.file("/opt/caramos-apps/anythingllm/AnythingLLMDesktop.AppImage")
        self.assertEqual(0o755, app.stat().st_mode & 0o777)
        profile = self.file("/etc/apparmor.d/caramos-anythingllm").read_text()
        self.assertIn("profile caramos-anythingllm /opt/caramos-apps/anythingllm/AnythingLLMDesktop.AppImage "
                      "flags=(unconfined) {\n  userns,\n", profile)
        entry = self.file("/usr/share/applications/caramos-anythingllm.desktop").read_text()
        self.assertIn("Exec=/opt/caramos-apps/anythingllm/AnythingLLMDesktop.AppImage\n", entry)
        self.assertIn("StartupWMClass=anythingllm-desktop\n", entry)
        self.assertEqual("1.21.0", json.loads(
            self.file("/var/lib/caramos-app-center/recipes/anythingllm.json").read_text())["version"])
        self.assertEqual([], self.fake.ran("apt-get"))   # libfuse2t64 is there already
        install.remove(self.ctx, self.allm)
        for path in ("/opt/caramos-apps/anythingllm", "/etc/apparmor.d/caramos-anythingllm",
                     "/usr/share/applications/caramos-anythingllm.desktop", "/opt/caramos-apps"):
            self.assertFalse(self.file(path).exists(), path)

    def test_the_apps_folder_stays_while_another_app_is_in_it(self):
        install.install(self.ctx, self.allm)
        self.file("/opt/caramos-apps/zed").mkdir()
        install.remove(self.ctx, self.allm)
        self.assertEqual(["zed"], os.listdir(self.file("/opt/caramos-apps")))

    def test_fuse_is_installed_when_missing(self):
        self.fake.installed.discard("libfuse2t64")
        install.install(self.ctx, self.allm)
        self.assertTrue(self.fake.ran("apt-get", "install", "libfuse2t64"))

    # Owner check 13/12: HeidiSQL needs libpq5; on a computer whose apt lists were a week old, apt-get asked for a
    # version Ubuntu had replaced (404) and the install stopped. The lists are read again once, then it goes on.

    def test_old_package_lists_are_read_again_once(self):
        self.fake.installed.discard("libfuse2t64")
        self.fake.stale = True
        install.install(self.ctx, self.allm)
        apt = [call for call in self.fake.calls if call[0] == "apt-get"]
        self.assertEqual(["install", "update", "install"],
                         [next(w for w in ("install", "update") if w in call) for call in apt])
        self.assertIn("libfuse2t64", self.fake.installed)
        self.assertEqual(["libfuse2t64"], self.state_of("anythingllm")["needs_added"])
        self.assertIn("apt's package lists are out of date; reading them again (apt-get update)", self.lines)

    def test_a_failure_that_is_not_the_lists_does_not_update_them(self):
        self.fake.installed.discard("libfuse2t64")
        self.fake.broken = True
        with self.assertRaisesRegex(system.RecipeError, "could not install libfuse2t64"):
            install.install(self.ctx, self.allm)
        self.assertEqual([], self.fake.ran("apt-get", "update"))
        self.assertEqual(1, len(self.fake.ran("apt-get", "install")))

    def test_the_lists_are_read_again_only_once(self):
        self.fake.installed.discard("libfuse2t64")
        self.fake.stale = True
        self.fake.on_install = None
        original = self.fake.__call__

        def still_stale(args, **kwargs):
            done = original(args, **kwargs)
            self.fake.stale = True   # a mirror that is still behind
            return done

        self.ctx.runner = still_stale
        with self.assertRaisesRegex(system.RecipeError, "could not install libfuse2t64"):
            install.install(self.ctx, self.allm)
        self.assertEqual(1, len(self.fake.ran("apt-get", "update")))
        self.assertEqual(2, len(self.fake.ran("apt-get", "install")))

    # Owner check 13/12: the libraries a recipe installed stayed after the app went, and Clean up could not take them.
    # They are given back to apt (marked automatic) when the app goes: not at install, where nothing depends on them
    # and autoremove would take them from the app still installed.

    def state_of(self, recipe):
        return json.loads(self.file(f"/var/lib/caramos-app-center/recipes/{recipe}.json").read_text())

    def test_a_library_the_install_added_is_marked_automatic_when_the_app_goes(self):
        self.fake.installed.discard("libfuse2t64")
        install.install(self.ctx, self.allm)
        self.assertEqual(["libfuse2t64"], self.state_of("anythingllm")["needs_added"])
        self.assertEqual([], self.fake.ran("apt-mark"))   # not while the app is there
        install.install(self.ctx, self.allm)   # an update: the library is there now, the state still says who added it
        self.assertEqual(["libfuse2t64"], self.state_of("anythingllm")["needs_added"])
        install.remove(self.ctx, self.allm)
        self.assertEqual([["apt-mark", "auto", "libfuse2t64"]], self.fake.ran("apt-mark"))

    def test_a_library_that_was_there_before_stays_as_it_was(self):
        install.install(self.ctx, self.allm)   # libfuse2t64 was installed before (setUp)
        self.assertEqual([], self.state_of("anythingllm")["needs_added"])
        install.remove(self.ctx, self.allm)
        self.assertEqual([], self.fake.ran("apt-mark"))

    def test_a_library_another_installed_app_needs_stays(self):
        self.fake.installed.discard("libfuse2t64")
        install.install(self.ctx, self.allm)
        # Tabby (an AppImage too) was installed after, with libfuse2t64 already there.
        self.write("/var/lib/caramos-app-center/recipes/tabby.json", json.dumps({"recipe": "tabby"}))
        install.remove(self.ctx, self.allm)
        self.assertEqual([], self.fake.ran("apt-mark"))   # Tabby's spec cannot be read here: nothing is marked
        self.fake.installed.discard("libfuse2t64")
        install.install(self.ctx, self.allm)
        self.file("/usr/share/caramos-app-center/recipes/specs").mkdir(parents=True)
        shutil.copy(SPECS / "tabby.json", self.file("/usr/share/caramos-app-center/recipes/specs/tabby.json"))
        install.remove(self.ctx, self.allm)
        self.assertEqual([], self.fake.ran("apt-mark"))   # Tabby needs it
        self.assertIn("libfuse2t64 stays: Tabby needs it", self.lines)

    def test_a_library_removed_meanwhile_is_not_marked(self):
        self.fake.installed.discard("libfuse2t64")
        install.install(self.ctx, self.allm)
        self.fake.installed.discard("libfuse2t64")
        install.remove(self.ctx, self.allm)
        self.assertEqual([], self.fake.ran("apt-mark"))

    def test_a_wrong_sum_or_not_an_appimage(self):
        self.downloads[self.allm.download.url] = (self.allm.download.url, appimage_bytes()[:-1])
        with self.assertRaises(system.RecipeError):
            install.install(self.ctx, self.allm)
        data = b"#!/bin/sh\n" + b"\0" * (1024 * 1024)
        self.downloads[self.allm.download.url] = (self.allm.download.url, data)
        self.fetch.data_by_url[self.allm.download.sha256_url] = hashlib.sha256(data).hexdigest().encode()
        with self.assertRaises(system.RecipeError):
            install.install(self.ctx, self.allm)
        self.assertFalse(self.file("/opt/caramos-apps/anythingllm/AnythingLLMDesktop.AppImage").exists())


def tar_gz(files, links=()):
    buffer = io.BytesIO()
    with tarfile.open(fileobj=buffer, mode="w:gz") as tar:
        for name, data in files.items():
            info = tarfile.TarInfo(name)
            info.size, info.mode = len(data), 0o755
            tar.addfile(info, io.BytesIO(data))
        for name, target in links:
            info = tarfile.TarInfo(name)
            info.type, info.linkname = tarfile.SYMTYPE, target
            tar.addfile(info)
    return buffer.getvalue()


class ArchiveTests(KindCase):
    def setUp(self):
        super().setUp()
        self.zed = spec.load(SPECS / "zed.json")
        self.release("1.32.0", tar_gz({"zed.app/bin/zed": b"cli", "zed.app/libexec/zed-editor": b"editor"}))

    def release(self, version, data):
        url = f"https://github.com/zed-industries/zed/releases/download/v{version}/zed-linux-x86_64.tar.gz"
        self.fetch.json_by_url[latest.GITHUB_API.format(repo="zed-industries/zed")] = {
            "tag_name": f"v{version}", "assets": [{"name": "zed-linux-x86_64.tar.gz", "size": len(data),
                                                   "browser_download_url": url,
                                                   "digest": "sha256:" + hashlib.sha256(data).hexdigest()}]}
        self.downloads[url] = ("https://release-assets.githubusercontent.com/x", data)

    def test_install_update_and_remove(self):
        install.install(self.ctx, self.zed)
        self.assertEqual(b"editor", self.file("/opt/caramos-apps/zed/zed.app/libexec/zed-editor").read_bytes())
        wrapper = self.file("/usr/local/bin/zed").read_text()
        self.assertIn("export ZED_UPDATE_EXPLANATION='The CaramOS App Center updates Zed: open App Center, Updates.'\n"
                      "exec '/opt/caramos-apps/zed/zed.app/bin/zed' \"$@\"\n", wrapper)
        entry = self.file("/usr/share/applications/caramos-zed.desktop").read_text()
        self.assertIn('Exec=env "ZED_UPDATE_EXPLANATION=The CaramOS App Center updates Zed: open App Center, Updates."'
                      " /opt/caramos-apps/zed/zed.app/bin/zed %U\n", entry)
        self.assertIn("MimeType=text/plain;application/x-zerosize;x-scheme-handler/zed;\n", entry)
        self.release("1.33.0", tar_gz({"zed.app/bin/zed": b"cli2", "zed.app/libexec/zed-editor": b"editor2"}))
        install.install(self.ctx, self.zed)
        self.assertEqual(b"editor2", self.file("/opt/caramos-apps/zed/zed.app/libexec/zed-editor").read_bytes())
        self.assertEqual(["zed"], os.listdir(self.file("/opt/caramos-apps")))
        self.assertEqual("1.33.0", json.loads(
            self.file("/var/lib/caramos-app-center/recipes/zed.json").read_text())["version"])
        install.remove(self.ctx, self.zed)
        for path in ("/opt/caramos-apps/zed", "/usr/local/bin/zed", "/usr/share/applications/caramos-zed.desktop"):
            self.assertFalse(self.file(path).exists(), path)

    def test_an_electron_app_in_an_archive_gets_a_profile_for_its_folder(self):
        # Postman: its launcher starts another binary in the folder, and that one makes the sandbox.
        zed = parse("zed", {**raw_spec("zed"), "apparmor": True})
        install.install(self.ctx, zed)
        profile = self.file("/etc/apparmor.d/caramos-zed").read_text()
        self.assertIn("profile caramos-zed /opt/caramos-apps/zed/** flags=(unconfined) {\n  userns,\n", profile)
        install.remove(self.ctx, zed)
        self.assertFalse(self.file("/etc/apparmor.d/caramos-zed").exists())
        self.assertTrue(spec.load(SPECS / "postman.json").apparmor)

    def test_a_command_of_someone_else_stops_the_install(self):
        self.write("/usr/local/bin/zed", "#!/bin/sh\necho mine\n")
        with self.assertRaises(system.RecipeError):
            install.install(self.ctx, self.zed)
        install.remove(self.ctx, self.zed)
        self.assertTrue(self.file("/usr/local/bin/zed").exists())

    def test_an_archive_that_reaches_outside_is_refused(self):
        for bad in (tar_gz({"../../etc/evil": b"x", "zed.app/libexec/zed-editor": b"e"}),
                    tar_gz({"zed.app/libexec/zed-editor": b"e"}, links=[("zed.app/x", "/etc/shadow")])):
            self.release("1.32.0", bad)
            with self.assertRaises(system.RecipeError):
                install.install(self.ctx, self.zed)
            self.assertFalse(self.file("/opt/caramos-apps/zed").exists())
            self.assertFalse(self.file("/etc/evil").exists())

    def test_a_zip(self):
        buffer = io.BytesIO()
        with zipfile.ZipFile(buffer, "w") as zipped:
            zipped.writestr("zed.app/libexec/zed-editor", b"e")
            zipped.writestr("zed.app/bin/zed", b"c")
        self.release("1.32.0", buffer.getvalue())
        install.install(self.ctx, self.zed)
        self.assertTrue(self.file("/opt/caramos-apps/zed/zed.app/bin/zed").is_file())
        buffer = io.BytesIO()
        with zipfile.ZipFile(buffer, "w") as zipped:
            zipped.writestr("../evil", b"e")
        self.release("1.32.1", buffer.getvalue())
        with self.assertRaises(system.RecipeError):
            install.install(self.ctx, self.zed)


class PageDownloadTests(KindCase):
    def test_the_antigravity_cli_checks_the_sha512(self):
        cli = spec.load(SPECS / "antigravity-cli.json")
        data = tar_gz({"antigravity": b"agy"})
        url = ("https://storage.googleapis.com/antigravity-public/antigravity-cli/1.5.30-6546581994995712/linux-x64/"
               "cli_linux_x64.tar.gz")

        def manifest(checksum):
            text = f'{{"version": "1.5.30", "url": "{url}", "sha512": "{checksum}"}}'
            self.fetch.data_by_url[cli.download.page.url] = text.encode()

        self.fetch.heads[url] = (url, len(data))
        self.downloads[url] = (url, data)
        manifest("e" * 128)
        with self.assertRaises(system.RecipeError):
            install.install(self.ctx, cli)
        self.assertFalse(self.file("/opt/caramos-apps/antigravity-cli").exists())
        manifest(hashlib.sha512(data).hexdigest())
        install.install(self.ctx, cli)
        self.assertEqual(b"agy", self.file("/opt/caramos-apps/antigravity-cli/antigravity").read_bytes())
        self.assertIn("export AGY_CLI_DISABLE_AUTO_UPDATE='true'\nexec '/opt/caramos-apps/antigravity-cli/antigravity'",
                      self.file("/usr/local/bin/agy").read_text())
        self.assertTrue(any("matches the developer's sha512" in line for line in self.lines), self.lines)
        install.remove(self.ctx, cli)
        self.assertFalse(self.file("/usr/local/bin/agy").exists())


class FeedDownloadTests(KindCase):
    def test_chatbox_checks_the_sha512_its_feed_gives(self):
        chatbox = spec.load(SPECS / "chatbox.json")
        data = appimage_bytes()
        url = "https://download.chatboxai.app/releases/Chatbox-1.25.0-x86_64.AppImage"

        def feed(digest):
            self.fetch.data_by_url[chatbox.download.feed.url] = (
                f"version: 1.25.0\nfiles:\n  - url: Chatbox-1.25.0-x86_64.AppImage\n"
                f"    sha512: {base64.b64encode(digest).decode()}\n    size: {len(data)}\n").encode()

        self.downloads[url] = (url, data)
        self.fake.installed.add("libfuse2t64")
        feed(hashlib.sha512(b"another file").digest())
        with self.assertRaises(system.RecipeError):
            install.install(self.ctx, chatbox)
        self.assertFalse(self.file("/opt/caramos-apps/chatbox/Chatbox-x86_64.AppImage").exists())
        feed(hashlib.sha512(data).digest())
        install.install(self.ctx, chatbox)
        self.assertEqual(data, self.file("/opt/caramos-apps/chatbox/Chatbox-x86_64.AppImage").read_bytes())
        self.assertEqual("1.25.0", json.loads(
            self.file("/var/lib/caramos-app-center/recipes/chatbox.json").read_text())["version"])
        self.assertTrue(any("matches the developer's sha512" in line for line in self.lines), self.lines)
        self.assertTrue(spec.load(SPECS / "chatbox.json").checks_updates)


def zip_of(files, mode=0o644):
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as zipped:
        for name, data in files.items():
            info = zipfile.ZipInfo(name)
            info.create_system, info.external_attr = 3, (0o100000 | mode) << 16
            zipped.writestr(info, data)
    return buffer.getvalue()


class ExecutableTests(KindCase):
    """Stability Matrix: its zip holds StabilityMatrix.AppImage without the exec bit (mode 0644); the spec's
    "executable" names the files to make executable."""

    def setUp(self):
        super().setUp()
        self.sm = spec.load(SPECS / "stability-matrix.json")
        self.fake.installed.add("fuse3")

    def release(self, data, version="2.17.0"):
        name = "StabilityMatrix-linux-x64.zip"
        url = f"https://github.com/LykosAI/StabilityMatrix/releases/download/v{version}/{name}"
        self.fetch.json_by_url[latest.GITHUB_API.format(repo="LykosAI/StabilityMatrix")] = {
            "tag_name": f"v{version}", "assets": [{"name": name, "size": len(data), "browser_download_url": url,
                                                   "digest": "sha256:" + hashlib.sha256(data).hexdigest()}]}
        self.downloads[url] = ("https://release-assets.githubusercontent.com/x", data)

    def test_the_appimage_in_the_zip_becomes_executable(self):
        self.assertEqual(("StabilityMatrix.AppImage",), self.sm.executable)
        self.release(zip_of({"StabilityMatrix.AppImage": appimage_bytes(), "README.txt": b"read me"}))
        install.install(self.ctx, self.sm)
        folder = self.file("/opt/caramos-apps/stability-matrix")
        self.assertEqual(0o755, (folder / "StabilityMatrix.AppImage").stat().st_mode & 0o777)
        self.assertEqual(0o644, (folder / "README.txt").stat().st_mode & 0o777)
        entry = self.file("/usr/share/applications/caramos-stability-matrix.desktop").read_text()
        self.assertIn("Exec=/opt/caramos-apps/stability-matrix/StabilityMatrix.AppImage\n", entry)
        install.remove(self.ctx, self.sm)
        for path in ("/opt/caramos-apps", "/usr/share/applications/caramos-stability-matrix.desktop",
                     "/var/lib/caramos-app-center/recipes/stability-matrix.json"):
            self.assertFalse(self.file(path).exists(), path)

    def test_a_missing_file_or_a_link_is_refused(self):
        self.release(zip_of({"StabilityMatrix.AppImage": appimage_bytes()}))
        install.install(self.ctx, self.sm)
        self.release(zip_of({"Other.AppImage": appimage_bytes()}), version="2.17.1")
        with self.assertRaises(system.RecipeError):
            install.install(self.ctx, self.sm)
        # The installed version stays as it was.
        self.assertTrue(self.file("/opt/caramos-apps/stability-matrix/StabilityMatrix.AppImage").is_file())
        self.assertEqual(["stability-matrix"], os.listdir(self.file("/opt/caramos-apps")))
        # A link, even one inside the folder, is not made executable: chmod would follow it.
        zed = parse("zed", {**raw_spec("zed"), "executable": ["zed.app/run"]})
        url = "https://github.com/zed-industries/zed/releases/download/v1.32.0/zed-linux-x86_64.tar.gz"
        data = tar_gz({"zed.app/bin/zed": b"c", "zed.app/libexec/zed-editor": b"e"}, links=[("zed.app/run", "bin/zed")])
        self.fetch.json_by_url[latest.GITHUB_API.format(repo="zed-industries/zed")] = {
            "tag_name": "v1.32.0", "assets": [{"name": "zed-linux-x86_64.tar.gz", "size": len(data),
                                               "browser_download_url": url,
                                               "digest": "sha256:" + hashlib.sha256(data).hexdigest()}]}
        self.downloads[url] = (url, data)
        with self.assertRaises(system.RecipeError):
            install.install(self.ctx, zed)
        self.assertFalse(self.file("/opt/caramos-apps/zed").exists())


def tar_zst(files):
    raw = tar_gz(files)
    plain = gzip.decompress(raw)
    return subprocess.run(["zstd", "-q", "-c"], input=plain, stdout=subprocess.PIPE, check=True).stdout


@unittest.skipIf(shutil.which("zstd") is None, "zstd is not installed")
class ServiceTests(KindCase):
    """Ollama: a .tar.zst from GitHub, and its server as a systemd service of its own user."""

    def setUp(self):
        super().setUp()
        self.ollama = spec.load(SPECS / "ollama.json")
        self.release("0.40.22", tar_zst({"bin/ollama": b"server", "lib/ollama/libggml.so": b"lib"}))

    def release(self, version, data):
        url = f"https://github.com/ollama/ollama/releases/download/v{version}/ollama-linux-amd64.tar.zst"
        self.fetch.json_by_url[latest.GITHUB_API.format(repo="ollama/ollama")] = {
            "tag_name": f"v{version}", "assets": [{"name": "ollama-linux-amd64.tar.zst", "size": len(data),
                                                   "browser_download_url": url,
                                                   "digest": "sha256:" + hashlib.sha256(data).hexdigest()}]}
        self.downloads[url] = ("https://release-assets.githubusercontent.com/x", data)

    def test_install_update_and_remove(self):
        install.install(self.ctx, self.ollama)
        self.assertEqual(b"server", self.file("/opt/caramos-apps/ollama/bin/ollama").read_bytes())
        self.assertEqual(b"lib", self.file("/opt/caramos-apps/ollama/lib/ollama/libggml.so").read_bytes())
        unit = self.file("/etc/systemd/system/ollama.service").read_text()
        self.assertIn("ExecStart=/opt/caramos-apps/ollama/bin/ollama serve\nUser=ollama\nGroup=ollama\n", unit)
        self.assertIn("WantedBy=multi-user.target\n", unit)
        self.assertEqual([["useradd", "-r", "-s", "/bin/false", "-U", "-m", "-d", "/usr/share/ollama", "ollama"]],
                         self.fake.ran("useradd"))
        self.assertTrue(self.fake.ran("systemctl", "enable", "ollama.service"))
        self.assertTrue(self.fake.ran("systemctl", "restart", "ollama.service"))
        self.assertTrue(self.fake.ran("apt-get", "zstd"))
        self.assertTrue(json.loads(self.file("/var/lib/caramos-app-center/recipes/ollama.json").read_text())["service_user"])
        # An update: the new files, the service restarted, the user made once.
        self.release("0.40.23", tar_zst({"bin/ollama": b"server2", "lib/ollama/libggml.so": b"lib2"}))
        install.install(self.ctx, self.ollama)
        self.assertEqual(b"server2", self.file("/opt/caramos-apps/ollama/bin/ollama").read_bytes())
        self.assertEqual(1, len(self.fake.ran("useradd")))
        self.assertEqual(2, len(self.fake.ran("systemctl", "restart", "ollama.service")))
        self.write("/usr/share/ollama/.ollama/models/blob", "model")
        install.remove(self.ctx, self.ollama)
        self.assertTrue(self.fake.ran("systemctl", "disable", "--now", "ollama.service"))
        self.assertEqual([["userdel", "ollama"]], self.fake.ran("userdel"))
        self.assertEqual([], self.fake.ran("groupdel"))   # userdel took the group
        for path in ("/etc/systemd/system/ollama.service", "/usr/share/ollama", "/opt/caramos-apps/ollama",
                     "/usr/local/bin/ollama"):
            self.assertFalse(self.file(path).exists(), path)

    def test_a_user_and_a_unit_of_someone_else(self):
        # An Ollama installed by hand before: its unit stops the install; its user and models stay.
        self.write("/etc/systemd/system/ollama.service", "[Service]\nExecStart=/usr/bin/ollama serve\n")
        with self.assertRaises(system.RecipeError):
            install.install(self.ctx, self.ollama)
        self.file("/etc/systemd/system/ollama.service").unlink()
        self.fake.users.add("ollama")
        self.write("/usr/share/ollama/.ollama/models/blob", "model")
        install.install(self.ctx, self.ollama)
        self.assertEqual([], self.fake.ran("useradd"))
        install.remove(self.ctx, self.ollama)
        self.assertEqual([], self.fake.ran("userdel"))
        self.assertTrue(self.file("/usr/share/ollama/.ollama/models/blob").exists())
        # A home with no user: not the App Center's to take.
        self.fake.users.clear()
        with self.assertRaises(system.RecipeError):
            install.install(self.ctx, self.ollama)

    def test_a_broken_or_hostile_zst(self):
        for bad in (b"\x28\xb5\x2f\xfd" + b"not zstd", tar_zst({"../../etc/evil": b"x", "bin/ollama": b"s"})):
            self.release("0.40.22", bad)
            with self.assertRaises(system.RecipeError):
                install.install(self.ctx, self.ollama)
            self.assertFalse(self.file("/opt/caramos-apps/ollama").exists())
            self.assertFalse(self.file("/etc/evil").exists())
            self.assertFalse(self.file("/etc/systemd/system/ollama.service").exists())

    def test_the_service_spec(self):
        raw = raw_spec("ollama")
        for change in (lambda r: r["service"].update(home="/usr/share/doc/ollama"),
                       lambda r: r["service"].update(home="/home/ollama"),
                       lambda r: r["service"].update(exec="bin/ollama serve"),
                       lambda r: r["service"].update(args="serve; rm -rf /"),
                       lambda r: r["service"].update(user="Root"),
                       lambda r: r["service"].pop("user")):
            broken = json.loads(json.dumps(raw))
            change(broken)
            with self.assertRaises(spec.SpecError):
                spec.parse("ollama", broken)


class CliTests(KindCase):
    def setUp(self):
        super().setUp()
        self.codex = spec.load(SPECS / "codex.json")
        data = tar_gz({"bin/codex": b"codex", "codex-package.json": b"{}"})
        name = "codex-package-x86_64-unknown-linux-musl.tar.gz"
        url = f"https://github.com/openai/codex/releases/download/rust-v0.177.3/{name}"
        self.fetch.json_by_url[latest.GITHUB_API.format(repo="openai/codex")] = {
            "tag_name": "rust-v0.177.3", "assets": [{"name": name, "size": len(data), "browser_download_url": url,
                                                     "digest": "sha256:" + hashlib.sha256(data).hexdigest()}]}
        self.downloads[url] = (url, data)

    def test_install_and_remove(self):
        install.install(self.ctx, self.codex)
        link = self.file("/usr/local/bin/codex")
        self.assertEqual("/opt/caramos-apps/codex/bin/codex", os.readlink(link))
        self.assertIn("check_for_update_on_startup = false\n", self.file("/etc/codex/config.toml").read_text())
        entry = self.file("/usr/share/applications/caramos-codex.desktop").read_text()
        self.assertIn("Exec=x-terminal-emulator -e /opt/caramos-apps/codex/bin/codex\n", entry)
        install.remove(self.ctx, self.codex)
        for path in ("/opt/caramos-apps/codex", "/usr/local/bin/codex", "/etc/codex",
                     "/usr/share/applications/caramos-codex.desktop"):
            self.assertFalse(self.file(path).exists() or self.file(path).is_symlink(), path)

    def test_a_config_file_someone_wrote_stays(self):
        self.write("/etc/codex/config.toml", "model = \"mine\"\n")
        install.install(self.ctx, self.codex)
        self.assertEqual("model = \"mine\"\n", self.file("/etc/codex/config.toml").read_text())
        install.remove(self.ctx, self.codex)
        self.assertTrue(self.file("/etc/codex/config.toml").exists())

    def test_a_config_file_changed_after_the_install_stays(self):
        install.install(self.ctx, self.codex)
        self.write("/etc/codex/config.toml", "check_for_update_on_startup = true\n")
        install.install(self.ctx, self.codex)   # an update writes the App Center's file again
        self.assertIn("= false", self.file("/etc/codex/config.toml").read_text())
        self.write("/etc/codex/config.toml", "changed\n")
        install.remove(self.ctx, self.codex)
        self.assertTrue(self.file("/etc/codex/config.toml").exists())

    def test_an_npm_package(self):
        raw = raw_spec("codex")
        raw.pop("download")
        raw.update(npm={"package": "@scope/tool"}, check="bin/tool", commands={"tool": "bin/tool"},
                   launcher={**raw["launcher"], "exec": "bin/tool"})
        tool = parse("tool", raw)
        self.fetch.json_by_url[latest.NPM_REGISTRY.format(package="@scope%2Ftool")] = {"version": "1.2.3"}
        install.install(self.ctx, tool)
        npm, = [call for call in self.fake.calls if call[0] == "npm"]
        self.assertIn("--ignore-scripts", npm)
        self.assertEqual("@scope/tool@1.2.3", npm[-1])
        self.assertTrue(self.fake.ran("apt-get", "install", "nodejs"))
        # Node.js and npm were not there: they go back to apt when the app goes (owner check 13/12).
        state = json.loads(self.file("/var/lib/caramos-app-center/recipes/tool.json").read_text())
        self.assertEqual(["nodejs", "npm"], state["needs_added"])
        self.assertEqual("/opt/caramos-apps/tool/bin/tool", os.readlink(self.file("/usr/local/bin/tool")))
        self.fake.node = "v16.0.0"
        with self.assertRaises(system.RecipeError):
            install.install(self.ctx, tool)


FLATPAKREF = """[Flatpak Ref]
Name=com.notion.app.desktop.notion
Branch=stable
Title=Notion Desktop
Url=https://app.linux-packages.notion.com/
RuntimeRepo=flathub
CollectionID=com.notion.LinuxPackages.Prod
IsRuntime=false
GPGKey={key}
"""


class VendorFlatpakTests(KindCase):
    def setUp(self):
        super().setUp()
        self.notion = spec.load(SPECS / "notion.json")
        self.key = b"notion key"
        self.keys[self.key] = list(self.notion.fingerprints)
        self.ref(FLATPAKREF)

    def ref(self, text):
        self.fetch.data_by_url[self.notion.flatpakref] = text.format(key=base64.b64encode(self.key).decode()).encode()

    def test_install_and_remove(self):
        install.install(self.ctx, self.notion)
        add, = self.fake.ran("flatpak", "remote-add")
        self.assertIn("--collection-id=com.notion.LinuxPackages.Prod", add)
        self.assertEqual(["notion", "https://app.linux-packages.notion.com/"], add[-2:])
        self.assertEqual({"com.notion.app.desktop.notion": "notion"}, self.fake.flatpaks)
        install.install(self.ctx, self.notion)   # again: the remote is there, its key is renewed
        self.assertTrue(self.fake.ran("flatpak", "remote-modify"))
        install.remove(self.ctx, self.notion)
        self.assertEqual({}, self.fake.flatpaks)
        self.assertEqual({}, self.fake.remotes)

    def test_a_wrong_ref_or_key_is_refused(self):
        for text in (FLATPAKREF.replace("Name=com.notion.app.desktop.notion", "Name=org.evil.App"),
                     FLATPAKREF.replace("https://app.linux-packages.notion.com/", "https://evil.example/"),
                     FLATPAKREF.replace("IsRuntime=false", "IsRuntime=true"), "not a ref"):
            self.ref(text)
            with self.assertRaises(system.RecipeError):
                install.install(self.ctx, self.notion)
        self.ref(FLATPAKREF)
        self.keys[self.key] = ["A" * 40]
        with self.assertRaises(system.RecipeError):
            install.install(self.ctx, self.notion)
        self.assertEqual([], self.fake.ran("flatpak", "install"))

    def test_the_remote_stays_while_something_comes_from_it(self):
        install.install(self.ctx, self.notion)
        self.fake.flatpaks["com.notion.Other"] = "notion"
        install.remove(self.ctx, self.notion)
        self.assertIn("notion", self.fake.remotes)


class RunTests(KindCase):
    def test_a_broken_spec_and_a_failure_say_why_on_the_last_line(self):
        bad = self.root / "bad.json"
        bad.write_text("{}")
        self.assertEqual(1, run.main(["recipe", str(bad), "install"], self.ctx))
        self.assertEqual(2, run.main(["recipe", str(bad), "upgrade"], self.ctx))
        lms = self.root / "lm-studio.json"
        lms.write_text((SPECS / "lm-studio.json").read_text())
        self.fetch.heads[spec.load(lms).download.url] = ("https://evil.example/LM-Studio-1.0.0-1-x64.deb", 1)
        output = io.StringIO()
        from contextlib import redirect_stdout
        with redirect_stdout(output):
            self.assertEqual(1, run.main(["recipe", str(lms), "install"], self.ctx))
        self.assertIn("LM Studio could not be installed:", output.getvalue().splitlines()[-1])


def catalog_entry(catalog_id="zed", version="1.32.0"):
    return Entry(id=f"catalog:{catalog_id}", name="Zed", kind=Kind.APP, tab=Tab.YOURS, section="windows",
                 origin=Origin.DISTRO, catalog_id=catalog_id, version=version)


class RecipeUpdateTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name)
        self.catalog = load_catalog(CATALOG, recipe_dir=DATA / "recipes")
        self.state = self.dir / "state"
        self.state.mkdir()
        (self.state / "zed.json").write_text(json.dumps({"version": "1.32.0"}))
        self.cache = self.dir / "updates.json"
        self.asked = []

    def tearDown(self):
        self.tmp.cleanup()

    def newest(self, version):
        def answer(spec_, _fetch):
            self.asked.append(spec_.recipe)
            if version is None:
                raise OSError("offline")
            return latest.Release(version, "https://x", "", 9)
        return answer

    def check(self, now, version, installed=("zed", "vscode", "lm-studio"), packages=None):
        return recipe_updates.recipes_update(self.catalog, installed, self.cache, now, packages=packages or {},
                                             spec_dir=SPECS, state_dir=self.state, newest=self.newest(version))

    def test_a_newer_version_is_a_row_and_asks_once_every_six_hours(self):
        found, failed = self.check(1000, "1.33.0", installed=("zed", "vscode"))
        self.assertEqual(({"zed": UpdateInfo("1.32.0", "1.33.0", 9, "recipe")}, False), (found, failed))
        self.assertEqual(["zed"], self.asked)   # VS Code: apt finds its updates
        self.check(1000 + 3600, "1.34.0", installed=("zed",))
        self.assertEqual(["zed"], self.asked)
        self.assertEqual({"zed": UpdateInfo("1.32.0", "1.33.0", 9, "recipe")},
                         recipe_updates.recipes_cached(self.catalog, ["zed"], self.cache, packages={},
                                                       spec_dir=SPECS, state_dir=self.state))
        self.check(1000 + 7 * 3600, "1.32.0", installed=("zed",))
        self.assertEqual(["zed", "zed"], self.asked)

    def test_offline_keeps_the_old_answer(self):
        self.check(1000, "1.33.0", installed=("zed",))
        found, failed = self.check(1000 + 7 * 3600, None, installed=("zed",))
        self.assertTrue(failed)
        self.assertIn("zed", found)

    def test_lm_studio_compares_with_its_package(self):
        found, _ = self.check(1000, "0.4.32", installed=("lm-studio",), packages={"lm-studio": "0.4.31+1"})
        self.assertEqual(UpdateInfo("0.4.31+1", "0.4.32", 9, "recipe"), found["lm-studio"])
        self.cache.unlink()
        found, _ = self.check(1000, "0.4.32", installed=("lm-studio",), packages={"lm-studio": "0.4.32+1"})
        self.assertEqual({}, found)   # the app updated itself

    def test_the_row_runs_the_recipe_again(self):
        zed = catalog_entry()
        info = UpdateInfo("1.32.0", "1.33.0", 9, "recipe")
        view = updates.group_updates([zed], updates.AptUpdates({}, [], []), {}, None, checked_at="t",
                                     apt_lists_age_hours=None, recipes={"zed": info})
        self.assertEqual([(zed, info)], view.apps)
        self.assertEqual([("batch", ["recipe-reinstall=zed"])], rowmodel.updates_steps(view))
        shown = replace(zed, update=info)
        self.assertEqual([("recipe-reinstall", ["zed"])],
                         rowmodel.entry_steps(shown, "update", apt_updates={}, plan=None, method="recipe"))


if __name__ == "__main__":
    unittest.main()
