# Inventory fixtures

Real output from fresh CaramOS 1.5.4 installs, read by the tests of the installed-apps inventory.

- `cinnamon/`: the 1.5.4 Cinnamon ISO, installed fresh (Vietnamese session).
- `xfce/`: the 1.5.4 Xfce ISO, installed fresh (English session).
- `old-install/history.log`: the whole apt history of a 1.0.11 install that went through every CaramOS update up to 1.5.3.1.
- `../api/`: answers of the VNLF apps site API (`apps-api.vietnamlinuxfamily.net`, GET only) and of the GitHub releases API for the Zalo fork, trimmed. Names of the people who submitted apps were replaced. The `install_command` key was removed from every file there (at any depth), because the App Center must never read, store, show or run it. `featured.json` is empty because the apps site featured no apps on 2026-12-05. `homepage.json` (`GET /api/apps/homepage`) is what the App Center falls back to: its `editors_picks`, then `popular`.

How they were made, on 2026-12-05:

1. On each fresh install, `STATS=no` was set and the CaramOS timers were stopped.
2. nginx and git were installed through sudo, with `apt-get install -y -q nginx git` (`cinnamon/history.log`, around line 120; sudo itself is not part of the recorded `Commandline:`). Zalo and ONLYOFFICE were installed through the App Center's helper, as the picker installs them.
3. `tools/capture-inventory.sh OUT_DIR` ran as the normal account, without sudo, and the folder was copied back.

openssh-server, qemu-guest-agent and ssh-import-id come from the test machine's setup. They show up as installed by the user, as on any machine where someone installed them.

The account name is replaced by `user` and the host name by `caramos` in every file.

## What the captures settled

- `/var/log/installer/initial-status.gz`, `/var/log/apt/history.log` and `/var/log/dpkg.log` are mode 644, so the inventory reads them without root.
- The first account is in the `adm` group, so it reads the journal (`journalctl -u <unit>`) without root. Accounts created later are not in `adm` and need "Xem bằng quyền quản trị".
- `systemctl show '*.service' '*.timer' -p ...` accepts the globs, but lists loaded units only: 83 system and 25 user units on Cinnamon, 78 and 26 on Xfce. Installed units that are not loaded come from `systemctl list-unit-files`.
- `apt-mark showmanual` lists 1,886 of 1,980 packages on Cinnamon and 1,848 of 1,950 on Xfce. It cannot tell what the user installed.
- With `LC_NUMERIC=C` and `LC_TIME=C`, `flatpak list` prints sizes like `1.1 GB`, and `flatpak history` prints times like `Dec  5 15:00:55`, with no year. The spaces are not all plain. In sizes, the space between number and unit is U+00A0 NO-BREAK SPACE. In history lines, the day is padded as "Dec", U+0020, U+2007 FIGURE SPACE, "5 15:00:55". Parsers must handle these characters. On a Vietnamese session the same commands print `1,1 GB` and `Thg 12  5 14:57:04`, so the inventory runs flatpak with C numbers and times.
- `history.log` starts with the apt runs of the ISO build (2026-12-03). Those runs have no `Requested-By:` line; the packages they installed are in `initial-status.gz`.

## How CaramOS updates show in history.log (`UPDATE_SIGNATURE`)

The apt runs of the CaramOS update service (caramos-ota) have no `Requested-By:` line, because a system service runs them, not a person through sudo. Their `Commandline:` contains `install --yes`:

- `apt-get install --yes -- caramos-ota` (the update service updating itself)
- `apt-get install --yes -- systemd-zram-generator` (a migration, older format)
- `apt-get -o Dpkg::Options::=--force-confdef -o Dpkg::Options::=--force-confold -o DPkg::Lock::Timeout=120 install --yes --no-install-recommends -- xclip` (a migration, current format: `context.apt_install`)
- `apt-get install --yes -- /tmp/caramos-app-center-…/caramos-app-center_0.7.0_all.deb` (the daily App Center update)

The captures contain no apt run of the App Center's helper, because the App Center installed Zalo as an AppImage and ONLYOFFICE as a Flatpak. What follows about the helper is read from its code, not from a capture. The helper (`caramos_app_center/helper.py`, `_apt_packages`) runs `apt-get -o DPkg::Lock::Timeout=600 -o APT::Status-Fd=1 -o Dpkg::Options::=--force-confdef -o Dpkg::Options::=--force-confold -y …`, with `-y` rather than `--yes`. Its environment holds only PATH, LANG, HOME and DEBIAN_FRONTEND. apt writes a `Requested-By:` line only when it finds `SUDO_UID` or `PKEXEC_UID` in its environment, so helper runs should have no `Requested-By:` line, even though pkexec started the helper.

The four caramos-ota examples above are from the captures (the old install's history). Installs a person makes with sudo have `Requested-By: user (1000)`. The setup run for nginx and git has `Requested-By: user (1000)`, like any install a person makes with sudo, so it does not match the rule and counts as installed by the user.

So a run counts as a CaramOS update when it has no `Requested-By:` line, its `Commandline:` contains `install --yes`, and it does not contain `APT::Status-Fd`.

Helper runs are excluded by `APT::Status-Fd` whether or not they have a `Requested-By:` line.

## Apps that leave no package trace

Zalo is the unowned-launcher case. The App Center's `zalo-full` recipe installs `/usr/local/bin/Zalo.AppImage` and the launcher `/usr/share/applications/zalo.desktop`. No package owns either file. So Zalo appears in `launchers/` only. It is not in `dpkg-query.txt`, `owners.txt` or `program-files.txt`, and no apt or dpkg run installed it. ONLYOFFICE is a system Flatpak, so it is in `flatpak-apps.txt`.

`cinnamon/scan.json` is the scan child's output over `cinnamon/` (fixed time, no RAM); `make run` shows it. `make scan-fixture` regenerates it.

The package origins in `cinnamon/scan.json` are an approximation (a fixture has no apt cache): `caramos-app-center` is `local` (installed from the GitHub .deb), `caramos-ota` and packages with `caramos` in their version are `caramos-repo`, everything else is `distro`.

The updates in `cinnamon/scan.json` are fake. A fixture has no apt cache, so `tests/inventory_fixture.py` (`FAKE_OFFERS`) gives firefox, nginx-common, libc6 and libcurl4t64 a newer version and a download size that no repository offers, and `make scan-fixture` runs the scan with `--updates local` over them, so `make run` shows the Updates page. The recent-updates list is real: it is read from `cinnamon/history.log` with the scan's fixed time as "now".
