# Adding an app with a recipe spec

An app the App Center installs from its developer (not Flathub, not Ubuntu) is one JSON spec that a generic recipe
runs. There are six kinds. The code is in `usr/lib/python3/dist-packages/caramos_app_center/recipe_kinds/`, the
specs are in `usr/share/caramos-app-center/recipes/specs/`, and the helper runs them as root through
`/usr/lib/caramos-app-center/caramos-app-center-recipe <spec.json> install|remove`.

Older recipes stay as scripts (`recipes/<name>`). Do not move them to specs. A recipe is either a script or a spec,
never both.

| Kind | Use it for | Catalog `source` (Nguồn cài) | Updates |
| --- | --- | --- | --- |
| `vendor-apt` | the developer's apt repository | `vendor-apt` (Kho apt của hãng) | apt, with the system |
| `vendor-deb` | a .deb at a fixed "latest" address, no repository | `vendor-deb` (.deb của hãng) | App Center (Updates page) |
| `appimage` | an AppImage | `vendor-appimage` (AppImage của hãng) | App Center |
| `archive` | a .tar.gz, .tar.xz or .zip | `vendor-archive` (Tệp nén của hãng) | App Center |
| `cli` | a command-line tool (archive or npm package) | `cli` (Công cụ dòng lệnh) | App Center |
| `vendor-flatpak` | the developer's own Flatpak repository | `vendor-flatpak` (Flatpak của hãng) | Flatpak, with the other apps |

"App Center" updates: once every 6 hours, the Updates page asks the developer's server for the newest version. That is
the address a "latest" URL redirects to, a version file, a download page or update feed, or GitHub's latest release.
If the installed version is older, the page shows a row, and the Update button runs the recipe's install again. Every
kind's install can run again over an installed app and takes the newest version.

The pilots are working examples: `vscode`, `claude-code` (vendor-apt), `lm-studio` (vendor-deb), `anythingllm`
(appimage), `zed` (archive), `codex` (cli), `notion` (vendor-flatpak).

## Files to add for one app

1. `usr/share/caramos-app-center/recipes/specs/<id>.json`: the spec. Name it after the catalog id.
2. An entry in `usr/share/caramos-app-center/catalog.json` with `"install": {"recipe": "<id>"}`. A well-known app also
   goes in one step of the first-run picker (`steps[].apps`); the others are found by search, which lists the
   catalog's apps first. See "The catalog entry" below.
3. `usr/share/caramos-app-center/icons/<id>.png`: 128×128 PNG, the app's real icon. Take it from the developer's
   package (`usr/share/icons/hicolor/512x512/apps/…` in the .deb or archive) or the developer's site
   (`apple-touch-icon`, `icon.png`). Resize with
   `convert in.png -strip -background none -resize 128x128 -gravity center -extent 128x128 PNG32:<id>.png`.
4. Tests (see "Tests").

## Fields every kind may have

| Field | Meaning |
| --- | --- |
| `kind` | One of the six kinds. Required. |
| `name` | The app's name, for log lines and the menu entry. Required. |
| `launcher` | The menu entry the recipe writes, `/usr/share/applications/caramos-<id>.desktop`. Leave it out when the package has its own `.desktop` file (VS Code, LM Studio, a Flatpak). Fields: `name`, `icon` (a file in `icons/`), `exec` (a path inside the app's folder, or an absolute path under `/usr/bin` or `/opt`), `args` (`%U`, `%u`, `%F` or `%f`), `terminal` (`true`: opens `x-terminal-emulator -e <exec>`), `comment` `{vi, en}`, `categories`, `mime`, `wm_class` (the window's `StartupWMClass`, so the dock groups it). |
| `purge` | Other paths remove deletes (under `/etc/`, `/opt/`, `/var/lib/` or `/usr/share/applications/`). Never a home folder: user data stays, and the catalog's `remove_note` says where. |
| `files` | Config files under `/etc` (`path`, `content` ending in a newline), or a menu entry under `/usr/local/share/applications` that wins over the package's own entry of the same name (Dropbox). Written only when absent, and removed only if unchanged. An app installed before a spec gained a file does not get it, and a menu entry stays when the app is removed outside the App Center, unless `debian/postinst` runs `caramos-app-center-recipe <spec> refresh` (with a line in `debian/triggers`), as for Dropbox. |
| `menu_entry` | Only vendor-apt: a menu entry for an app whose packages bring none (Tailscale). The text of a `.desktop` file, instead of a `launcher`. The App Center builds a small package for it, `caramos-<recipe>`, that depends on the app's packages and owns `/usr/share/applications/caramos-<recipe>.desktop`. So "Uninstall" in the Start menu removes the whole app, not only its icon, and what the recipe wrote (source, key) goes with it. The entry is in the menu at once: `/usr/share/applications` is watched in every session, while `/usr/local/share/applications` only is when the folder was there at login (`debian/postinst` makes it, for Dropbox). |
| `needs` | Ubuntu packages the app needs (`libfuse2t64` for an AppImage). The ones the install added (not on the computer before) are noted in the state (`needs_added`) and marked automatic when the app goes, so Clean up (autoremove) can take them; one another installed recipe needs stays. Node.js and npm of the npm kind count the same way. |

The spec is checked as a whole (`recipe_kinds/spec.py`). An unknown field, an `http://` address, a path outside the
allowed folders, or a lowercase fingerprint fails `load()`. The unit tests catch this.

### Addresses that name the Ubuntu release

One App Center serves CaramOS 1.x (Ubuntu 24.04, noble) and 2.x (26.04, resolute). When the developer's address names the
release, write `{ubuntu}` for its name and `{ubuntu_number}` for its number, in `key.url`, `source.uris`,
`source.suites` or `download.url` only: `"suites": "{ubuntu}"` (Docker), `…/xUbuntu_{ubuntu_number}` (OneDrive). They
are filled in from `UBUNTU_CODENAME` in `/etc/os-release`. The names and numbers are in `ubuntu.py`; a computer with
another release is told so and nothing is installed. Check that both addresses answer, and leave the placeholder out when
the developer serves one build for all releases. `tests/test_recipe_kinds.py` compares the addresses with written ones.

## vendor-apt

```json
{
  "kind": "vendor-apt",
  "name": "Claude Code",
  "key": {"url": "https://downloads.claude.ai/keys/claude-code.asc",
          "fingerprints": ["31DDDE24DDFAB679F42D7BD2BAA929FF1A7ECACE"],
          "path": "/etc/apt/keyrings/claude-code.asc"},
  "source": {"path": "/etc/apt/sources.list.d/claude-code.list",
             "uris": "https://downloads.claude.ai/claude-code/apt/stable", "suites": "stable", "components": "main"},
  "packages": ["claude-code"],
  "debconf": [],
  "vendor_files": []
}
```

- `key.path` is in `/etc/apt/keyrings/`. End it in `.asc` when the key is armored, `.gpg` when it is binary. The
  recipe refuses a key whose format does not match its name.
- `source.path` is a `.list` (one `deb` line) or a `.sources` (deb822) file. Use the file name from the developer's
  docs, so a manual install from before is replaced, not doubled. `architectures` defaults to `amd64`, which keeps
  apt quiet about i386 on computers with Wine.
- A flat repository (DBeaver: `deb … https://dbeaver.io/debs/dbeaver-ce /`) has no `dists/`: write `suites` as
  `"/"` (or a path ending in `/`) and leave `components` out. Its signature is in `<uris>/InRelease` (with a path:
  `<uris>/<path>InRelease`), not in `dists/<suite>/InRelease`.
  Sublime HQ's is one too: `"suites": "apt/stable/"`.
- `"*"` is allowed as the whole suite or the whole components, for a server that names them so (Charm:
  `"suites": "*", "components": "*"`).
- Two apps from one repository (Sublime Text and Sublime Merge) name the same `source.path` and `key.path`. The state
  file of each records its source, and remove keeps the source and the key while another installed app still has it.
- The install checks that the key file holds exactly the pinned primary keys. It writes the key and the source, then
  runs `apt-get update` for this repository only and `apt-get install --no-remove`. If that fails before the package
  is in, it takes the key and the source away again.
- `--no-remove` (vendor-deb too): a package that conflicts with something already on the computer stops the install
  instead of taking that away. Docker's `containerd.io` conflicts with Ubuntu's `containerd` and `runc`, for example.
  Say in the catalog text what the person has to remove first if that is likely.
- **Packages that write their own source** (Slack, Cursor, ChatGPT, TeamViewer, Beekeeper, Warp, VS Code): read the
  package's scripts first. Get the .deb (`apt-get download <pkg>` once the source is in, or the vendor's .deb URL),
  then run `dpkg-deb -e x.deb ctl && less ctl/postinst ctl/templates ctl/postrm`.
  - If a debconf question or a file in `/etc/default` turns that off, put it in `debconf`. Example: VS Code takes
    `"code code/add-microsoft-repo boolean false"`. The setting must be in place before install. Our own source then
    stays the only one.
  - List every file the scripts can write in `vendor_files`: the `.list`/`.sources` file, its key in
    `/usr/share/keyrings/` or `/etc/apt/trusted.gpg.d/`, and a cron job in `/etc/cron.daily/`. Before install, a
    vendor file that names the same repository is deleted. Any other file that names it stops the install, so we
    never change a source we did not write. After install, a vendor file that names the repository is deleted
    again. Remove deletes the vendor files too. A key goes only when no source names it any more.
- `purge_needs`: `{"<package>": "/usr/bin/<program>"}` for a package whose removal script fails without a program that a
  newer Ubuntu no longer has (Dropbox: `apt-key`). Where the program is missing, remove takes the package away as usual
  and then clears the rest without that script; put what the script would have deleted in `purge`. Only for a package
  that was seen to fail.
- Updates: apt. Leave the spec without a version, the App Center's apt updates show the row.

**Find and check the fingerprint.** Get the key from the URL in the developer's install docs. Read it in a throwaway
home, never your own keyring:

```sh
mkdir k && cd k && curl -fsSLo key.asc '<key url>'
gpg --homedir "$PWD" --show-keys --with-colons key.asc | awk -F: '$1=="pub"{p=1} $1=="fpr"&&p{print $10; p=0}'
```

The fingerprint must match the one in the developer's docs, if they print one. Then check that the repository is
signed with it:

```sh
gpg --homedir "$PWD" --dearmor -o key.gpg key.asc   # skip if it is binary already
curl -fsSLo InRelease '<uris>/dists/<suite>/InRelease'
gpgv --keyring ./key.gpg InRelease                  # must say "Good signature"
```

Write all primary fingerprints the file holds, in capitals. A key file with more or fewer primary keys than the spec
lists is refused.

## vendor-deb

```json
{
  "kind": "vendor-deb",
  "name": "LM Studio",
  "download": {
    "url": "https://lmstudio.ai/download/latest/linux/x64?format=deb",
    "hosts": ["lmstudio.ai", "installers.lmstudio.ai"],
    "version": {"from": "url", "pattern": "/LM-Studio-([0-9]+\\.[0-9]+\\.[0-9]+)-[0-9]+-x64\\.deb$"}
  },
  "package": "lm-studio"
}
```

- `download.url` is the developer's fixed "latest" address. `hosts` lists every host it may redirect to. The download
  is https only, redirects too, and must end on one of `hosts`.
- `download.version` is how the update check reads the newest version:
  - `{"from": "url", "pattern": …}`: from the address the URL redirects to (one regex group);
  - `{"from": "text", "url": …, "pattern": …}`: from a small text file on one of `hosts` (a JSON file works too:
    Kiro's `"currentRelease": *"([0-9.]+)"`). Then `download.url` and `sha256.url` may hold `{version}`, for a
    developer whose "latest" address is a file that names the version (Kiro, GitKraken).
  Leave `version` out when the package adds the developer's apt repository itself. apt then updates it, and it is
  also a `vendor_files` case. Some packages add it only later, from their daily cron job (Termius: `termius.list`,
  two keys in `/usr/share/keyrings/` and `/etc/default/termius-apt`, a day after install). Read the cron script and
  list what it writes, `.list` first, so remove takes them away too.
- Find the redirect with `curl -sSI '<url>' | grep -i '^location'`. Make the pattern match the part that compares
  well with the package's `Version` (the check compares it with the installed package's version, as dpkg does).
- Checks: `download.sha256: {"url": …}` when the developer publishes a checksum file (a line `<sha256>  <file name>`,
  or one sum alone), or a `feed` (see archive) when the app is an Electron app with an update feed (Msty Studio). In
  every case the recipe checks the .deb's own `Package` (must be `package`) and `Architecture` (`amd64` or `all`),
  and that the file came over https from `hosts`. Look for a checksum before you settle for that last check alone:
  try `<url>.sha256`, `SHA256SUMS` next to the file, `latest-linux.yml` (below), or the download page.
- `debconf` and `vendor_files` work as in vendor-apt.

## appimage

```json
{
  "kind": "appimage",
  "name": "AnythingLLM",
  "download": {
    "url": "https://cdn.anythingllm.com/latest/AnythingLLMDesktop.AppImage",
    "hosts": ["cdn.anythingllm.com"],
    "sha256": {"url": "https://cdn.anythingllm.com/latest/AnythingLLMDesktop.AppImage.sha256"},
    "version": {"from": "text", "url": "https://cdn.anythingllm.com/latest/version.txt", "pattern": "^([0-9]+\\.[0-9]+\\.[0-9]+)$"}
  },
  "file": "AnythingLLMDesktop.AppImage",
  "apparmor": true,
  "needs": ["libfuse2t64"],
  "launcher": {"name": "AnythingLLM", "icon": "anythingllm.png", "exec": "AnythingLLMDesktop.AppImage",
               "wm_class": "anythingllm-desktop"}
}
```

- The file goes to `/opt/caramos-apps/<id>/<file>`, root-owned, mode 0755. A newer one replaces it in one step.
- The recipe checks that the file is an ELF with the AppImage type-2 mark (and the sha256 when there is one).
- `needs: ["libfuse2t64"]`: CaramOS ships it, but keep it in the spec.
- `apparmor: true` for Electron and Chromium apps. Stock Ubuntu 24.04 blocks unprivileged user namespaces
  (`kernel.apparmor_restrict_unprivileged_userns = 1`), and then their sandbox stops with a SUID error. CaramOS 1.5.4
  has it at 0, so the VM does not show the problem; keep the profile so the app still starts if that changes. The
  recipe writes `/etc/apparmor.d/caramos-<id>` (`userns`, unconfined, for this one path) and loads it. Remove unloads
  and deletes it. Leave it out for apps that are not Electron or Chromium.
- `launcher.exec` must be `file`.
- `download` may also be `{"github": …}`, `{"page": …}` or `{"feed": …}` (see archive). Chatbox and ClickUp use
  `feed`.

## archive

```json
{
  "kind": "archive",
  "name": "Zed",
  "download": {"github": {"repo": "zed-industries/zed", "asset": "zed-linux-x86_64.tar.gz",
                          "tag": "^v([0-9]+\\.[0-9]+\\.[0-9]+)$"}},
  "check": "zed.app/libexec/zed-editor",
  "commands": {"zed": "zed.app/bin/zed"},
  "env": {"ZED_UPDATE_EXPLANATION": "The CaramOS App Center updates Zed: open App Center, Updates."},
  "launcher": {"name": "Zed", "icon": "zed.png", "exec": "zed.app/bin/zed", "args": "%U",
               "categories": ["Development", "IDE"], "wm_class": "dev.zed.Zed"}
}
```

- Unpacked into `/opt/caramos-apps/<id>/`. `check` is a file that must be in it (relative path). An update unpacks
  beside it and swaps the folders.
- The archive goes through tarfile's `data` filter (or a zip check). Files outside the folder, absolute paths, links
  that leave it, device files and setuid bits are refused.
- `{"github": {repo, asset, tag}}`: the repository's latest release (GitHub leaves out pre-releases). `tag` is a regex
  with one group, the version. Only tags that match are taken, so `v1.2.3-pre` is skipped. `asset` is the file name,
  and may hold `{version}`. GitHub gives each asset's sha256 (`digest`), and the recipe checks it. Use github whenever
  the developer's own install script downloads from GitHub releases.
- A plain `url` download works as in vendor-deb (`hosts`, `sha256`, `version`).
- `{"page": {url, file, version, sha256 | sha512}, "hosts": […]}`: a page of the developer names the newest file and
  its checksum, and the file's address holds a build number no rule can guess. `file` is a regex whose group is the
  file's https address; `version` one whose group is the version in that address; `sha256` (or `sha512`) one whose
  group is the checksum on the page, and `{file}` in it stands for the file's name, so the sum is the one in that
  file's row. The page may be HTML or JSON (up to 2 MB), and every address must be on `hosts`. Examples: Android
  Studio (developer.android.com/studio: the link and the sha256 column), the Antigravity IDE (the JSON its own updater
  reads, with `sha256hash`), the Antigravity CLI (the manifest Google's install.sh reads, with `sha512`). Read the
  install script, if there is one: the page it downloads from is the one to use.
- `{"feed": {url, file}, "hosts": […]}`: an Electron app's update feed, the `latest-linux.yml` its own updater reads
  (electron-builder's format). It gives the `version`, and per file an address (usually relative to the feed) and a
  `sha512` in base64:

  ```yaml
  version: 1.25.0
  files:
    - url: Chatbox-1.25.0-x86_64.AppImage
      sha512: 5Xxuwlwc2gZHft8RGjwFwT14N8lyuQcCczQrpaZdcvKT1kVn59tJ8LDmRTcrQv2CEbjRAgASiGp8SVBPY4tMsw==
      size: 199532659
  ```

  `file` is a regex the whole file name must match. ClickUp's names hold a build number:
  `"file": "desktop-[0-9.]+-build-[a-z0-9]+-x86_64\\.AppImage"`. Exactly one file of the feed must match, the
  version must be plain (`1.25.0`, not `1.26.0-beta.1`), and the file's address must be on `hosts`. The recipe
  downloads that file and checks its sha512. Works for appimage, vendor-deb and archive. Examples: Chatbox, ClickUp
  (AppImage), Msty Studio (.deb).
  To find the feed, read `resources/app-update.yml` in the app: in an AppImage,
  `unsquashfs -o <offset> -d x app.AppImage resources/app-update.yml` (the offset is where the ELF part ends); in a
  .deb, `dpkg-deb -x`. A `generic` provider names the folder, and the feed is `<url>/latest-linux.yml`. Some apps set
  the address in their code instead (Msty Studio's `/app/latest/v3/linux`): search `app.asar` for `setFeedURL`.
  Before you rely on it, download the file and compare: `sha512sum <file> | cut -d' ' -f1 | xxd -r -p | base64 -w0`
  must print the feed's `sha512`.
- `executable`: files of the archive to make executable (mode 0755), for an archive that does not keep the bit.
  Stability Matrix's zip holds `StabilityMatrix.AppImage` as 0644 (its install steps say `chmod +x`). Each must be a
  plain file of the archive, not a link. An AppImage in an archive still needs FUSE: Stability Matrix's newer ones use
  FUSE 3 (`"needs": ["fuse3"]`), older ones `libfuse2t64`. Test the first start too: Stability Matrix wants its data
  next to the app (Portable Mode, which fails in `/opt`) and writes its own menu entry to
  `~/.local/share/applications` every time it starts. Its catalog `warning` tells the user both before the install.
- `commands`: links in `/usr/local/bin` (`name: path inside the folder`). With `env`, they are small wrapper scripts
  instead. A command file that is not the App Center's stops the install.
- `.tar.zst` archives (Ollama's) are decompressed by `zstd` (put it in `needs`) and read by tarfile as a stream, with
  the same limits and the same `data` filter.
- `service` (archive or cli): a system service the app runs, as the developer's manual install sets it up (Ollama:
  docs.ollama.com/linux). `{"name": "ollama", "description": "Ollama Service", "exec": "bin/ollama", "args": "serve",
  "user": "ollama", "home": "/usr/share/ollama"}`: the user is made with `useradd -r -s /bin/false -U -m -d <home>`
  when missing, the unit `/etc/systemd/system/<name>.service` runs `exec` from the app's folder as that user (After
  network-online.target, Restart=always, WantedBy multi-user.target), and install enables and restarts it, so an update
  restarts the service. Remove stops and deletes the unit; when the App Center made the user, it deletes the user, the
  group and the home (the developer's uninstall steps do the same; say so in `remove_note`, since the home holds the
  downloads). A unit that is not the App Center's, or a home without its user, stops the install. `home` is a folder
  right in `/usr/share/` or `/var/lib/`.
- `env`: variables for the app, set in the menu entry and the command wrappers. Use it to switch off the app's own
  updater, which cannot write to `/opt` anyway (Zed: `ZED_UPDATE_EXPLANATION`). Find the variable or setting in the
  developer's docs or source code. Then say in the catalog text that the App Center updates it. Some apps have no
  documented switch (Postman, Stability Matrix): their updater then fails or offers an update it cannot install. Do not
  use an undocumented trick; say it in the catalog's cons and that the App Center's Updates page updates the app.
- `apparmor: true` for an Electron app in an archive (Postman), as for an AppImage. The profile covers every program
  in the folder (`/opt/caramos-apps/<id>/**`), since the launcher starts another binary that makes the sandbox.

## cli

```json
{
  "kind": "cli",
  "name": "Codex CLI",
  "download": {"github": {"repo": "openai/codex", "asset": "codex-package-x86_64-unknown-linux-musl.tar.gz",
                          "tag": "^rust-v([0-9]+\\.[0-9]+\\.[0-9]+)$"}},
  "check": "bin/codex",
  "commands": {"codex": "bin/codex"},
  "files": [{"path": "/etc/codex/config.toml", "content": "check_for_update_on_startup = false\n"}],
  "launcher": {"name": "Codex CLI", "icon": "codex.png", "exec": "bin/codex", "terminal": true}
}
```

- Same as archive, plus `launcher.terminal` must be `true`. The menu entry runs `x-terminal-emulator -e <program>`,
  which opens GNOME Terminal on Cinnamon and Xfce Terminal on Xfce.
- Or an npm package instead of `download`: `"npm": {"package": "@scope/name", "node": 18, "scripts": false}`. The
  recipe installs Ubuntu's `nodejs` and `npm`, checks that `node --version` is at least `node`, and runs
  `npm install --global --prefix /opt/caramos-apps/<id> --ignore-scripts <package>@<latest>`. Noble has Node 18: if
  the package's `engines.node` asks for more (`npm view <package> engines`), use its binary release instead. Cline
  ships its program as a compiled binary in an npm package per platform (`@cline/cli-linux-x64`), with a small Node
  wrapper: npm 18 only fetches it, and `commands` points at the binary, so Node's version does not matter.
  `scripts: true` only when the package cannot work without its install script, and after reading that script, since
  it runs as root.
- Many CLIs update themselves into the home folder. Install the developer's system-wide build, turn its updater off
  (a setting in `/etc` through `files`, or `env`), and let the App Center update it. If a vendor apt repository
  exists (Claude Code), use vendor-apt with a terminal `launcher` instead.

## vendor-flatpak

```json
{
  "kind": "vendor-flatpak",
  "name": "Notion",
  "flatpakref": "https://app.linux-packages.notion.com/notion.flatpakref",
  "hosts": ["app.linux-packages.notion.com"],
  "fingerprints": ["7B67273DAE0520508D6B8B0E1BF8637650053829"],
  "app": "com.notion.app.desktop.notion",
  "remote": "notion"
}
```

- The recipe reads the developer's `.flatpakref` and checks it. `Name` must be `app`, `Branch` must be `branch`
  (default `stable`), it must be an app, `Url` must be on `hosts`, and its `GPGKey` must hold exactly `fingerprints`.
  Then it adds the system remote `remote` with that key and runs
  `flatpak install --system <remote> <app>//<branch>`. Runtimes come from Flathub.
- Remove uninstalls the app. It deletes the remote unless something else installed comes from it.
- Find the fingerprint:
  `grep '^GPGKey=' x.flatpakref | cut -d= -f2- | base64 -d > key.gpg`, then the `gpg --show-keys` line above.
- Updates come with the other system Flatpaks (`flatpak update`), on the App Center's Updates page.
- Catalog: `"detect": {"flatpak": "<app>"}`. If Flathub has the same id, also `"flathub": "<app>"`.

## The catalog entry

Copy a pilot's entry and change everything. Write the Vietnamese texts first: spoken, plain, no marketing words, no
emoji. Then write the English ones.

- `source`: the kind's label from the table above. The tests check that they match.
- `detect`, per kind:
  - vendor-apt, vendor-deb: `{"deb": "<package>"}`;
  - appimage: `{"appimage": "/opt/caramos-apps/<id>/<file>"}`;
  - archive, cli: `{"file": "/opt/caramos-apps/<id>/<check>"}`;
  - vendor-flatpak: `{"flatpak": "<app id>"}`.
- `flathub`: the Flathub id of the same app, when Flathub has one. Check it with
  `curl -s -o /dev/null -w '%{http_code}' https://flathub.org/api/v2/appstream/<id>`, which gives 200 when it exists.
  The app's page then lists both sources under "Nguồn cài", ours first when it is the developer's, and lets the user
  pick (owner 14/12, `sources.py`); search keeps one row for the app, with "2 nguồn", and the site's page for the
  Flathub id opens ours. Add `archive_packages` for an Ubuntu archive package of the same app that must never be
  installed next to ours (it clashes, like Ubuntu's Veyon or docker.io); add `ubuntu` instead for one that is a fair
  choice (GIMP's `["gimp"]`).
- Which source the catalog installs, for an app that is both in Ubuntu's archive and on Flathub (owner 14/12): Ubuntu's
  only when its major.minor version is Flathub's (VLC 3.0 and 3.0), otherwise Flathub (Inkscape: Ubuntu 1.2, Flathub
  1.4). The page recommends by the same rule, so the catalog must agree with it: put both versions in
  `tests/data/source_facts.json` (`apt-cache madison <package>` on Ubuntu 24.04, and Flathub's
  `https://flathub.org/api/v2/appstream/<id>` and `/verification/<id>/status`); `tests/test_source_rule.py` fails
  when the catalog installs the other one. When there is a good reason to keep the catalog's way anyway (Klavaro: an
  unverified Flathub build that brings a 280 MB runtime for a 3 MB app; the school lab apps, whose Flathub builds bring a
  1–2 GB runtime to weak lab computers on slow networks), say it in `keep_source` (`{vi, en}`); the page then
  recommends the catalog's way too, and lists Flathub second.
- Installed and Updates show one row per catalog app, whichever source its copy came from, with the source named
  (`Entry.catalog_sources`, classify.py).
- `needs_apt`: what a recipe installs from the computer's own software sources (`["ttf-mscorefonts-installer"]`,
  `["veyon-service>=4.11"]`). When apt does not have it there, the app has no Install button and its page says why
  (`availability.py`), before any password. The packages of an `apt` entry count without being named.
  apt is asked on releases newer than noble only: every app of the catalog has to install on noble.
- `only_ubuntu`: the one Ubuntu release (`"noble"`) an app is shown on (Veyon 4.7).
- `community: true` (and no `source`) when the build is not the developer's. It also needs a `warning` that says who
  packages it and that the developer does not support it. The page then shows "Bản cộng đồng, không phải của hãng".
- `size_mb`: the installed size. For a .deb, use `Installed-Size` / 1024. For an AppImage, use the file size. For an
  archive, use the unpacked size. Measure it in the VM if unsure. A text that says the installed size writes `{size}`
  ("Cài xong chiếm khoảng {size}", "Takes about {size} once installed"): the App Center puts in size_mb as the page
  says it, so the page and the text never differ (tests/test_catalog_words.py).
- Plain words in `pros`, `cons` and `warning`: never "gói" for a software package ("bản cài", "bản chính hãng", or
  just the app); "gói" only for a plan (gói miễn phí, gói Pro).
- `licence`: `{class: free|freeware|commercial|unknown, note: {vi, en}}`. Mention a paid plan the app needs.
- `remove_note`: where each user's data stays (the app's folders in the home folder).
- Facts only from the developer's pages or the research table. Write "chưa rõ" rather than guess.

## Tests

- `tests/test_recipe_kinds.py`: add the id to the list in `test_the_shipped_specs_load_and_match_the_catalog`, and
  the Flathub id to `test_the_flathub_copies_are_the_vendors_apps`. Add a test only for something new in the spec
  (a field no pilot uses, a vendor file).
- `tests/test_app_center_catalog.py`: add the id to the recipe set in
  `test_loads_with_every_recipe_present_and_executable`. Update the step tuple if a test lists that step.
- Run the suite, and `make pot` if you changed UI text:
  `/home/dungleviet/caramos-dev/dc-harness/env-run.sh bash -c 'cd <clone> && PYTHONPATH=usr/lib/python3/dist-packages:tests python3 -m unittest discover -s tests'`

## VM check, per app, on both editions

Build the .deb with `env-run.sh make build`, then push it with `pushdeb.sh`. Take the VM lock and snapshot first.

1. Install from the App Center (Gợi ý → the step, or search). Watch the progress bar finish.
2. The app page shows the right "Nguồn cài". Search for the app: one row, ours, with "2 nguồn" when it has a
   Flathub copy; the page lists the Flathub copy under ours.
3. Open it from the menu and take a screenshot. A CLI opens a terminal window running it.
4. Update (kinds that download a file): set `version` in `/var/lib/caramos-app-center/recipes/<id>.json` to an
   older one, open Cập nhật. The app has a row; its button installs the newest again and the row goes. For
   vendor-deb, install an older .deb of the app with `dpkg -i` instead. apt and Flatpak apps update as before.
5. Check `apt-get update` (no warnings, no duplicate sources).
6. Remove it from the App Center. Then check that nothing is left:
   - `dpkg -l <package>`;
   - `ls /etc/apt/sources.list.d /etc/apt/keyrings /usr/share/keyrings`;
   - `ls /opt/caramos-apps /usr/local/bin /usr/share/applications/caramos-<id>.desktop /etc/apparmor.d/caramos-<id>`;
   - `ls /var/lib/caramos-app-center/recipes`;
   - `flatpak remotes --system`;
   - the menu.
7. Revert the snapshot.

To run a recipe as the helper does, without the window:
`sudo /usr/lib/caramos-app-center/caramos-app-center-helper recipe-reinstall <id>` (or `install <id>` /
`remove <id>`), in a script run by `vm154.sh run`.
