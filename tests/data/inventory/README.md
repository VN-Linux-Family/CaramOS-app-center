# Inventory fixtures

Real output from fresh CaramOS 1.5.4 installs, read by the tests of the installed-apps inventory.

- `cinnamon/`: the 1.5.4 Cinnamon ISO, installed fresh (Vietnamese session).
- `xfce/`: the 1.5.4 Xfce ISO, installed fresh (English session).
- `old-install/history.log`: the whole apt history of a 1.0.11 install that went through every CaramOS update up to 1.5.3.1.
- `../api/`: answers of the VNLF apps site API (`apps-api.vietnamlinuxfamily.net`, GET only) and of the GitHub releases API for the Zalo fork, trimmed. Names of the people who submitted apps were replaced.

How they were made, on 2026-12-05:

1. On each fresh install, `STATS=no` was set and the CaramOS timers were stopped.
2. nginx and git were installed with apt. Zalo and ONLYOFFICE were installed through the App Center's helper, as the picker installs them.
3. `tools/capture-inventory.sh OUT_DIR` ran as the normal account, without sudo, and the folder was copied back.

openssh-server, qemu-guest-agent and ssh-import-id come from the test machine's setup. They show up as installed by the user, as on any machine where someone installed them.

The account name is replaced by `user` and the host name by `caramos` in every file.

## What the captures settled

- `/var/log/installer/initial-status.gz`, `/var/log/apt/history.log` and `/var/log/dpkg.log` are mode 644, so the inventory reads them without root.
- The first account is in the `adm` group, so it reads the journal (`journalctl -u <unit>`) without root. Accounts created later are not in `adm` and need "Xem bằng quyền quản trị".
- `systemctl show '*.service' '*.timer' -p ...` accepts the globs, but lists loaded units only: 83 system and 25 user units on Cinnamon, 78 and 26 on Xfce. Installed units that are not loaded come from `systemctl list-unit-files`.
- `apt-mark showmanual` lists 1,886 of 1,980 packages on Cinnamon and 1,848 of 1,950 on Xfce. It cannot tell what the user installed.
- With `LC_NUMERIC=C` and `LC_TIME=C`, `flatpak list` prints sizes like `1.1 GB`, and `flatpak history` prints times like `Dec  5 14:57:04`, with no year. On a Vietnamese session the same commands print `1,1 GB` and `Thg 12  5 14:57:04`, so the inventory runs flatpak with C numbers and times.
- `history.log` starts with the apt runs of the ISO build (2026-12-03). Those runs have no `Requested-By:` line; the packages they installed are in `initial-status.gz`.

## How CaramOS updates show in history.log (`UPDATE_SIGNATURE`)

The apt runs of the CaramOS update service (caramos-ota) have no `Requested-By:` line, because a system service runs them, not a person through sudo. Their `Commandline:` contains `install --yes`:

- `apt-get install --yes -- caramos-ota` (the update service updating itself)
- `apt-get install --yes -- systemd-zram-generator` (a migration, older format)
- `apt-get -o Dpkg::Options::=--force-confdef -o Dpkg::Options::=--force-confold -o DPkg::Lock::Timeout=120 install --yes --no-install-recommends -- xclip` (a migration, current format: `context.apt_install`)
- `apt-get install --yes -- /tmp/caramos-app-center-…/caramos-app-center_0.7.0_all.deb` (the daily App Center update)

The App Center's own helper runs `apt-get … -o APT::Status-Fd=1 … -y install …`, with `-y` rather than `--yes`, and also has no `Requested-By:` line. Installs a person makes with sudo have `Requested-By: user (1000)`.

So a run counts as a CaramOS update when it has no `Requested-By:` line, its `Commandline:` contains `install --yes`, and it does not contain `APT::Status-Fd`.
