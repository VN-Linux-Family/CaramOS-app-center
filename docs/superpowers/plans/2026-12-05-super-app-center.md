# Super App Center (App Center 1.0) Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Turn App Center 0.7.3 into App Center 1.0. It gets a sidebar with four sections: Gợi ý, Tìm ứng dụng, Đã cài, Cập nhật. Behind them sit an inventory of everything installed, safe removal, service and autostart control, updates with history, and app-list export and import, all as the approved design describes.

**Architecture:**
- Read-only scanning runs as the user, in a short-lived child process (`python3 -m caramos_app_center.inventory`) that prints JSON and exits.
- Pure-Python modules with no GTK parse each source (dpkg, apt history, launchers, autostart, systemd, Flatpak, /proc) and classify packages into entries, so CI tests them with fixtures.
- Every change to the machine goes through the existing pkexec helper. It gains package, Flathub, recipe, service and refresh verbs, and enforces the lock list itself.
- The window becomes an `Adw.NavigationSplitView`. The picker and its flows (links, .exe page, first run) move into the first section unchanged.

**Tech Stack:** Python 3.12, GTK 4 + libadwaita 1.5 (PyGObject), python3-apt (`apt_pkg`), flatpak CLI, systemctl, journalctl, pkexec/polkit, unittest, debhelper.

**Spec:** `docs/superpowers/specs/2026-12-05-super-app-center-design.md` (approved by the owner 2026-12-05). Read it before any task.

## Tóm tắt (tiếng Việt)

Kế hoạch có 23 việc, làm theo thứ tự trong một lần phát hành.

1. Lấy dữ liệu thật từ máy ảo cài mới làm dữ liệu mẫu.
2. Các phần đọc máy, chưa có giao diện: gói, launcher, tự mở, dịch vụ, Flatpak, khóa an toàn, phân loại, RAM.
3. Tiến trình quét chạy riêng.
4. Bản mới và lịch sử.
5. Lệnh mới của helper.
6. API trang ứng dụng.
7. Xuất, nhập danh sách.
8. Phần giao diện: khung cửa sổ, Tìm ứng dụng, Đã cài, trang chi tiết, Cập nhật, Cài giống máy này.
9. Bản dịch và đóng gói.
10. Thử trên máy ảo cả hai bản, ảnh chụp, PR, và hỏi anh trước khi gắn tag 1.0.0.

Mỗi việc có test riêng. Không sửa caramos-ota.

Vài chỗ mình tự quyết khi viết kế hoạch, anh xem giúp:

- Dịch vụ bị khóa (mạng, màn hình đăng nhập…) chỉ cho bấm Chạy khi nó đã dừng. Không cho Dừng, Khởi động lại hay tắt chạy cùng máy. Khởi động lại lightdm sẽ đăng xuất người dùng.
- "Cập nhật tất cả" và "Cài theo danh sách" chạy trong một lần gọi helper, để chỉ hỏi mật khẩu một lần. Polkit chỉ giữ mật khẩu khoảng 5 phút, việc dài hơn sẽ bị hỏi lại.
- Dòng CaramOS ở mục Cập nhật chỉ hiện khi caramos-ota có bản mới. App Center không tự cập nhật caramos-ota, việc đó để Trung tâm cập nhật làm.
- Gói nào cập nhật mà đòi gỡ thứ khác thì bị bỏ ra, các gói còn lại vẫn cập nhật.

## Global Constraints

Every task's requirements include these. Values are copied from the spec.

**Platform**
- GTK 4 + libadwaita 1.5 (Ubuntu 24.04), Python 3.12. Runs on both Cinnamon (`XDG_CURRENT_DESKTOP=X-Cinnamon`) and Xfce (`XFCE`).
- No new dependencies beyond packages every CaramOS has: `python3-apt`, `flatpak`, `gir1.2-flatpak-1.0`, `pkexec`.
- One root path only: `caramos-app-center-helper` through `pkexec` (`auth_admin_keep`). The UI never runs as root.
- Keep these unchanged:
  - the `--first-run` picker and `firstrun.closing_marks_done`;
  - picker memory (`picker_memory.py`);
  - `caramos-app://install/<Flathub id or catalog id>` links;
  - the `.exe`/`.msi` page.

**Words and look**
- English msgids, Vietnamese in `po/caramos-app-center/vi.po`, every new string translated. Use the spec's Vietnamese copy where it gives one.
- DESIGN.md:
  - accent `#2b6a44` (dark `#3a855a`); secondary buttons `.tinted`; the main one `suggested-action`;
  - section titles through `ui/common.section()` (orange mark);
  - weights 400/600 only; boxed lists; states as words, never chips;
  - no "·"-joined meta strings;
  - none of these words in UI text outside "Chi tiết": gói, PPA, systemd, unit, daemon, dependency, migration, repository.

**Apps site API**
- Never read, store, show or run the API's `install_command`.
- Base `https://apps-api.vietnamlinuxfamily.net`. Endpoints:
  - `GET /api/apps?q=&category=&featured=1&page=&limit=` (limit ≤ 50);
  - `GET /api/apps/<slug>`;
  - `GET /api/categories`.
- App page: `https://apps.vietnamlinuxfamily.net/app/<slug>`.
- User-Agent `CaramOS-App-Center/<version>`. Read only; nothing about the machine is sent.
- Cache in `~/.cache/caramos-app-center/`: API answers 1 h, icons 30 days, about 50 MB in all (oldest out first). Screenshots are never kept.

**Performance**
- Gợi ý opens as fast as in 0.7.3. The window keeps its default size of 1080 × 760.
- Each section is built the first time it is opened.
- The scan runs in a child process under `nice -n 10`, starting about 2 s after the window shows.
- Budgets: scan under 3 s (2 cores, HDD, about 2,000 packages); at most 30 MB more RAM than 0.7.3 with Đã cài open.
- The libraries list uses `Gtk.ListView`. No periodic scans.

**RAM**
- The user's processes: PSS from `/proc/<pid>/smaps_rollup`.
- Services: `memory.current` minus `file` in `memory.stat` of the unit's cgroup.
- Computed when Đã cài opens and on Làm mới only.

**Autostart, logs, updates**
- Autostart off: write `~/.config/autostart/<same file name>` with `Hidden=true` and `X-GNOME-Autostart-enabled=false`. Per user, no password.
- Logs: `journalctl -u <unit> -n 200 -o short-iso --no-pager`.
- "Kiểm tra lại": `apt-get update` (with password) only when the apt lists are older than 24 h.
- Zalo: check at most every 6 h per machine (GitHub API: 60 requests/h per IP).
- History covers the last 30 days. `/var/log/caramos-app-center/history.jsonl` is written by root and readable by all.
- Never upgrade kernels or graphics drivers from the App Center.

**Removal**
- Simulate first.
- Remove the orphans this removal creates, and only those.
- Refuse if any locked package would go.
- The helper simulates again and refuses on any difference.

**App lists**
- File name `danh-sach-ung-dung-<YYYY-MM-DD>.caramos-apps`.
- JSON keys exactly: `format` (`"caramos-apps"`), `version` (1), `exported`, `caramos`, `edition`, `catalog`, `flathub`, `apt`.
- Import takes at most 200 items.

**No caramos-ota changes**
- Packages CaramOS updates added are found from `history.log` and a hand-kept list in `classify.json`.
- They count as "Có sẵn trong CaramOS" and are not exported.
- They are removable, and the dialog says a later update may bring them back.

**Release and tests**
- App Center version 1.0.0. Ask the owner before tagging.
- Tests use `unittest`. CI has no GTK and maybe no python3-apt:
  - GTK tests skip without a display;
  - code using `apt_pkg` takes injectable readers.
- VM rules:
  - fresh latest-release VMs only; `STATS=no` before checks;
  - never install Steam or Spotify;
  - never POST to the apps API.
- Commits: one plain English sentence (this repo's style), ending with `Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>` only. No session links anywhere.

## Review Focus

1. **Machines without a readable `/var/log/installer/initial-status.gz` or apt history** (old installs, the live USB, accounts outside `adm`).
   - Expected: nothing breaks; origins read "Có trên máy"; unknown-origin packages are not exported.
   - Tests: Task 7 `test_unknown_baseline_says_on_this_machine`, Task 13 `test_export_skips_unknown_origin`.
2. **Removal simulation fails or prints nothing** (apt error, lock).
   - Expected: removal is refused (fail closed), never run blind.
   - Tests: Task 6 `test_plan_removal_fails_closed_when_simulation_empty`, Task 11 `test_remove_refused_when_simulation_fails`.
3. **Mint's Update Manager holds the dpkg lock during a job.**
   - Expected: wait up to 600 s with a visible waiting sentence, not a frozen bar.
   - Tests: Task 11 `test_every_apt_command_waits_for_the_lock`, Task 15 `test_job_reports_waiting_for_lock`.
4. **Broken or odd `.desktop` and autostart files** (bad UTF-8, no `Name`, `Type=Link`, duplicate ids, other desktops).
   - Expected: skipped or resolved; the list still builds.
   - Test: Task 4 `test_broken_files_are_skipped`.
5. **Slow or odd API answers on school networks** (late, out of order, missing fields).
   - Expected: an older answer never replaces a newer one; missing fields never crash.
   - Tests: Task 12 `test_missing_fields_are_tolerated`, Task 16 `test_older_response_is_ignored`.

---

## File Map

`$P` = `usr/lib/python3/dist-packages/caramos_app_center`, `$D` = `usr/share/caramos-app-center`.

| File | Responsibility |
|---|---|
| `$P/texts.py` | `fold`, Vietnamese/English sizes, counts, days, clock times |
| `$P/pkgdb.py` | dpkg status, extended states, baseline, apt history, file owners, package files |
| `$P/desktop_files.py` | launchers and autostart: parse, visibility, precedence, override writing |
| `$P/units.py` | systemd units: parse `systemctl show`, unit files, name rules, cgroup memory |
| `$P/flatpak_info.py` | `flatpak list`, `remote-ls --updates`, `history` parsing |
| `$P/protected.py` + `$D/protected.json` | lock rules shared by UI and helper; removal planning |
| `$P/model.py` | `Entry`, `Kind`, `Tab`, `Origin`, `UpdateInfo`, sections, dict round trip |
| `$P/classify.py` + `$D/classify.json` + `$D/explain.json` | sources → entries (grouping, tabs, sections, names, explanations, locks) |
| `$P/memory.py` | process table, PSS, process→entry assignment, service RAM |
| `$P/aptview.py` | `apt_pkg` reader: installed/candidate/origin/download size; apt list age |
| `$P/inventory.py` | collects sources, runs classify, child-process entry point, JSON both ways |
| `$P/zalo_release.py` | the Zalo fork's newest usable release (same asset rule as the recipe) |
| `$P/updates.py` | apt/Flatpak/Zalo updates, grouping, refresh rule |
| `$P/history.py` | history.jsonl read/write, recent-updates day groups, last update per entry |
| `$P/helper_actions.py` | new helper verbs: validation and command building (no root needed to test) |
| `$P/helper.py` | `parse_request`, new `Helper.run_*` methods, dispatch |
| `$P/apps_api.py` | VNLF apps API client, cache, catalog merge, icon download |
| `$P/applist.py` | `.caramos-apps` export/parse/import plan |
| `$P/rowmodel.py` | UI logic without GTK: row buttons, filters, sorts, sentences, dialogs |
| `$P/useractions.py` | non-root actions: autostart, user Flatpak, `systemctl --user`, journal, unit details, data size |
| `$P/ui/jobs.py` | `JobController`: one job at a time, steps, progress, waiting text |
| `$P/ui/inventory_store.py` | runs the scan child process, keeps the latest result, notifies views |
| `$P/ui/shell.py` | sidebar rows, update count, job bar, header menu |
| `$P/ui/window.py` | `MainWindow` on `Adw.NavigationSplitView`; old flow stack becomes section `suggest` |
| `$P/ui/search.py`, `$P/ui/site_detail.py` | Tìm ứng dụng list and API app page |
| `$P/ui/installed.py` | Đã cài: two tabs, sections, filter/sort/search, libraries page |
| `$P/ui/entry_detail.py`, `$P/ui/dialogs.py` | entry page, services, autostart, logs dialog, removal dialog |
| `$P/ui/updates.py` | Cập nhật page and system-updates page |
| `$P/ui/applist_page.py` | export dialog, import plan page, import progress |
| `$P/ui/store.py` | **deleted** (Tìm ứng dụng replaces it; `fold` moves to `texts.py`) |
| `usr/share/mime/packages/caramos-app-center.xml`, `usr/share/applications/caramos-app-center-app-list.desktop` | `.caramos-apps` double-click |
| `tests/data/inventory/{cinnamon,xfce}/`, `tests/data/api/` | fixtures |

Test command used below:
`UT='PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=usr/lib/python3/dist-packages python3 -m unittest discover -s tests -v -p'`, then `$UT 'test_x.py'`. The full suite runs with `make test`.

---

### Task 1: Fixtures from real machines [coordinator: needs the VM tooling]

**Files:**
- Create: `tools/capture-inventory.sh`. It runs on a VM as the normal user, with no sudo, and writes a directory.
- Create: `tests/data/inventory/cinnamon/`, `tests/data/inventory/xfce/`, `tests/data/inventory/old-install/`.
- Create: `tests/data/api/`.

**Interfaces:**
- Produces fixture files with these exact names, read by the tests of Tasks 3–13:
  - `dpkg-query.txt` (format `pkgdb.DPKG_FORMAT`)
  - `extended_states`
  - `initial-status.txt` (only `Package:`/`Status:`/blank lines)
  - `history.log`
  - `owners.txt` (`dpkg-query -S` of every launcher, autostart and unit path)
  - `systemctl-show.txt`, `systemctl-user-show.txt` (`systemctl [--user] show '*.service' '*.timer' -p <units.SHOW_PROPERTIES>`)
  - `unit-files.txt`, `unit-files-user.txt` (`list-unit-files --type=service,timer --no-legend --no-pager`)
  - `flatpak-apps.txt`, `flatpak-runtimes.txt` (`flatpak list --app|--runtime --columns=application,name,version,branch,installation,origin,size`)
  - `flatpak-history.txt` (`flatpak history --columns=time,change,application,branch,installation`)
  - `launchers/` (the visible `.desktop` files, as copies)
  - `autostart/` (`/etc/xdg/autostart` copies) and `autostart-user/`
  - `program-files.txt` (`<package>\t<path>` for packages not in the baseline)
  - `facts.txt`: `uname -r`, `XDG_CURRENT_DESKTOP`, the file modes of `initial-status.gz`, `history.log` and `dpkg.log`, whether `journalctl -u cron -n 1` works as this user, and the `apt-mark showmanual` count
  - `api/search-krita.json`, `api/detail-discord.json`, `api/categories.json`, `api/featured.json`, `api/zalo-releases.json` (GET only)

- [ ] **Step 1: Write `tools/capture-inventory.sh OUT_DIR`.** It runs the commands above and copies the files. It replaces the account name and host name with `user` and `caramos` in every output (`sed`). It never runs sudo.
- [ ] **Step 2: Capture from fresh VMs.**
  - Take a snapshot of `caram1.5.4`.
  - Install through the App Center: Zalo and ONLYOFFICE.
  - Install with apt in a VM script: `nginx` and `git`.
  - Capture into `cinnamon/`, then revert the snapshot.
  - Repeat on `caramxfce1.5.4` into `xfce/`.
  - Set `STATS=no` first. Follow the VM workflow notes (vm-dev scripts, no ssh one-liners).
- [ ] **Step 3: Capture `history.log` only from VM `caram1.0.11`** (a machine that went through many OTA updates) into `old-install/history.log`. Read only.
- [ ] **Step 4: Note what the facts decide, in `tests/data/inventory/README.md`.**
  - Is `initial-status.gz` readable without root?
  - Is the journal readable by the first account?
  - Does `systemctl show '*.service'` work with a glob?
  - What do the OTA's apt runs look like in `history.log` (their `Commandline:` line and whether there is a `Requested-By:` line)? Task 7 uses that as `UPDATE_SIGNATURE`.
- [ ] **Step 5: Check the fixtures for anything personal** (`grep -ri` for the VM account and host names, e-mail addresses, IPs). Then commit: `git commit -m "Inventory fixtures from fresh CaramOS 1.5.4 machines"`.

### Task 2: Text helpers

**Files:**
- Create: `$P/texts.py`
- Modify: `$P/ui/store.py` (use `texts.fold`; the file is deleted in Task 15)
- Test: `tests/test_texts.py`

**Interfaces:**
- Produces:
  - `fold(text: str) -> str`
  - `size_text(n_bytes: int, *, vi: bool | None = None) -> str`
  - `ram_text(n_bytes: int, *, vi: bool | None = None) -> str`
  - `count_text(n: int, *, vi: bool | None = None) -> str`
  - `day_text(day: date, today: date, *, vi: bool | None = None) -> str`
  - `clock_text(moment: datetime, now: datetime, *, vi: bool | None = None) -> str`
- `vi=None` means `i18n.prefers_vietnamese()`.

- [ ] **Step 1: Write the failing tests**

```python
class TextsTests(unittest.TestCase):
    def test_fold(self):
        self.assertEqual("trinh duyet duc", texts.fold("Trình duyệt Đức"))
    def test_sizes(self):
        MB, GB = 1024**2, 1024**3
        self.assertEqual("khoảng 210 MB", texts.size_text(210 * MB, vi=True))
        self.assertEqual("khoảng 1,3 GB", texts.size_text(int(1.3 * GB), vi=True))
        self.assertEqual("khoảng 12 GB", texts.size_text(12 * GB, vi=True))
        self.assertEqual("dưới 1 MB", texts.size_text(300 * 1024, vi=True))
        self.assertEqual("about 1.3 GB", texts.size_text(int(1.3 * GB), vi=False))
    def test_ram_and_counts(self):
        self.assertEqual("khoảng 420 MB RAM", texts.ram_text(420 * 1024**2, vi=True))
        self.assertEqual("1.009", texts.count_text(1009, vi=True))
        self.assertEqual("1,009", texts.count_text(1009, vi=False))
    def test_days(self):
        today = date(2026, 12, 5)
        self.assertEqual("Hôm nay", texts.day_text(today, today, vi=True))
        self.assertEqual("Hôm qua", texts.day_text(date(2026, 12, 4), today, vi=True))
        self.assertEqual("Thứ Năm, 3/12", texts.day_text(date(2026, 12, 3), today, vi=True))
        self.assertEqual("3/12/2025", texts.day_text(date(2025, 12, 3), today, vi=True))
        self.assertEqual("Thursday, December 3", texts.day_text(date(2026, 12, 3), today, vi=False))
    def test_clock(self):
        now = datetime(2026, 12, 5, 15, 0)
        self.assertEqual("9:12 hôm nay", texts.clock_text(datetime(2026, 12, 5, 9, 12), now, vi=True))
        self.assertEqual("9:12 hôm qua", texts.clock_text(datetime(2026, 12, 4, 9, 12), now, vi=True))
        self.assertEqual("9:12 ngày 3/12", texts.clock_text(datetime(2026, 12, 3, 9, 12), now, vi=True))
        self.assertEqual("9:12 today", texts.clock_text(datetime(2026, 12, 5, 9, 12), now, vi=False))
```

- [ ] **Step 2: Run them.** `$UT 'test_texts.py'`. Expected: FAIL (`No module named caramos_app_center.texts`).
- [ ] **Step 3: Implement `texts.py`.**
  - `fold` is `ui/store.py:_fold` moved here. `store.py` imports it.
  - Sizes use 1024-based MB/GB:
    - under 1 MB: "dưới 1 MB" / "under 1 MB";
    - MB: whole numbers;
    - GB: one decimal below 10 (Vietnamese decimal comma), whole numbers from 10.
  - Weekdays: Thứ Hai … Thứ Bảy, Chủ Nhật.
  - Another year shows the full date.
- [ ] **Step 4: Run.** `$UT 'test_texts.py'` → PASS. Then `make test` → all PASS.
- [ ] **Step 5: Commit.** `git commit -m "Text helpers for sizes, counts and days in Vietnamese and English"`

### Task 3: Package database readers

**Files:**
- Create: `$P/pkgdb.py`
- Test: `tests/test_pkgdb.py`

**Interfaces:**
- Consumes: `detect.Runner`, `detect._run`.
- Produces:
  - `Package(name: str, source: str, version: str, arch: str, installed_kib: int, essential: bool, priority: str, section: str, summary: str)`, a frozen dataclass.
  - `DPKG_FORMAT = "${Package}\t${source:Package}\t${Version}\t${Architecture}\t${Installed-Size}\t${Essential}\t${Priority}\t${Section}\t${db:Status-Status}\t${binary:Summary}\n"`
  - `parse_packages(output: str) -> dict[str, Package]`: installed only. Keyed by name; foreign-arch duplicates are keyed `name:arch`.
  - `read_packages(run: Runner = detect._run) -> dict[str, Package]`
  - `parse_extended_states(text: str) -> set[str]`: names with `Auto-Installed: 1`.
  - `BASELINE = Path("/var/log/installer/initial-status.gz")`; `read_baseline(path: Path = BASELINE) -> set[str] | None`: reads gz or plain text; `None` if missing or unreadable.
  - `AptEvent(start: datetime, commandline: str, requested_by: str, installed: tuple[tuple[str, str, bool], ...], upgraded: tuple[tuple[str, str, str], ...], removed: tuple[str, ...])`
  - `parse_apt_history(text: str) -> list[AptEvent]`
  - `read_apt_history(log_dir: Path = Path("/var/log/apt")) -> list[AptEvent]`: reads `history.log` and `history.log.N.gz`, oldest first; `[]` if unreadable.
  - `run_any(args: list[str]) -> str`: stdout whatever the exit code.
  - `parse_owners(output: str) -> dict[str, str]`
  - `owners(paths: Iterable[str], run: Runner = run_any) -> dict[str, str]`: chunks of 500 paths.
  - `package_files(name: str, arch: str, info_dir: Path = Path("/var/lib/dpkg/info")) -> list[str]`
  - `program_files(files: Iterable[str]) -> list[str]`: files directly under `/usr/bin/`, `/usr/sbin/`, `/bin/` or `/sbin/`.

- [ ] **Step 1: Write the failing tests**

```python
def test_parse_packages_keeps_installed_only(self):
    out = ("nginx\tnginx\t1.24.0-2ubuntu7\tamd64\t1200\t\toptional\thttpd\tinstalled\tsmall web server\n"
           "oldpkg\toldpkg\t1.0\tamd64\t10\t\toptional\tmisc\tconfig-files\told\n")
    pkgs = pkgdb.parse_packages(out)
    self.assertEqual({"nginx"}, set(pkgs)); self.assertEqual(1200, pkgs["nginx"].installed_kib)
def test_essential_and_priority(self):
    p = pkgdb.parse_packages("dpkg\tdpkg\t1.22\tamd64\t6000\tyes\trequired\tadmin\tinstalled\tDebian pkg\n")["dpkg"]
    self.assertTrue(p.essential); self.assertEqual("required", p.priority)
def test_extended_states(self):
    text = "Package: nginx-common\nArchitecture: amd64\nAuto-Installed: 1\n\nPackage: git\nArchitecture: amd64\nAuto-Installed: 0\n"
    self.assertEqual({"nginx-common"}, pkgdb.parse_extended_states(text))
def test_baseline_gz_and_missing(self):  # tmp dir: write gz with two installed + one deinstall stanza
    self.assertEqual({"a", "b"}, pkgdb.read_baseline(gz_path)); self.assertIsNone(pkgdb.read_baseline(tmp / "nope.gz"))
def test_apt_history(self):
    ev = pkgdb.parse_apt_history(HISTORY_SAMPLE)[0]
    self.assertEqual(datetime(2026, 12, 4, 10, 2, 11), ev.start)
    self.assertEqual("user (1000)", ev.requested_by)
    self.assertIn(("nginx-common", "1.24.0-2ubuntu7", True), ev.installed)
    self.assertIn(("firefox", "132.0+linuxmint1", "133.0+linuxmint1"), ev.upgraded)
def test_owners_skip_diversions_take_first(self):
    out = "diversion by dash from: /bin/sh\nlibreoffice-common, libreoffice-core: /usr/lib/x\n"
    self.assertEqual({"/usr/lib/x": "libreoffice-common"}, pkgdb.parse_owners(out))
def test_program_files(self):
    self.assertEqual(["/usr/bin/git"], pkgdb.program_files(["/usr/bin/git", "/usr/share/doc/git/README"]))
def test_cinnamon_fixture_reads(self):
    pkgs = pkgdb.parse_packages((FIX / "cinnamon/dpkg-query.txt").read_text())
    self.assertGreater(len(pkgs), 1500); self.assertIn("nginx", pkgs)
```

  `HISTORY_SAMPLE` holds one stanza:
  - `Start-Date: 2026-12-04  10:02:11`
  - `Commandline: apt install nginx`
  - `Requested-By: user (1000)`
  - `Install: nginx:amd64 (1.24.0-2ubuntu7), nginx-common:amd64 (1.24.0-2ubuntu7, automatic)`
  - `Upgrade: firefox:amd64 (132.0+linuxmint1, 133.0+linuxmint1)`
  - `End-Date: …`

- [ ] **Step 2: Run.** `$UT 'test_pkgdb.py'`. Expected: FAIL (no module).
- [ ] **Step 3: Implement `pkgdb.py`.** History items are parsed with `re.finditer(r"([^\s,()]+):(\S+) \(([^)]*)\)", line)`. The text in the parentheses is split on `", "`; the flag `automatic` is the last part.
- [ ] **Step 4: Run.** `$UT 'test_pkgdb.py'` → PASS.
- [ ] **Step 5: Commit.** `git commit -m "Read dpkg, apt history and file owners for the installed apps list"`

### Task 4: Launchers and autostart

**Files:**
- Create: `$P/desktop_files.py`
- Test: `tests/test_desktop_files.py`, with samples in `tests/data/desktop/` (8 small hand-written files)

**Interfaces:**
- Produces:
  - `Launcher(desktop_id, path, name, generic_name, comment, icon, categories: tuple[str, ...], exec: str, visible: bool, flatpak_id: str, appimage: str)`
  - `parse_desktop(text: str) -> dict[str, str]`: the `[Desktop Entry]` group only.
  - `localized_value(fields: dict[str, str], key: str, lang: str) -> str`: tries `key[vi_VN]`, then `key[vi]`, then `key`.
  - `desktop_names(environ: Mapping[str, str]) -> list[str]`
  - `shown_in(fields: dict[str, str], names: list[str]) -> bool`
  - `application_dirs(home: Path, environ: Mapping[str, str]) -> list[Path]`, in this order:
    1. `~/.local/share/applications`
    2. `~/.local/share/flatpak/exports/share/applications`
    3. `/var/lib/flatpak/exports/share/applications`
    4. `/usr/local/share/applications`
    5. `/usr/share/applications`
  - `scan_launchers(dirs: list[Path], names: list[str], lang: str) -> list[Launcher]`
  - `AutostartItem(file_name, name, comment, icon, exec, enabled: bool, system_path: str, user_path: str, ours: bool)`
  - `scan_autostart(system_dir: Path, user_dir: Path, names: list[str], lang: str) -> list[AutostartItem]`
  - `OVERRIDE_KEY = "X-CaramOS-App-Center-Override"`
  - `set_autostart(item: AutostartItem, enabled: bool, user_dir: Path) -> None`

- [ ] **Step 1: Write the failing tests**
  - `test_localized_name_prefers_vi`: `Name=Files` and `Name[vi]=Tệp` → `"Tệp"` with `lang="vi"`.
  - `test_only_show_in_and_not_show_in`: `OnlyShowIn=XFCE;` is hidden for `["X-Cinnamon"]` and shown for `["XFCE"]`; `NotShowIn=XFCE;` the other way round.
  - `test_user_launcher_overrides_system`: the same id in user and system dirs; the user's name wins; one launcher.
  - `test_nodisplay_and_tryexec_hide`: `NoDisplay=true` → `visible False`; `TryExec=/nonexistent/x` → `visible False`.
  - `test_hidden_user_file_deletes_launcher`: a user file with `Hidden=true` and the same id as a system launcher → no launcher with that id at all.
  - `test_broken_files_are_skipped` (Review Focus 4):
    - a file with bytes `b"\xff\xfe"`, one without `Name`, and one with `Type=Link` are skipped;
    - a good file in the same dir is still returned.
  - `test_flatpak_and_appimage`:
    - `X-Flatpak=org.kde.krita` → `flatpak_id == "org.kde.krita"`;
    - `Exec=/home/user/Apps/Foo.AppImage %U` → `appimage == "/home/user/Apps/Foo.AppImage"`.
  - `test_autostart_user_override_disables`: the system file is enabled; the user file of the same name has `Hidden=true` → `enabled False`.
  - `test_autostart_for_other_desktop_not_listed`.
  - `test_set_autostart_off_writes_both_keys_and_marker`: the written file contains `Hidden=true`, `X-GNOME-Autostart-enabled=false` and `X-CaramOS-App-Center-Override=true`, and keeps the system `Exec`.
  - `test_set_autostart_on_removes_only_our_override`:
    - our override → the file is deleted;
    - a user-made file without the marker → `Hidden=false` and `X-GNOME-Autostart-enabled=true` are written; the file stays.
- [ ] **Step 2: Run.** `$UT 'test_desktop_files.py'`. Expected: FAIL.
- [ ] **Step 3: Implement.**
  - Parse with a line reader: the first `[Desktop Entry]` group, `key=value`, `#` comments. `configparser` mangles localized keys, so it is not used.
  - The desktop id is the path relative to the applications dir, with `/` replaced by `-`.
  - Matching against `names` ignores case.
- [ ] **Step 4: Run.** `$UT 'test_desktop_files.py'` → PASS.
- [ ] **Step 5: Commit.** `git commit -m "Read launchers and autostart entries, and switch autostart per user"`

### Task 5: systemd units and Flatpak readers

**Files:**
- Create: `$P/units.py`, `$P/flatpak_info.py`
- Test: `tests/test_units.py`, `tests/test_flatpak_info.py`

**Interfaces:**
- `units.py`:
  - `UNIT_RE = re.compile(r"^[A-Za-z0-9:_.@\\][A-Za-z0-9:_.@\\-]{0,199}\.(service|timer)$")`
  - `is_valid_unit_name(name: str) -> bool`: also rejects `/` and `..`.
  - `Unit(name, scope: str, description, load, active, sub, file_state, fragment, result, since)`
  - `SHOW_PROPERTIES = ("Id", "Description", "LoadState", "ActiveState", "SubState", "UnitFileState", "FragmentPath", "Result", "ActiveEnterTimestamp")`
  - `parse_show(output: str, scope: str) -> list[Unit]`
  - `parse_unit_files(output: str) -> dict[str, str]`
  - `UNIT_DIRS = {"system": ("/etc/systemd/system", "/usr/lib/systemd/system", "/lib/systemd/system"), "user": ("/etc/systemd/user", "/usr/lib/systemd/user")}`
  - `read_units(scope: str, run: Runner) -> list[Unit]`: loaded units, plus installed but unloaded ones with `load="not-loaded"` and the fragment from `UNIT_DIRS`.
  - `visible_by_default(unit: Unit) -> bool`
  - `service_memory(unit: Unit, cgroup_root: Path = Path("/sys/fs/cgroup"), uid: int | None = None) -> int | None`
- `flatpak_info.py`:
  - `FlatpakRef(app_id, name, version, branch, installation, origin, size_bytes: int, kind: str)`
  - `LIST_COLUMNS = "application,name,version,branch,installation,origin,size"`
  - `parse_size(text: str) -> int`: SI units, as flatpak prints them.
  - `parse_list(output: str, kind: str) -> list[FlatpakRef]`
  - `read_flatpaks(run: Runner) -> list[FlatpakRef]`
  - `parse_updates(output: str) -> dict[str, str]`
  - `read_updates(run: Runner) -> dict[tuple[str, str], str]`: keys are `(installation, app_id)`; uses `flatpak remote-ls --updates --app --columns=application,version --system|--user`.
  - `FlatpakEvent(time: datetime, change: str, app_id: str, branch: str, installation: str)`
  - `parse_history(output: str) -> list[FlatpakEvent]`

- [ ] **Step 1: Write the failing tests**
  - `test_parse_show_blocks`: two `Id=...` blocks separated by a blank line → two units with `active`/`file_state`/`fragment` right.
  - `test_unit_files`: `"nginx.service enabled enabled\n"` → `{"nginx.service": "enabled"}`.
  - `test_visible_by_default`: active → True; enabled but inactive → True; failed → True; disabled and inactive → False.
  - `test_unit_names`:
    - accepted: `getty@tty1.service`, `dev-disk-by\x2duuid.timer`;
    - rejected: `-x.service`, `x.socket`, `../x.service`, `a b.service`, `""`.
  - `test_service_memory`: a tmp cgroup dir with `system.slice/nginx.service/memory.current` = `52428800` and `memory.stat` = `file 10485760` → `41943040`; a missing dir → `None`.
  - `test_cinnamon_fixture_units`: `parse_show` of `systemctl-show.txt` contains `cups.service` as active.
  - `test_parse_size`: `"294.5 MB"` → `294500000`; `"1.2 GB"` → `1200000000`; `"980.0 kB"` → `980000`.
  - `test_parse_list_and_runtimes`: from the fixture, ONLYOFFICE as `system`/`flathub`; runtimes have `kind="runtime"`.
  - `test_parse_updates`.
  - `test_parse_history`: from the fixture format.
- [ ] **Step 2: Run** both files. Expected: FAIL.
- [ ] **Step 3: Implement** both modules.
  - User-unit memory lives under `user.slice/user-<uid>.slice/user@<uid>.service/app.slice/<unit>`.
  - System-unit memory lives under `system.slice/<unit>`.
  - All commands get `--no-pager`.
- [ ] **Step 4: Run** → PASS.
- [ ] **Step 5: Commit.** `git commit -m "Read systemd units, Flatpak apps, updates and history"`

### Task 6: Lock list and removal planning

**Files:**
- Create: `$P/protected.py`, `$D/protected.json`
- Test: `tests/test_protected.py`

**Interfaces:**
- Consumes: `pkgdb.Package`, `pkgdb.run_any`.
- Produces:
  - `PROTECTED_FILE = DATA_DIR / "protected.json"`
  - `Lock(reason: str)`, where `reason` is one of `"essential"`, `"core"`, `"kernel"`, `"driver"`, `"session"`, `"caramos"`, `"service"`, `"autostart"`
  - `LockContext(running_kernel: str, newest_kernel: str, session_metas: tuple[str, ...])`
  - `class Protected`, with methods:
    - `package_lock(pkg: Package, ctx: LockContext) -> Lock | None`
    - `service_lock(unit: str) -> Lock | None`
    - `autostart_lock(file_name: str) -> Lock | None`
    - `update_center(name: str) -> bool`: packages the Update Center updates (the CaramOS row in Cập nhật)
    - `no_upgrade(name: str) -> bool`: True for kernels, graphics drivers and `update_center` names
    - `warning(name: str) -> str` (`"firewall"`, `"veyon"` or `""`)
    - `session_metas(desktop_names: list[str]) -> tuple[str, ...]`
  - `load_protected(path: Path = PROTECTED_FILE) -> Protected`; raises `ProtectedError` when malformed.
  - `newest_kernel(packages: dict[str, Package]) -> str`
  - `kernel_version_of(name: str) -> str` (`linux-image-6.14.0-37-generic` → `6.14.0-37-generic`)
  - `RemovalPlan(requested: tuple[str, ...], removed: tuple[str, ...], orphans: tuple[str, ...], locked: tuple[tuple[str, str], ...], error: str)`, with properties `ok` and `all_packages` (sorted union of `removed` and `orphans`)
  - `plan_removal(requested: list[str], packages: dict[str, Package], protected: Protected, ctx: LockContext, run: Runner = pkgdb.run_any) -> RemovalPlan`
  - `check_helper_removal(args: list[str], packages, protected, ctx, run=pkgdb.run_any) -> str`: returns `""`, `"locked"`, `"changed"` or `"simulation-failed"`.
- `protected.json` schema 1, with these keys:
  - `packages` (name → reason) and `package_patterns` (fnmatch → reason);
  - `services` and `service_patterns`;
  - `autostart` and `autostart_patterns`;
  - `session` (desktop name → metas);
  - `no_upgrade_patterns`;
  - `update_center` (package names; initially `["caramos-ota"]`, plus any other package Task 1 shows the Update Center installs itself);
  - `warn` (name → `"firewall"` or `"veyon"`).
- Initial content follows spec 7.4 and 7.7, completed from the Task 1 fixtures:
  - packages: apt, dpkg, systemd, dbus, sudo, polkitd, pkexec, network-manager, lightdm, `grub-*`, `shim-signed`, apparmor, `caramos-*`, `fcitx5*`, `mint-meta-*` (session only), the Xfce Control Center package; `nvidia-driver-*`, `libnvidia-*`, `xserver-xorg-video-nvidia*` → `"driver"` (their row opens Driver Check);
  - services: `dbus.service`, `systemd-*`, `NetworkManager.service`, `lightdm.service`, `display-manager.service`, `polkit.service`, `udisks2.service`, `accounts-daemon.service`, `apparmor.service`, `caramos-*`;
  - autostart: `*fcitx*`, `nm-applet.desktop`, `polkit-*`, `caramos-*`, `cinnamon-*`, plus the Xfce session pieces found in the fixtures;
  - `no_upgrade_patterns`: `linux-image-*`, `linux-modules-*`, `linux-headers-*`, `linux-generic*`, `linux-signed*`, `nvidia-*`, `libnvidia-*`, `xserver-xorg-video-nvidia*`;
  - `warn`: `ufw` → `firewall`, `veyon-service` → `veyon`.

- [ ] **Step 1: Write the failing tests**
  - `test_essential_and_required_are_locked`.
  - `test_running_and_newest_kernel_locked_old_kernel_free`: running 6.14, installed 6.14 and 6.8 → the 6.8 image is not locked.
  - `test_session_meta_locked_for_current_desktop_only`: `mint-meta-xfce` is not locked when `session_metas(["X-Cinnamon"])` is used.
  - `test_caramos_packages_locked_by_pattern`: `caramos-ota` → `"caramos"`.
  - `test_plan_removal_collects_orphans_created_only`. A fake `run` maps three commands:
    - `remove -- nginx` → `Remv nginx`;
    - `autoremove` → `Remv oldorphan`;
    - `remove --autoremove -- nginx` → `Remv nginx`, `Remv nginx-common`, `Remv oldorphan`.

    Expect `removed == ("nginx",)`, `orphans == ("nginx-common",)` and `all_packages == ("nginx", "nginx-common")`.
  - `test_plan_removal_refuses_when_locked_pulled`: removing `thunderbird` also prints `Remv cinnamon`, with `cinnamon` in the session metas → `ok False` and `("cinnamon", "session") in plan.locked`.
  - `test_plan_removal_fails_closed_when_simulation_empty` (Review Focus 2): every command returns `""` → `ok False`, `error == "simulation-failed"`.
  - `test_helper_check_detects_change`: args `["nginx", "nginx-common"]`, but the simulation also removes `libfoo` → `"changed"`.
  - `test_service_and_autostart_locks`: `NetworkManager.service` → `"core"`; `nm-applet.desktop` locked; `copyq.desktop` not.
  - `test_no_upgrade_kernel_nvidia_and_update_center`: `linux-image-6.14.0-37-generic`, `nvidia-driver-580` and `caramos-ota` → True; `firefox` → False; `update_center("caramos-ota")` → True.
  - `test_nvidia_driver_locked_as_driver`.
  - `test_shipped_protected_json_loads_and_locks_core`: the real `$D/protected.json` locks `apt`, `dpkg`, `caramos-ota` and `NetworkManager.service`.
- [ ] **Step 2: Run.** `$UT 'test_protected.py'`. Expected: FAIL.
- [ ] **Step 3: Implement.** Every simulation uses `apt-get -s -o Debug::NoLocking=1 ... -- <pkgs>`, reading `Remv <name>` lines. A requested package with no `Remv` line, or any line starting with `E:`, means `simulation-failed`.
- [ ] **Step 4: Run** → PASS.
- [ ] **Step 5: Commit.** `git commit -m "Lock list and removal planning shared by the window and the helper"`

### Task 7: Entries and classification

**Files:**
- Create: `$P/model.py`, `$P/classify.py`, `$D/classify.json`, `$D/explain.json`
- Test: `tests/test_classify.py`

**Interfaces:**
- `model.py`:
  - `Kind(StrEnum)`: `APP`, `SERVICE`, `COMMAND`, `WEB`, `SESSION`, `SETTINGS`, `KERNEL`, `DRIVER`, `COMPONENT`, `LIBRARY`; values are the lowercase names.
  - `Tab(StrEnum)`: `YOURS="yours"`, `SYSTEM="system"`.
  - `Origin(StrEnum)`: `CATALOG`, `FLATHUB`, `DISTRO`, `CARAMOS_REPO`, `OTHER_REPO`, `APPIMAGE`, `WEBSITE`, `PREINSTALLED`, `UPDATE_ADDED`, `UNKNOWN`; values are the lowercase names with `-`.
  - `SECTIONS = {Tab.YOURS: ("windows", "background", "commands", "web"), Tab.SYSTEM: ("caramos", "session", "services", "settings", "drivers", "libraries")}`
  - `UpdateInfo(current: str, new: str, download_bytes: int, source: str)`, where `source` is `"apt"`, `"flatpak"` or `"zalo"`.
  - `Entry`, with fields:
    - identity and display: `id`, `name`, `icon`, `kind: Kind`, `tab: Tab`, `section: str`;
    - origin: `origin: Origin`, `user_installed: bool | None`, `installed_on: str` (ISO date or `""`), `repo_label: str`;
    - texts: `explanation: str`, `usage: str`, `categories: tuple[str, ...]`;
    - what belongs to it: `packages: tuple[str, ...]`, `flatpak_id: str`, `flatpak_installation: str`, `appimage: str`, `catalog_id: str`, `launchers: tuple[str, ...]`, `units: tuple[str, ...]`, `autostart: tuple[str, ...]`;
    - numbers and state: `disk_bytes: int`, `ram_bytes: int | None`, `version: str`, `update: UpdateInfo | None`;
    - safety and tools: `lock: str`, `tool: str` (`""`, `"update-center"` or `"driver-check"`), `warning: str`.
  - `entry_to_dict(entry: Entry) -> dict`, `entry_from_dict(data: dict) -> Entry`
- `classify.py`:
  - `UPDATE_SIGNATURE: str`: from the Task 1 README.
  - `Sources`, a dataclass with:
    - packages: `packages: dict[str, Package]`, `automatic: set[str]`, `baseline: set[str] | None`, `apt_events: list[AptEvent]`, `owners: dict[str, str]`, `program_files: dict[str, list[str]]`, `apt_origins: dict[str, str]`, `apt_summaries: dict[str, str]` (translated short descriptions, when the machine has them);
    - desktop: `launchers: list[Launcher]`, `autostart: list[AutostartItem]`;
    - systemd: `units: list[Unit]`;
    - other installs: `flatpaks: list[FlatpakRef]`, `flatpak_events: list[FlatpakEvent]`, `catalog_installed: set[str]`, `zalo_state: dict | None`, `zalo_state_mtime: float | None`, `web_launchers: dict[str, str]`, `app_center_records: list[dict]` (history.jsonl), `file_sizes: dict[str, int]` (AppImage paths → bytes).
  - `Rules(classify: dict, explain: dict, protected: Protected, lock_context: LockContext, lang: str)`
  - `load_rules(data_dir: Path, lock_context: LockContext, lang: str) -> Rules`
  - `build_entries(sources: Sources, catalog: Catalog, rules: Rules) -> list[Entry]`
- `classify.json` keys:
  - `names`: source/binary name → `{"vi","en"}`; includes `caramos-ota` → "Cập nhật CaramOS"/"CaramOS updates" and `fcitx5` → "Bộ gõ tiếng Việt"/"Vietnamese input";
  - `sections`: fnmatch → section key; includes `fcitx5*` and `caramos-*` → `caramos`;
  - `everyday_apps`: source names whose launchers stay in Ứng dụng của bạn, e.g. nemo, thunar, gnome-terminal, xfce4-terminal, xed, mousepad, gnome-calculator, galculator, xviewer, xreader, celluloid, hypnotix, rhythmbox, simple-scan, gnome-screenshot, firefox, libreoffice, thunderbird, as found in the fixtures;
  - `desktop_environment_sources`: fnmatch list: `cinnamon*`, `nemo*`, `xfce4*`, `thunar*`, `mint*`, `xapp*`, `lightdm*`, `caramos*`;
  - `caramos_update_added`: e.g. copyq, xclip, fastfetch, systemd-zram-generator, xcape, plus every package the OTA migrations install (`git grep apt_install` in the CaramOS repo);
  - `tools`: `{"caramos-ota": "update-center", "nvidia-driver-*": "driver-check"}`.
- `explain.json`: `{"schema": 1, "entries": {key: {"vi", "en", "use_vi"?, "use_en"?}}}`.
  - Keys are unit names, binary names, source names or autostart file names.
  - About 150 entries, as spec 7.4 lists.

**Grouping and classification algorithm.** Implement exactly this; the tests pin it.

1. **Catalog entries.** One per id in `catalog_installed`; `id="catalog:<id>"`, or `id="web:<id>"` for web apps.
   - It claims its apt packages (or its `detect.deb`), its Flatpak id, the Zalo AppImage or its web launcher.
   - `kind`: `WEB` for web apps, otherwise `APP`; `tab` `YOURS`; section `windows` or `web`; origin `CATALOG`.
   - Zalo's `version` is the state's `tag` without a leading `v`; its `disk_bytes` comes from `file_sizes`.
   - `installed_on`: the install date of its packages or Flatpak (rule 9), else the first `install` record in `app_center_records`, else the date of `zalo_state_mtime` for Zalo, else `""`.
2. **Flatpak apps not claimed.** One per app; `id="flatpak:<app_id>"`; `APP`, `YOURS`, `windows`.
   - origin `FLATHUB` if the remote is `flathub`, otherwise `OTHER_REPO` with `repo_label` set to the origin;
   - `disk_bytes` from the size; the icon from the exported launcher;
   - `installed_on` from its first `FlatpakEvent` with change `install`.
3. **Flatpak runtimes.** One `LIBRARY` entry each; `id="flatpak-runtime:<app_id>/<branch>"`.
4. **AppImage launchers not claimed.** One `APP`/`YOURS`/`windows` entry each; `id="appimage:<path>"`; origin `APPIMAGE`; `disk_bytes` from `file_sizes`.
5. **Kernels.** Debs matching `linux-(image|modules|modules-extra|headers)-<ver>` group by version; one `KERNEL` entry per version in `system`/`drivers`; `id="kernel:<protected.kernel_version_of(name)>"`.
   - The name uses the first two numbers: "Nhân Linux 6.14"/"Linux kernel 6.14". When two installed kernels share them, the full version is used.
   - The explanation is "Máy đang dùng bản này." for the running kernel, otherwise "Bản cũ, máy không dùng." (English: "This computer runs this version." / "An older version this computer does not use.").
6. **Other unclaimed debs.** They group by `source`. Each group gets a `kind`/`tab`/`section` from the first rule that matches:
   1. a `classify.sections` match → that section (and the tab it belongs to); kind `COMPONENT` for `caramos`, otherwise the kind that section implies;
   2. a name matching `nvidia-driver-*`, `xserver-xorg-video-nvidia*` or `linux-firmware` → `DRIVER`/`drivers`;
   3. a visible launcher and (a launcher has `Settings` in its categories, or the source matches `desktop_environment_sources` and is not in `everyday_apps`) → `SETTINGS`/`system`/`settings`;
   4. a visible launcher → `APP`/`yours`/`windows`;
   5. a service or timer, and the group is user-installed → `SERVICE`/`yours`/`background`;
   6. a service or timer → `SERVICE`/`system`/`services`;
   7. an autostart item → `SESSION`/`system`/`session`;
   8. user-installed with program files → `COMMAND`/`yours`/`commands`;
   9. otherwise `LIBRARY`/`system`/`libraries`.
7. **Ownership.** Units, launchers and autostart items join the group of the package that owns their file (`owners`).
   - An autostart item no package owns (for example one the user or an app wrote in `~/.config/autostart` with no system file of the same name) joins the entry whose launcher or AppImage runs the same program: the first word of `Exec`, compared after resolving the path.
   - If none matches, it becomes its own `SESSION` entry: `id="autostart:<file name>"`, `system`/`session`.
8. **User-installed.** A group is user-installed when it has a binary that is manual (not in `automatic`), outside the baseline, and not update-added.
   - Update-added: the name is in `caramos_update_added`, or an `AptEvent` whose `commandline` contains `UPDATE_SIGNATURE` installed it.
   - With baseline `None`: a manual package installed by an `AptEvent` that has a `requested_by` and is not an update run counts as user-installed; with no such evidence, `user_installed=None` and origin `UNKNOWN`.
9. **Origin of a group.** The first that applies:
   - `UPDATE_ADDED` if update-added;
   - `PREINSTALLED` if every binary is in the baseline;
   - otherwise from the manual package's `apt_origins` value (`distro`, `caramos-repo`, `other:<label>`, `local`); `local` counts as `UNKNOWN`.
   - `installed_on` is the first `AptEvent` that installed the manual package.
10. **Names.** The first that exists:
    - catalog name;
    - `classify.names`;
    - the launcher `Name` (one launcher), or the source name with its first letter capitalized (several launchers);
    - the autostart `Name`;
    - the package name.
11. **Explanation.** The first that exists:
    - catalog summary;
    - `explain` by unit, then binary, then source, then autostart file;
    - launcher `Comment` (localized), then `GenericName`;
    - the translated package summary from `apt_summaries` (Vietnamese when `lang` is `vi`), then the dpkg summary.

    `usage` comes from `explain` `use_*`.
12. **Locks, tools, warnings.**
    - `lock`: the first lock among the group's packages (`package_lock`), or for a `SESSION` entry its autostart lock.
    - `tool`: from `classify.tools`.
    - `warning`: from `protected.warning`.
    - `disk_bytes` is the sum of `installed_kib*1024`.

- [ ] **Step 1: Write the failing tests.** Synthetic `Sources` built by a helper `sources(**overrides)` in the test.
  - `test_nginx_groups_by_source_and_is_your_service`:
    - setup: `nginx` manual, outside the baseline; `nginx-common` automatic; `nginx.service` owned by `nginx-common`;
    - expect one entry `deb:nginx`, `SERVICE`, `YOURS`, section `background`, `packages == ("nginx", "nginx-common")`, `units == ("nginx.service",)`, `user_installed is True`.
  - `test_git_is_a_command`: `COMMAND`, `yours`, `commands`.
  - `test_firefox_is_preinstalled_window_app`: `APP`, `yours`, `windows`, `Origin.PREINSTALLED`.
  - `test_nemo_is_everyday_app_but_locked`: `yours`/`windows`, `lock == "session"`.
  - `test_settings_launcher_goes_to_system`: Categories `Settings;` → `SETTINGS`, `system`, `settings`.
  - `test_caramos_ota_component_with_tool`: section `caramos`, `tool == "update-center"`, `lock == "caramos"`, `name == "Cập nhật CaramOS"` (with `lang="vi"`).
  - `test_fcitx5_named_input_in_caramos_section`.
  - `test_cups_is_system_service`.
  - `test_kernel_entries_per_version`: two entries; the running one has `lock "kernel"`, the old one `""`.
  - `test_libraries_collapsed`: `libgtk-3-0t64` → `LIBRARY`.
  - `test_catalog_zalo_entry_from_state`: id `catalog:zalo-full`, version `26.10.11` from tag `v26.10.11`.
  - `test_flatpak_catalog_and_plain_and_runtime`: catalog ONLYOFFICE, plain Krita (`FLATHUB`), runtime → `LIBRARY`.
  - `test_copyq_update_added_counts_as_preinstalled`: `Origin.UPDATE_ADDED`, `user_installed is False`, visible launcher → `yours`/`windows`.
  - `test_unknown_baseline_says_on_this_machine` (Review Focus 1): baseline `None`, no history → `Origin.UNKNOWN`, `user_installed is None`.
  - `test_update_signature_marks_old_install_packages`: an `AptEvent` from `old-install/history.log` → `UPDATE_ADDED`.
  - `test_explanation_order`: explain by unit beats the package summary; `Comment[vi]` is used when there is no explain entry.
  - `test_entry_dict_round_trip`.
  - `test_integration_cinnamon_fixture` and `test_integration_xfce_fixture`, from real fixture files through the Task 3–5 parsers:
    - Zalo, ONLYOFFICE, Firefox, Tệp (nemo; thunar on Xfce), nginx, git → `YOURS`;
    - `caramos-ota`, `fcitx5`, `cups`, `network-manager`, the running kernel, `libgtk-3-0t64` → `SYSTEM`, in the spec's sections;
    - every entry has a section listed in `SECTIONS[entry.tab]`;
    - more than 500 libraries.
- [ ] **Step 2: Run.** `$UT 'test_classify.py'`. Expected: FAIL.
- [ ] **Step 3: Implement** `model.py`, `classify.py` and both JSON files. Fill `classify.json` lists from the fixtures until the integration tests hold. Write `explain.json` copy in the spec's style: one plain sentence.
- [ ] **Step 4: Run.** `$UT 'test_classify.py'` → PASS. Then `make test`.
- [ ] **Step 5: Commit.** `git commit -m "Group installed packages into apps and system parts, with explanations and locks"`

### Task 8: RAM per entry

**Files:**
- Create: `$P/memory.py`
- Test: `tests/test_memory.py`

**Interfaces:**
- Consumes: `Entry`, `Unit`, `units.service_memory`.
- Produces:
  - `Proc(pid: int, ppid: int, uid: int, exe: str, cgroup: str, appimage: str, pss: int | None)`
  - `parse_pss(text: str) -> int | None`
  - `read_processes(proc: Path = Path("/proc"), uid: int | None = None) -> list[Proc]`: PSS and `APPIMAGE` only for the user's own processes.
  - `assign_memory(procs: list[Proc], entries: list[Entry], exe_owner: dict[str, str]) -> dict[str, int]`
  - `service_ram(entries: list[Entry], units: list[Unit], cgroup_root: Path = Path("/sys/fs/cgroup")) -> dict[str, int]`
  - `ram_by_entry(entries, units, procs, exe_owner) -> dict[str, int]`

**Assignment order:**
1. a cgroup `app-flatpak-<id>-*.scope` → the entry with that `flatpak_id`;
2. a cgroup scope `app-*-<desktop id without .desktop>-<n>.scope` → the entry with that launcher;
3. `APPIMAGE` → the entry whose `appimage` is that path; `/usr/local/bin/Zalo.AppImage` → `catalog:zalo-full`;
4. `exe` → owning package → entry;
5. otherwise the nearest assigned ancestor.

- [ ] **Step 1: Write the failing tests**
  - `test_parse_pss`: `"Rss: 2000 kB\nPss:  1234 kB\n"` → `1263616`.
  - `test_flatpak_by_cgroup`.
  - `test_zalo_by_appimage`.
  - `test_exe_owner`.
  - `test_child_counts_to_parent`: pid 200, ppid 100, unknown exe → the parent's entry.
  - `test_unreadable_pss_skipped`.
  - `test_service_ram_sums_units`: a tmp cgroup tree.
- [ ] **Step 2: Run.** `$UT 'test_memory.py'`. Expected: FAIL.
- [ ] **Step 3: Implement.** Read `/proc/<pid>/stat` (ppid), `status` (`Uid:`), `exe` (readlink), `cgroup`, and `environ` (own processes only, split on `\0`). Skip processes that vanish.
- [ ] **Step 4: Run** → PASS.
- [ ] **Step 5: Commit.** `git commit -m "Measure RAM per app from PSS and service cgroups"`

### Task 9: Scan child process

**Files:**
- Create: `$P/aptview.py`, `$P/inventory.py`
- Test: `tests/test_inventory.py`, `tests/test_aptview.py` (skips without `apt_pkg`)

**Interfaces:**
- `aptview.py`:
  - `AptView(installed: str, candidate: str, origin: str, download_bytes: int, held: bool, summary: str)`
    - `held`: the package is on hold in dpkg (`apt_pkg.SELSTATE_HOLD`);
    - `summary`: the candidate's translated short description for the current locale, or `""`.
  - `class AptUnavailable(RuntimeError)`
  - `read_apt_views(names: Iterable[str] | None = None) -> dict[str, AptView]`
  - `origin_of(origin: str, label: str, site: str) -> str`: `Ubuntu` and `linuxmint` → `"distro"`; `LP-PPA-vietnamlinuxfamily-caram-os` → `"caramos-repo"`; dpkg status only → `"local"`; otherwise `"other:<origin or site>"`.
  - `apt_lists_age_hours(stamp: Path = Path("/var/lib/apt/periodic/update-success-stamp"), lists: Path = Path("/var/lib/apt/lists"), now: float | None = None) -> float | None`
- `inventory.py`:
  - `SCHEMA = 1`
  - `Inventory(entries: list[Entry], units: list[Unit], autostart: list[AutostartItem], baseline_known: bool, apt_lists_age_hours: float | None, scanned_at: str, errors: list[str])`
  - `collect_sources(*, catalog: Catalog, home: Path, environ: Mapping[str, str], run: Runner, apt_reader=aptview.read_apt_views) -> tuple[Sources, list[str]]`: a failed source adds its name to errors and is left empty.
  - `scan(*, catalog, rules, home, environ, run, with_ram: bool, apt_reader=...) -> Inventory`
  - `scan_output(inventory: Inventory, updates: "UpdatesView | None", history: list["DayGroup"]) -> str`
  - `parse_scan_output(text: str) -> tuple[Inventory, UpdatesView | None, list[DayGroup]]`
  - `inventory_command(*, ram: bool, updates: str) -> list[str]`: returns `["nice", "-n", "10", sys.executable, "-m", "caramos_app_center.inventory", ...flags]`; with `CARAMOS_APP_CENTER_FAKE_INVENTORY` set, adds `--fixture <path>`.
  - `main(argv: list[str] | None = None) -> int`: flags `--ram`, `--updates {none,local,network}` (default `none`), `--fixture FILE`, and `--apt-sizes NAME...`, which prints only `{name: download_bytes}` for the given package names (used by the import page, Task 21).
  - Create `tests/data/inventory/cinnamon/scan.json` with a scan over the fixture runner. `make run` uses it.

- [ ] **Step 1: Write the failing tests**
  - `test_scan_on_fixture_runner`: a fake runner answers each command from the `cinnamon/` files, with a fake home holding `launchers/` and `autostart*`. Expect `catalog:zalo-full` and `deb:nginx` in the entries and `baseline_known True`.
  - `test_source_error_recorded_not_fatal`: a runner raising for `flatpak` → `"flatpak" in inventory.errors`; entries still include `deb:nginx`.
  - `test_output_round_trip`: `parse_scan_output(scan_output(inv, None, []))` gives equal entries.
  - `test_command_uses_nice_and_module`: `["nice", "-n", "10"]` prefix and `"caramos_app_center.inventory"` present.
  - `test_fixture_mode_prints_file`.
  - `test_apt_lists_age`: stamp mtime 30 h ago → about 30.
  - `test_origin_of`: the mapping above.
  - `test_apt_sizes_mode`: with a fake `apt_reader`, `main(["--apt-sizes", "git"])` prints `{"git": <bytes>}`.
- [ ] **Step 2: Run** both files. Expected: FAIL.
- [ ] **Step 3: Implement.**
  - The child prints one JSON line to stdout, with exit code 0 even when some sources failed.
  - It calls `os.nice(10)` when not started through `nice`.
  - It never touches the network unless `--updates network` (Task 10).
- [ ] **Step 4: Run** → PASS. Generate `scan.json`.
- [ ] **Step 5: Commit.** `git commit -m "Scan the computer in a short child process that prints JSON"`

### Task 10: Updates and history

**Files:**
- Create: `$P/zalo_release.py`, `$P/updates.py`, `$P/history.py`
- Modify: `$P/inventory.py` (`--updates local|network` fills updates and history)
- Test: `tests/test_updates.py`, `tests/test_history.py`

**Interfaces:**
- `zalo_release.py`:
  - `REPOSITORY = "VN-Linux-Family/zalo-for-linux"`
  - `API_URL`: the same value as in the `zalo-full` recipe.
  - `ASSET_RE`: textually equal to the recipe's `ASSET`.
  - `latest_tag(releases: list[dict]) -> str | None`
  - `tag_version(tag: str) -> str`
- `updates.py`:
  - `ZALO_CHECK_INTERVAL = 6 * 3600`
  - `UPDATES_CACHE = "updates.json"` (in the cache dir)
  - `zalo_update(state: dict | None, cache_file: Path, now: float, fetch: Callable[[], list]) -> UpdateInfo | None`
  - `AptUpdates(updates: dict[str, UpdateInfo], excluded: list[str], update_center: list[str])`
  - `apt_updates(views: dict[str, AptView], protected: Protected) -> AptUpdates`:
    - `updates`: installed packages whose candidate is newer, not held, and not `no_upgrade`;
    - `excluded`: kernel and graphics driver packages left out;
    - `update_center`: `protected.update_center` packages with a newer candidate.
  - `UpdatesView(apps: list[tuple[Entry, UpdateInfo]], system: list[tuple[str, str, str]], system_download_bytes: int, excluded: list[str], caramos_update: bool, checked_at: str, apt_lists_age_hours: float | None)`
  - `group_updates(entries, apt: AptUpdates, flatpak, zalo, *, checked_at: str, apt_lists_age_hours) -> UpdatesView`: `caramos_update` is `bool(apt.update_center)`; those packages are in no row.
  - `packages_to_upgrade(entry: Entry, apt: dict[str, UpdateInfo]) -> list[str]`
  - `refresh_needed(age_hours: float | None) -> bool`: `None` or more than 24 → True.
  - `updates_count(view: UpdatesView) -> int`: app rows, plus 1 if there are system rows.
- `history.py`:
  - `HISTORY_FILE = Path("/var/log/caramos-app-center/history.jsonl")`
  - `append_record(record: dict, path: Path = HISTORY_FILE) -> None`: directory 0755, file 0644.
  - `read_records(path: Path = HISTORY_FILE) -> list[dict]`
  - `DayGroup(day: date, items: list[str], system_count: int)`
  - `recent_updates(entries, apt_events, flatpak_events, records, now: datetime, days: int = 30) -> list[DayGroup]`
  - `last_update_of(entry, apt_events, flatpak_events, records) -> datetime | None`

- [ ] **Step 1: Write the failing tests**
  - `test_asset_rule_matches_recipe`: read `$D/recipes/zalo-full`, extract the `ASSET = re.compile(r"...")` pattern, and compare it to `zalo_release.ASSET_RE.pattern`.
  - `test_latest_tag_from_fixture`: from `api/zalo-releases.json`.
  - `test_zalo_cache_fresh_skips_fetch`: `fetch` must not be called within 6 h.
  - `test_zalo_rate_limit_keeps_cache`: `fetch` raises `HTTPError(403)` → the cached value is returned.
  - `test_apt_updates_exclude_kernel_and_nvidia`.
  - `test_held_packages_not_offered`.
  - `test_caramos_ota_goes_to_update_center_row`: a newer `caramos-ota` → `caramos_update True`, and `caramos-ota` is in no app or system row.
  - `test_group_assigns_packages_to_entry`: `nginx-common` updated → an app row for `deb:nginx`.
  - `test_system_rows_and_count`.
  - `test_refresh_needed`: `None` → True, 25 → True, 3 → False.
  - `test_recent_updates_by_day`:
    - two apt events on 2026-12-05 (firefox to 133.0, 42 libraries) → one group: items `["Firefox 133.0"]`, `system_count 42`;
    - one event on 2026-12-04 → a second group; newest first; nothing older than 30 days.
  - `test_record_round_trip_and_mode`: the file mode is `0o644`.
  - `test_last_update_of`.
- [ ] **Step 2: Run** both files. Expected: FAIL.
- [ ] **Step 3: Implement.**
  - With `--updates local`: apt updates come from `apt_pkg`; Flatpak and Zalo results come from the cache file.
  - With `--updates network`: `flatpak remote-ls --updates` runs, and Zalo is checked through `zalo_update`. Both results are saved to the cache.
- [ ] **Step 4: Run** → PASS.
- [ ] **Step 5: Commit.** `git commit -m "Find app updates and the recent update history"`

### Task 11: Helper verbs

**Files:**
- Create: `$P/helper_actions.py`
- Modify:
  - `$P/helper.py`: `parse_request`, new `Helper.run_*` methods, `main` dispatch;
  - `$P/fake_helper.py`: the new verbs;
  - `usr/share/polkit-1/actions/net.vietnamlinuxfamily.caramos-app-center.policy`: the message.
- Test: `tests/test_helper_actions.py`

**Interfaces:**
- `helper_actions.py`:
  - `PACKAGE_VERBS = ("pkg-upgrade", "pkg-reinstall", "pkg-remove", "pkg-install")`
  - `FLATHUB_VERBS = ("flathub-install", "flathub-remove", "flathub-update", "flathub-reinstall")`
  - `SERVICE_VERBS = ("start", "stop", "restart", "enable", "disable")`
  - `MAX_PACKAGES = 2000`
  - `Request(action: str, args: tuple[str, ...])`
  - `parse_request(argv: list[str]) -> Request`: raises `helper.UsageError`.
    - `install`, `remove` and single-id `flathub-install`/`flathub-remove` keep the old rules through `helper.parse_args`.
    - Package verbs: 1–`MAX_PACKAGES` names matching `catalog.DEB_RE`, no duplicates.
    - Flathub verbs: 1–`MAX_APPS` ids matching `links.is_flathub_id`.
    - `recipe-reinstall`: exactly one catalog id.
    - `service <verb> <unit>`, `service-log <unit>`, `apt-refresh` (no args).
    - `batch <verb>=<value>...`: 1–`MAX_PACKAGES` items. `<verb>` is one of `BATCH_VERBS = ("install", "flathub-install", "pkg-install", "pkg-upgrade", "flathub-update", "recipe-reinstall")`. Each value is validated like that verb's own arguments.
  - Why `batch`: polkit keeps the password for about 5 minutes. "Cập nhật tất cả" and "Cài theo danh sách" can take longer than that, so separate helper runs would ask again. One `batch` run asks once.
  - `run_batch` runs the groups in the order of `BATCH_VERBS`, each through the same code as the verb alone. It emits the events of each group and one `finished` at the end.
  - `apt_command(verb: str, packages: list[str]) -> list[str]`:
    - upgrade: `APT_BASE + ["install", "--only-upgrade", "--no-remove", "--", *pkgs]`;
    - reinstall: `APT_BASE + ["install", "--reinstall", "--no-remove", "--", *pkgs]`;
    - install: `APT_BASE + ["install", "--no-remove", "--", *pkgs]`;
    - remove: `APT_BASE + ["remove", "--", *pkgs]`.
  - `validate_packages(verb, pkgs, packages: dict[str, Package], protected, ctx, run) -> str`: returns an error code or `""`.
  - `split_no_remove(verb: str, pkgs: list[str], run) -> tuple[list[str], list[str]]`: for `pkg-upgrade` and `pkg-install`. It simulates all packages with `--no-remove`. On success all are kept. Otherwise it simulates each package alone and returns (kept, would_remove). The `would_remove` ones get `done` with `code "would-remove"`; the kept ones run.
  - `service_command(verb: str, unit: str) -> list[str]` (`["systemctl", verb, "--", unit]`)
  - `journal_command(unit: str) -> list[str]`
  - `failure_code(lines: list[str]) -> str`: `"reinstall-unavailable"` when a line contains `"is not possible, it cannot be downloaded"`.
- `Helper` gains:
  - `run_packages(verb: str, pkgs: list[str]) -> int`
  - `run_flathub_many(verb: str, ids: list[str]) -> int`
  - `run_recipe_reinstall(app_id: str) -> int`
  - `run_service(verb: str, unit: str) -> int`
  - `run_service_log(unit: str) -> int`
  - `run_apt_refresh() -> int`
  - `run_batch(items: list[tuple[str, str]]) -> int`
- Each new method:
  - reuses `_finish_interrupted_dpkg`, `_repair_package_scripts`, the debconf wait, `DpkgErrors` and the lock file;
  - emits `start`/`progress`/`log`/`done`/`finished`. The `id` is `"packages"`, the Flathub id, the catalog id, or the unit;
  - calls `history.append_record({"time", "action", "items", "ok"[, "version"]})`.
- Error codes in `done`: `locked`, `changed`, `simulation-failed`, `would-remove`, `not-installed`, `no-upgrade`, `not-available`, `reinstall-unavailable`, `unknown-unit`, `refresh-errors`.
- Locked units allow only `start` (useful when a needed service has stopped; harmless when it runs). `stop`, `restart`, `enable` and `disable` get `code "locked"`. Restarting `lightdm` would end the session, so `restart` is refused too.
- `recipe-reinstall` runs the recipe's `install` again; a recipe whose `install` is not repeatable runs `remove` and then `install`. Check each recipe and record the result in a comment.
- The polkit message: "Authentication is required to install, remove or update apps, or to control services". The `vi` message: "Cần mật khẩu để cài, gỡ, cập nhật ứng dụng hoặc điều khiển dịch vụ".

- [ ] **Step 1: Write the failing tests** (no root: `Helper` with fake `_stream`/runner, `stream=io.StringIO()`).
  - `test_parse_request_new_verbs`:
    - accepted: `pkg-upgrade firefox`, `flathub-update a.b.C d.e.F`, `service stop nginx.service`, `service-log cups.service`, `apt-refresh`;
    - rejected with `UsageError`: `pkg-remove -rf`, `pkg-upgrade` (no args), 2001 names, duplicate names, `service stop ../x.service`, `service poke x.service`, `apt-refresh x`, `flathub-update not_an_id`.
  - `test_old_verbs_unchanged`.
  - `test_every_apt_command_waits_for_the_lock` (Review Focus 3): every `apt_command(...)` contains `"DPkg::Lock::Timeout=600"`.
  - `test_upgrade_has_only_upgrade_and_no_remove`.
  - `test_upgrade_refuses_kernel` → done `code "no-upgrade"`.
  - `test_upgrade_drops_packages_that_would_remove`: the combined `--no-remove` simulation fails; alone, `a` succeeds and `b` fails → `a` is upgraded, `b` gets `done` with `code "would-remove"`.
  - `test_batch_runs_groups_in_order_with_one_helper_run`: `batch pkg-upgrade=a flathub-update=x.y.Z recipe-reinstall=zalo-full` → apt, then Flatpak, then the recipe; one `finished` event.
  - `test_batch_rejects_unknown_verb_and_bad_values`: `batch pkg-remove=a`, `batch pkg-upgrade=-x`, `batch install`.
  - `test_remove_refused_when_locked`, `test_remove_refused_when_changed`.
  - `test_remove_refused_when_simulation_fails` (Review Focus 2): the fake simulation prints nothing → done `ok False`, `code "simulation-failed"`, and no `apt-get remove` call recorded.
  - `test_remove_runs_exact_list`.
  - `test_reinstall_unavailable_maps_code`.
  - `test_service_locked_only_start_allowed`: `NetworkManager.service` → `start` runs; `stop`, `restart`, `disable` get `code "locked"`.
  - `test_service_unknown_unit_refused`: `systemctl show -p LoadState --value -- x.service` prints `not-found`.
  - `test_service_log_emits_journal_lines`.
  - `test_history_record_written`.
  - `test_fake_helper_accepts_new_verbs`: run `fake_helper.main(["pkg-upgrade", "a", "b"])` → two `done` events.
  - `test_policy_message_mentions_services`: parse the policy XML; the `vi` message equals the text above.
- [ ] **Step 2: Run.** `$UT 'test_helper_actions.py'`. Expected: FAIL.
- [ ] **Step 3: Implement.** `main` calls `parse_request` and dispatches. Old verbs keep their code paths byte for byte.
- [ ] **Step 4: Run.** `$UT 'test_helper_actions.py'` → PASS. Then `make test` (old helper tests still pass).
- [ ] **Step 5: Commit.** `git commit -m "Helper verbs for package, Flathub, recipe and service actions, with the lock list enforced"`

### Task 12: Apps site API client

**Files:**
- Create: `$P/apps_api.py`
- Test: `tests/test_apps_api.py`

**Interfaces:**
- Constants:
  - `API_BASE = "https://apps-api.vietnamlinuxfamily.net"`
  - `SITE_APP_URL = "https://apps.vietnamlinuxfamily.net/app/{slug}"`
  - `ICON_HOSTS = ("apps-media.vietnamlinuxfamily.net", "dl.flathub.org", "flathub.org")`
  - `API_TTL = 3600`, `ICON_TTL = 30 * 86400`, `CACHE_MAX_BYTES = 50 * 1024 * 1024`
- `SiteApp(slug, name, short_desc, description, icon_url, flatpak_id, download_url, website_url, source_code_url, license, developer, rating: float | None, review_count: int, category_slug, category_name, featured: bool, verified: bool)`.
  - Texts are already localized by `lang`.
  - `flatpak_id` is `""` unless it matches `catalog.FLATPAK_RE`.
  - There is no `install_command` field.
- `SiteAppDetail(app: SiteApp, screenshots: tuple[str, ...])`
- `SiteCategory(slug, name)`
- `SearchPage(apps: list[SiteApp], page: int, total_pages: int, total: int)`
- `class ApiError(Exception)` with `kind`: `"offline"`, `"server"` or `"bad-answer"`.
- `class ApiCache(directory: Path, clock=time.time)`, with methods:
  - `get(key: str, ttl: int) -> bytes | None`
  - `put(key: str, data: bytes) -> None`
  - `evict(max_bytes: int = CACHE_MAX_BYTES) -> None`
- `class AppsApi(cache: ApiCache, *, lang: str, opener=urllib.request.urlopen, version: str)`, with methods:
  - `search(query: str, category: str = "", page: int = 1) -> SearchPage`
  - `featured() -> list[SiteApp]` (`featured=1`)
  - `detail(slug: str) -> SiteAppDetail`
  - `categories() -> list[SiteCategory]`
  - `category_count(slug: str) -> int` (`limit=1`, `pagination.total`)
  - `icon_file(url: str) -> Path | None`
- `catalog_matches(catalog: Catalog, query: str) -> list[App]`
- `merge_with_catalog(apps: list[SiteApp], catalog: Catalog, query: str) -> tuple[list[App], list[SiteApp]]`: a site app is a duplicate when its `flatpak_id` equals a catalog app's `flatpak_id` or `flathub_alias` (as `Catalog` already compares in `catalog.py`); duplicates are dropped from the site list.

- [ ] **Step 1: Write the failing tests** (fixtures from Task 1; a fake opener records requests).
  - `test_search_parses_fixture`.
  - `test_no_install_command_anywhere`: `assertFalse(hasattr(app, "install_command"))`, and the strings of the `SiteApp` fields never contain the fixture's command text.
  - `test_invalid_flatpak_id_becomes_empty`.
  - `test_missing_fields_are_tolerated` (Review Focus 5): `short_desc: null`, no `media`, `avg_rating: null` → empty strings and `None`, no exception.
  - `test_vi_and_en_texts`.
  - `test_merge_drops_site_duplicates_of_catalog`: Discord is in the catalog → it is in the catalog list and not in the site list for `"discord"`.
  - `test_cache_hit_within_ttl_skips_request`, `test_cache_evicts_oldest_over_limit`.
  - `test_icon_hosts_allowlist`: `http://` or another host → `None`.
  - `test_user_agent_and_limit`: requests carry `CaramOS-App-Center/` and `limit=50`.
  - `test_network_errors_map_to_kinds`: `URLError` → `offline`; HTTP 503 → `server`; invalid JSON → `bad-answer`.
  - `test_screenshots_from_media`.
- [ ] **Step 2: Run.** `$UT 'test_apps_api.py'`. Expected: FAIL.
- [ ] **Step 3: Implement.** HTTPS only. Timeout 20 s. Icons at most 1 MB each. Cache keys are the sha256 of the URL.
- [ ] **Step 4: Run** → PASS.
- [ ] **Step 5: Commit.** `git commit -m "Client for the VNLF apps site API with a small cache"`

### Task 13: App list export and import model

**Files:**
- Create: `$P/applist.py`
- Test: `tests/test_applist.py`

**Interfaces:**
- Constants: `FORMAT = "caramos-apps"`, `VERSION = 1`, `MAX_ITEMS = 200`, `EXTENSION = ".caramos-apps"`.
- `file_name(today: date) -> str`
- `caramos_version(run: Runner = detect._run) -> str`: the upstream part of the installed `caramos-ota` version, e.g. `"1.5.4.4"`.
- `edition(environ: Mapping[str, str]) -> str`: `"cinnamon"`, `"xfce"` or `""`.
- `export_list(entries: list[Entry], *, caramos: str, edition: str, now: datetime) -> dict`, containing:
  - catalog ids of `CATALOG` entries;
  - Flathub ids of `FLATHUB` entries;
  - for user-installed deb entries with origin `DISTRO` or `CARAMOS_REPO`, their manual packages.
- `AppList(caramos: str, edition: str, exported: str, catalog: list[str], flathub: list[str], apt: list[str])`
- `class AppListError(ValueError)`
- `parse_list(text: str) -> AppList`
- `ImportPlan(catalog: list[str], flathub: list[str], apt: list[str], present: list[str], impossible: list[tuple[str, str]])`
- `simulate_install(packages: list[str], run: Runner = pkgdb.run_any) -> dict[str, str]`: `"not-in-archive"` from "Unable to locate package"; `"would-remove"` when `--no-remove` aborts, found by simulating that package alone.
- `plan_import(app_list: AppList, entries: list[Entry], catalog: Catalog, *, simulate=simulate_install) -> ImportPlan`
  - The catalog has no edition marks today, so lists from the other edition install the same way. If the catalog gains such marks later, an app for the other edition goes to `impossible` with reason `"other-edition"`.
- `import_step(plan: ImportPlan) -> tuple[str, list[str]]`: one `("batch", ["install=<id>", ..., "flathub-install=<id>", ..., "pkg-install=<name>", ...])` step.

- [ ] **Step 1: Write the failing tests**
  - `test_export_contents_and_exact_keys`:
    - keys exactly `{"format", "version", "exported", "caramos", "edition", "catalog", "flathub", "apt"}`;
    - catalog `["onlyoffice", "zalo-full"]`, flathub `["org.kde.krita"]`, apt `["git", "nginx"]`;
    - no CopyQ (update-added), no Firefox (preinstalled).
  - `test_export_skips_unknown_origin` (Review Focus 1).
  - `test_file_name`: `date(2026, 12, 5)` → `"danh-sach-ung-dung-2026-12-05.caramos-apps"`.
  - `test_parse_rejects`: invalid JSON, wrong `format`, `version` 2, 201 items, `"-rf"` in apt, `"../x"` in catalog, a string instead of a list → `AppListError`.
  - `test_plan_present_and_to_install`.
  - `test_plan_reasons`: a fake simulate gives `"not-in-archive"` for `foo` and `"would-remove"` for `bar`; an unknown catalog id gives `"unknown-app"`.
  - `test_import_step_is_one_batch`.
- [ ] **Step 2: Run.** `$UT 'test_applist.py'`. Expected: FAIL.
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run** → PASS.
- [ ] **Step 5: Commit.** `git commit -m "Export and import a list of apps to set up other computers the same way"`

### Task 14: UI logic without GTK

**Files:**
- Create: `$P/rowmodel.py`
- Test: `tests/test_rowmodel.py`

**Interfaces:**
- Consumes: `Entry`, `RemovalPlan`, `texts`, `units.Unit`, `units.visible_by_default`.
- Produces:
  - `ButtonSpec(action: str, label: str, style: str, sensitive: bool, tooltip: str)`
    - `action`: `"update"`, `"reinstall"`, `"remove"`, `"open"` or `"open-tool"`;
    - `style`: `"tinted"`, `"suggested-action"` or `"flat"`.
  - `possible_actions(entry: Entry) -> set[str]`
  - `row_buttons(entry: Entry, *, busy: bool, running: tuple[str, int | None] | None = None) -> tuple[list[ButtonSpec], str]`: returns the buttons and a status text. `running` is (action, percent) when this entry is in the current job: no buttons, status "Updating… 45%" (the action's -ing word, spec 7.6).
  - `section_title(section: str) -> str`
  - `FILTERS = ("all", "user-installed", "preinstalled", "updates", "autostart", "running")`. `preinstalled` means origin `PREINSTALLED` or `UPDATE_ADDED`; `UNKNOWN` entries are in neither of the two.
  - `quiet_service_ids(entries: list[Entry], units: list[Unit]) -> set[str]`: system-tab service entries whose units are all not `units.visible_by_default`. They stay hidden until "Show stopped services too".
  - `filter_entries(entries, *, tab: Tab, filter_key: str, query: str, autostart_on: set[str], running: set[str], hidden: set[str]) -> list[Entry]`: the query matches the folded name, explanation and package names.
  - `SORTS = ("name", "disk", "ram")`
  - `sort_entries(entries, key: str) -> list[Entry]`, `sort_hint(entry, key: str) -> str`
  - `row_sentence(entry: Entry, unit_states: dict[str, str]) -> str`
  - `kind_sentence(entry: Entry) -> str`: the fixed sentence for services, commands and session items.
  - `detail_facts(entry: Entry, *, last_update: datetime | None, now: datetime) -> list[tuple[str, str]]`
  - `DialogText(heading: str, body: list[str], details: str, allowed: bool)`
  - `removal_dialog(entry: Entry, plan: RemovalPlan, entries: list[Entry], names: dict[str, str]) -> DialogText`
  - `unit_status(active: str) -> tuple[str, str]`: returns the text and a CSS class (`"success"`, `"dim-label"` or `"error"`).
  - `failure_sentence(result: str) -> str`: the short sentence after "Bị lỗi", from the unit's `Result`: `exit-code`, `signal`, `core-dump`, `timeout`, `oom-kill`, `start-limit-hit`, `watchdog`, `resources`; anything else → "See the logs for the reason."
  - `lock_sentence(reason: str) -> str`: why a locked item cannot be removed, stopped or switched off, one sentence per `Lock` reason.
  - `service_warning(entry: Entry, verb: str) -> str`: a confirmation sentence before `stop` or `disable` of an entry with `warning` `"firewall"` ("This computer would have no firewall.") or `"veyon"` ("The teacher's computer would no longer see this computer."); otherwise `""`.
  - `tool_desktop_id(tool: str) -> str`: `update-center` → `caramos-update-center.desktop`; `driver-check` → `caramos-driver-check.desktop`.

**English msgids** (Vietnamese goes to vi.po in Task 22, from the spec):
- buttons: "Update", "Reinstall", "Remove", "Open", "Open the Update Center", "Open Driver Check";
- status and tooltip: "Needed by the system", "Wait until the current job is done";
- sections: "With a window", "Runs in the background, no window", "Terminal commands", "Websites", "CaramOS parts", "Runs with your session", "Background services", "Settings tools", "Drivers and the Linux kernel", "Libraries and shared parts";
- service sentence: "This service runs in the background, without a window. You use it through a web browser, another app, or its configuration files.";
- update-added note: "%s was added by a CaramOS update. A later update may install it again.";
- refused heading and body: "%s cannot be removed" / "Removing %s would also remove %s, which CaramOS needs to run. The App Center removes nothing, and the computer stays as it is.";
- simulation failed: "The App Center cannot tell yet what removing %s would take with it, so it removes nothing. Try again later.";
- last browser: "This computer would have no web browser left.";
- last office suite: "This computer would have no office suite left.";
- Flatpak size fact: "Shared parts used by several apps are counted separately.".

- [ ] **Step 1: Write the failing tests**
  - `test_buttons_normal_with_update`: `[update(tinted), reinstall, remove]`, status `""`.
  - `test_buttons_locked`: no remove; status "Needed by the system".
  - `test_buttons_tool`: one `open-tool` labelled "Open the Update Center".
  - `test_buttons_library_none`.
  - `test_busy_disables_with_tooltip`.
  - `test_running_entry_shows_progress`: `running=("update", 45)` → no buttons, status "Updating… 45%".
  - `test_appimage_outside_catalog_has_no_reinstall`.
  - `test_filters_and_query_fold`: "trinh duyet" finds Firefox's explanation "Trình duyệt web"; "nginx-common" finds the nginx entry; `preinstalled` includes CopyQ (`UPDATE_ADDED`) and excludes `UNKNOWN`.
  - `test_quiet_services_hidden`: a disabled, inactive system service entry is in `quiet_service_ids`; a failed one is not.
  - `test_failure_and_lock_sentences`: `failure_sentence("oom-kill")` mentions memory; every `Lock` reason has a non-empty `lock_sentence`.
  - `test_service_warning_for_firewall_and_veyon`: `stop` on the ufw entry warns; `start` does not.
  - `test_sorts_and_hints`: disk sort shows "210 MB"; ram sort shows "420 MB RAM"; name sort shows `""`.
  - `test_facts_sources`:
    - user-installed DISTRO with `installed_on 2026-12-04` → "You installed it from the Ubuntu software archive on 4/12/2026." (vi: "Bạn cài từ kho Ubuntu ngày 4/12/2026.");
    - UNKNOWN → "On this computer."; UPDATE_ADDED → "Added by a CaramOS update."; PREINSTALLED → "Comes with CaramOS.".
  - `test_removal_dialog_normal`: the body says nginx is running and will stop, names `nginx-common`, and says configuration files stay.
  - `test_removal_dialog_update_added_note`.
  - `test_removal_dialog_last_browser`: removing the only entry whose categories include `WebBrowser`.
  - `test_removal_dialog_last_office_suite`: removing the only entry whose categories include `WordProcessor`.
  - `test_flatpak_size_fact_mentions_shared_parts`.
  - `test_removal_dialog_locked_refusal`: `allowed False` and the refused text.
  - `test_removal_dialog_simulation_failed`.
  - `test_unit_status`.
- [ ] **Step 2: Run.** `$UT 'test_rowmodel.py'`. Expected: FAIL.
- [ ] **Step 3: Implement.** Use `i18n._`. Tests run without a `.mo` file, so they assert the English msgids.
- [ ] **Step 4: Run** → PASS.
- [ ] **Step 5: Commit.** `git commit -m "Row, filter and dialog logic for the installed apps views"`

### Task 15: Window shell, sidebar, jobs, scan store

**Files:**
- Create: `$P/ui/jobs.py`, `$P/ui/inventory_store.py`, `$P/ui/shell.py`
- Modify:
  - `$P/ui/window.py`: split view; the old `self.stack` becomes section `suggest`;
  - `$P/ui/app.py`: `--page`, the `show-page` action; `--store` maps to `--page search`;
  - `$P/ui/wizard.py`: an optional `on_more(category: str)` callback for the "find more" links;
  - `usr/share/applications/caramos-app-center.desktop`: `Actions=installed;updates;`.
- Delete: `$P/ui/store.py`.
- Modify tests:
  - `tests/test_app_center_logic.py`: drop `"store"` from the pages tuple;
  - `tests/test_install_links.py`: `MainWindow(..., page="suggest")` instead of `store=False`;
  - `tests/test_app_center_design.py`: the store search test moves to `texts.fold`.
- Test: `tests/test_jobs.py`, `tests/test_window_shell.py` (GTK, skips without a display)

**Interfaces:**
- `jobs.py`:
  - `JobState(title: str, percent: int, message: str, entry_ids: tuple[str, ...], step: int, steps: int)`
  - `JobResult(ok: bool, cancelled: bool, failed: list[str], codes: dict[str, str], logs: list[str])`
  - `class JobController(on_change: Callable[[JobState | None], None], run_factory=runner.HelperRun)`, with:
    - `start(steps: list[tuple[str, list[str]]], *, title: str, entry_ids: tuple[str, ...], on_done: Callable[[JobResult], None], quiet: bool = False) -> bool`: returns `False` when busy. `quiet=True` (service start/stop) keeps the job out of the sidebar bar; the caller shows a spinner in place;
    - `attach_external(title: str) -> None`, `release_external() -> None`;
    - properties `busy` and `state`.
  - Steps run one after another; a failed step does not stop the rest.
  - While busy, the controller holds the application (`Gio.Application.hold`). `MainWindow._on_close_request` treats a busy controller like a running `InstallView` today: it hides the window, and when the job ends it sends the same kind of desktop notification and releases the application.
  - `waiting_message(line: str) -> str`: lines with "Waiting for cache lock" or "Could not get lock" → "Waiting for another program that is installing updates to finish…" (vi: "Đang chờ chương trình cập nhật khác làm xong…").
- `inventory_store.py`: `class InventoryStore(command=inventory.inventory_command)`, with:
  - `load(*, ram: bool = False, updates: str = "local") -> None`: a second call while loading re-runs once at the end;
  - `subscribe(callback: Callable[[], None]) -> None`;
  - attributes `inventory`, `updates`, `history`, `loading: bool`, `error: str`;
  - it uses `Gio.Subprocess` and `parse_scan_output`.
- `shell.py`:
  - `class Sidebar(Gtk.Box)`, with:
    - `select(section: str)`;
    - `set_update_count(n: int)`;
    - `set_job(state: JobState | None)`;
    - callbacks `on_section(section: str)` and `on_job_clicked()`. Clicking the job bar opens the section and entry the job belongs to.
  - Rows: "Suggestions"/"Gợi ý", "Find apps"/"Tìm ứng dụng", "Installed"/"Đã cài", "Updates"/"Cập nhật".
  - Header menu: "Export app list…", "Install from a list…", "About".
- `window.py`:
  - `SECTIONS = ("suggest", "search", "installed", "updates")`
  - `MainWindow(application, catalog, *, page: str = "suggest", first_run: bool, link=None, windows_file=None, app_list=None)`
  - `show_section(name: str) -> None`
  - attributes `jobs: JobController` and `inventory: InventoryStore`
  - the scan starts with `GLib.timeout_add_seconds(2, ...)` after the first `map`.
  - Install links, `.exe` files and app lists open in section `suggest`, as today.
  - The wizard's install flow calls `jobs.attach_external` and `jobs.release_external` around `InstallView`.

- [ ] **Step 1: Write the failing tests**
  - `test_one_job_at_a_time` (fake `HelperRun`).
  - `test_steps_run_in_order_and_failures_collected`.
  - `test_cancelled_auth_reports_cancelled`.
  - `test_attach_external_blocks_start`.
  - `test_busy_job_holds_and_releases_application` (fake application with `hold`/`release` counters).
  - `test_job_reports_waiting_for_lock` (Review Focus 3): a log event "Waiting for cache lock: Could not get lock /var/lib/dpkg/lock-frontend" → `state.message` is the waiting text.
  - `test_page_argument`: argparse accepts `--page installed` and rejects `--page x`.
  - `test_desktop_actions`: the desktop file has `Actions=installed;updates;` and `Exec=caramos-app-center --page installed`.
  - GTK tests:
    - `test_window_has_four_sections_and_opens_on_suggest`;
    - `test_show_section_switches`;
    - `test_first_run_stays_on_suggest`.
- [ ] **Step 2: Run** both files. Expected: FAIL.
- [ ] **Step 3: Implement.**
  - Content: `Adw.NavigationSplitView(min_sidebar_width=220, max_sidebar_width=260)`, collapsing below 640 sp. A section's widget is created on its first `show_section`.
  - The update count comes from `updates.updates_count`.
  - Delete `ui/store.py` and remove its imports.
- [ ] **Step 4: Run.** The two new files, then `make test` → PASS. Then `make run` (fixture inventory via `CARAMOS_APP_CENTER_FAKE_INVENTORY`): click the four sections.
- [ ] **Step 5: Commit.** `git commit -m "Sidebar window with one job at a time and a background scan"`

### Task 16: Tìm ứng dụng

**Files:**
- Create: `$P/ui/search.py`, `$P/ui/site_detail.py`
- Modify: `$P/ui/window.py` (section `search`; catalog app pages and install/remove go through the existing `_store_action`/`_ask_then_install` flows)
- Test: `tests/test_search_view.py` (GTK, skips without a display)

**Interfaces:**
- `SearchView(catalog, api: AppsApi, *, installed: Callable[[], set[str]], installed_flatpaks: Callable[[], set[str]], on_catalog_action: Callable[[App, str], None], on_flathub: Callable[[SiteApp, str], None])`, with `open_category(slug: str)` and `search(text: str)`.
  - Debounce: 300 ms.
  - Each request gets a token number; only the newest token's answer is shown.
- `SiteDetailPage(detail: SiteAppDetail, *, installed: bool, on_action: Callable[[str], None])`:
  - buttons: "Install" (flatpak id); "Open" and "Remove" (installed); "Open the download page" (no flatpak id; opens `download_url`, or `website_url` when there is none), with the sentence "The App Center cannot install this app yet. The developer's page explains how to install it.";
  - size from `flathub.fetch_app` in a thread: "From Flathub, about 300 MB.";
  - developer and license: "By KDE, licensed GPL-3.0." (vi "Của KDE, giấy phép GPL-3.0."); either part is left out when missing;
  - rating "Rated 4.6 out of 5 from 12 reviews.";
  - screenshots in `Adw.Carousel`;
  - links: "Website", "Source code", "See it on the VNLF apps site" (`SITE_APP_URL`).
- Empty query: categories (`category_count` filled in the background) and featured apps.
- Errors: status page "No Internet connection" or "The apps site is not answering", with "Try again".

- [ ] **Step 1: Write the failing tests** (fake `AppsApi`)
  - `test_results_show_catalog_first`.
  - `test_older_response_is_ignored` (Review Focus 5): answers arrive in order token 2, then token 1 → the rows show token 2's apps.
  - `test_offline_shows_status_page`.
  - `test_no_flatpak_id_offers_download_page`.
  - `test_empty_query_shows_categories`.
- [ ] **Step 2: Run.** Expected: FAIL (or skip without a display; run under `xvfb-run` locally if available, otherwise on the VM in Task 23).
- [ ] **Step 3: Implement.** The picker's "See more" links (today `more_apps_url(category=step.web_category)` in `ui/wizard.py`) call `window.show_section("search")` and `search.open_category(step.web_category)`. The link to apps.vietnamlinuxfamily.net at the top of the picker opens the section with no category.
- [ ] **Step 4: Run** → PASS. `make run`: search "krita" against the real API (GET only).
- [ ] **Step 5: Commit.** `git commit -m "Find apps from the VNLF apps site inside the App Center"`

### Task 17: Non-root actions

**Files:**
- Create: `$P/useractions.py`
- Test: `tests/test_useractions.py`

**Interfaces:**
- `toggle_autostart(item: AutostartItem, enabled: bool, home: Path) -> None`: wraps `desktop_files.set_autostart`.
- `flatpak_user(verb: str, app_id: str, run: Runner) -> bool`: `uninstall`, `update` or `install --reinstall`, with `--user -y`.
- `systemctl_user(verb: str, unit: str, run: Runner) -> bool`
- `read_journal(unit: str, scope: str, run: Runner) -> tuple[list[str], bool]`: returns the lines and whether they were readable. An empty result with "No journal files were found" or "insufficient permissions" means `(lines, False)`.
- `UnitDetails(active, sub, since: datetime | None, result, file_state)`
- `unit_details(unit: str, scope: str, run: Runner) -> UnitDetails`
- `data_size(entry: Entry, home: Path) -> int | None`: `~/.var/app/<flatpak id>`; for Zalo, `~/.config/Zalo` if it exists; otherwise `None`.
- `remove_user_appimage(entry: Entry, home: Path) -> bool`: deletes only when both the AppImage and the launcher are under `home`.

- [ ] **Step 1: Write the failing tests**
  - `test_journal_unreadable_detected`.
  - `test_journal_lines`.
  - `test_unit_details_parse`.
  - `test_user_flatpak_commands`.
  - `test_appimage_outside_home_refused`.
  - `test_data_size_counts_flatpak_dir`.
  - `test_toggle_autostart_round_trip`.
- [ ] **Step 2: Run.** Expected: FAIL.
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run** → PASS.
- [ ] **Step 5: Commit.** `git commit -m "Actions that need no password: autostart, user Flatpaks, user services, logs"`

### Task 18: Đã cài list

**Files:**
- Create: `$P/ui/installed.py`
- Modify: `$P/ui/window.py` (section `installed`)
- Test: `tests/test_installed_view.py` (GTK)

**Interfaces:**
- `InstalledView(store: InventoryStore, jobs: JobController, *, on_open_entry: Callable[[Entry], None], on_action: Callable[[Entry, str], None])`
- `EntryRow(entry: Entry, buttons: list[ButtonSpec], status: str, hint: str)`
- `LibrariesPage(entries: list[Entry])`: `Gtk.ListView`, with a search entry using `texts.fold`.
- Layout:
  - header title: `Adw.ViewSwitcher` over two `Adw.ViewStack` pages, "Your apps"/"Ứng dụng của bạn" and "System"/"Hệ thống";
  - end of the header: a search toggle ("Search this computer") and a menu button "Filter" (filters and sorts as radio items);
  - start of the header: "Refresh" (`store.load(ram=True)`).
- Sections in `model.SECTIONS` order, through `common.section(title, listbox, hint=count)`.
- The libraries section is one row with the count and size, and a "View" button. Rows in `LibrariesPage` have no buttons; clicking one opens its details.
- The services section hides `rowmodel.quiet_service_ids` until its last row, "Show stopped services too" ("Hiện cả dịch vụ đang tắt"), is clicked.
- Below 720 sp, row buttons fold into one menu button.
- States:
  - loading: spinner and "Looking at what this computer has…";
  - no match: status page "Nothing matches";
  - scan error: status page with "Try again".

- [ ] **Step 1: Write the failing tests** (`scan.json` fixture loaded into a fake store)
  - `test_yours_tab_sections_in_order`.
  - `test_system_tab_has_libraries_row_with_count`.
  - `test_filter_updates_only`.
  - `test_locked_row_has_no_remove_button`.
  - `test_busy_job_desensitizes_buttons`.
  - `test_stopped_services_behind_button`.
- [ ] **Step 2: Run.** Expected: FAIL or skip.
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run** → PASS. `make run`: check both tabs, filters and the narrow window.
- [ ] **Step 5: Commit.** `git commit -m "Installed list: your apps and the system, with filters and the libraries list"`

### Task 19: Entry page, services, autostart, logs, removal

**Files:**
- Create: `$P/ui/entry_detail.py`, `$P/ui/dialogs.py`
- Modify: `$P/ui/window.py`: an `_entry_action(entry, action)` that maps actions to job steps, as below
- Test: `tests/test_entry_actions.py` (non-GTK: the mapping function), `tests/test_entry_detail.py` (GTK)

**Interfaces:**
- `entry_steps(entry: Entry, action: str, *, apt_updates: dict[str, UpdateInfo], plan: RemovalPlan | None) -> list[tuple[str, list[str]]] | str`. It lives in `rowmodel.py` (add it there), so it is testable without GTK. A returned string means a user-level action: `"user-flatpak"`, `"user-appimage"` or `"user-service"`.
  - update:
    - apt → `[("pkg-upgrade", packages_to_upgrade)]`;
    - system Flatpak → `[("flathub-update", [id])]`;
    - Zalo → `[("recipe-reinstall", ["zalo-full"])]`.
  - reinstall:
    - catalog recipe → `recipe-reinstall`;
    - catalog apt or deb → `pkg-reinstall` with the entry's packages;
    - system Flatpak → `flathub-reinstall`;
    - catalog web → `[("install", [id])]`.
  - remove:
    - catalog → `[("remove", [catalog id])]`;
    - deb → `[("pkg-remove", plan.all_packages)]`;
    - system Flatpak → `flathub-remove`.
  - service verbs:
    - system scope → `[("service", [verb, unit])]`;
    - user scope → `"user-service"`.
- `EntryDetailPage(entry, *, inventory: Inventory, on_action, on_service, on_autostart, on_logs)`, with these parts:
  - header: icon 64, name, explanation, `kind_sentence`, and the buttons from `row_buttons` plus "Open";
  - "On this computer": a boxed list from `detail_facts`, with "Your data" for Flatpak and Zalo filled lazily;
  - "Service", per unit:
    - the status word from `unit_status`, and "Running since 9:02 today" from `unit_details`;
    - "Stop"/"Start" and "Restart";
    - an `Adw.SwitchRow` "Start with the computer";
    - a "Logs" row with a "View logs" button;
    - locked units show "Needed by the system" and `rowmodel.lock_sentence`, no switch, and only "Start" when stopped (the helper allows nothing else);
    - a failed unit shows "Bị lỗi" in red with `rowmodel.failure_sentence(unit.result)`;
    - "Stop" and the switch turning off ask first when `rowmodel.service_warning` returns a sentence;
  - "Start at login": switch rows; locked ones are insensitive, with subtitle "Needed by the system";
  - "Details": a collapsed `Adw.ExpanderRow` with packages and versions, units, autostart files, paths and the Flatpak id, in monospace.
- `dialogs.py`:
  - `confirm_removal(parent, text: DialogText, on_yes)`: `Adw.AlertDialog` with "Cancel" and a destructive "Remove"; a refusal has only "OK".
  - `show_logs(parent, title, lines, *, on_as_admin: Callable | None)`: monospace, "Copy", and "View as administrator" when `on_as_admin` is set.
- Removal flow:
  1. `protected.plan_removal` runs in a thread.
  2. `rowmodel.removal_dialog` builds the text.
  3. If confirmed, the job starts.
  4. When the job ends, `store.load(updates="local")` runs and a toast shows "Removed nginx." / "Updated Zalo." / "Reinstalled …".
  5. A failure opens an `Adw.AlertDialog` with `problem.failure_text`, "Details" and "Ask for help" (the existing `_ask_for_help`).

- [ ] **Step 1: Write the failing tests**
  - `test_entry_steps_update_apt_flatpak_zalo`.
  - `test_entry_steps_reinstall_kinds`.
  - `test_entry_steps_remove_uses_plan_list`.
  - `test_entry_steps_user_scope_strings`.
  - GTK tests:
    - `test_service_section_for_nginx`: status and buttons present;
    - `test_locked_service_has_no_stop_and_no_switch`;
    - `test_stopping_firewall_asks_first`;
    - `test_autostart_switch_calls_back`.
- [ ] **Step 2: Run.** Expected: FAIL.
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run** → PASS. `make run` with the fake helper: remove, reinstall and service actions show progress, and the toasts appear.
- [ ] **Step 5: Commit.** `git commit -m "App page with service control, autostart switches, logs and safe removal"`

### Task 20: Cập nhật page

**Files:**
- Create: `$P/ui/updates.py`
- Modify: `$P/ui/window.py` (section `updates`)
- Test: `tests/test_updates_view.py` (GTK), plus `updates_steps` tests in `tests/test_rowmodel.py`

**Interfaces:**
- `updates_steps(view: UpdatesView, *, only: Entry | None = None) -> list[tuple[str, list[str]]]`, in `rowmodel.py`: one `("batch", [...])` step with `pkg-upgrade=<name>` for every apt package, `flathub-update=<id>` for every system Flatpak, and `recipe-reinstall=zalo-full` if Zalo has an update. User Flatpaks are updated outside the helper (`useractions.flatpak_user`). `only` limits the step to one entry's items.
- A package the helper reports as `would-remove` gets the row sentence "Needs updating through the Update Center." (vi "Cần cập nhật qua Trung tâm cập nhật.").
- `UpdatesPage(store, jobs, *, on_open_tool: Callable[[str], None])` (named `...Page` so it does not clash with the data class `updates.UpdatesView`):
  - intro: "The computer still updates itself in the background, as before. Here you update right away, without waiting.";
  - "Last checked at 9:12 today."; if `refresh_needed`, also "The software list is more than a day old. Refreshing it needs the administrator password.";
  - section "Updates available":
    - hint button "Update all" (`suggested-action`);
    - app rows "Version 26.11.20 is out; this computer has 26.10.11.";
    - a "System parts" row "126 parts, about 310 MB to download." with "View";
    - when `view.caramos_update`, a "CaramOS" row "A new version is out. It installs through the Update Center." with "Open the Update Center";
    - "The Linux kernel and graphics drivers update through the Update Manager." when anything was left out;
  - section "Updated recently": day rows (`texts.day_text`) with "Zalo 26.11.20, LibreOffice 24.8.3 and 42 system parts."; empty: "Nothing was updated in the last 30 days.";
  - "Check again": if `refresh_needed`, the job `[("apt-refresh", [])]` runs first; then `store.load(updates="network")`.
  - The first time the section opens in a window, it runs `store.load(updates="network")` once (no password; Zalo still at most every 6 h). Before that, the sidebar count uses local data only (spec 7.11).
- `SystemUpdatesPage(view: UpdatesView, on_update: Callable[[list[str]], None])`: one row per package (name, old, new), each with "Update", and "Update all".

- [ ] **Step 1: Write the failing tests**
  - `test_updates_steps_one_batch_with_apt_flatpak_zalo`.
  - `test_updates_steps_skip_excluded_and_update_center`.
  - GTK tests:
    - `test_page_lists_rows_and_caramos_row`;
    - `test_check_again_refreshes_apt_only_when_old`: age 30 h → `apt-refresh` started; age 2 h → not.
- [ ] **Step 2: Run.** Expected: FAIL.
- [ ] **Step 3: Implement.** The CaramOS row opens `Gio.DesktopAppInfo.new("caramos-update-center.desktop")`.
- [ ] **Step 4: Run** → PASS. `make run`.
- [ ] **Step 5: Commit.** `git commit -m "Updates page with update all and the recent history"`

### Task 21: Cài giống máy này UI and double-click

**Files:**
- Create: `$P/ui/applist_page.py`, `usr/share/mime/packages/caramos-app-center.xml` (`application/x-caramos-apps`, glob `*.caramos-apps`, subclass of JSON, comment vi/en), `usr/share/applications/caramos-app-center-app-list.desktop` (`NoDisplay=true`, `MimeType=application/x-caramos-apps;`, `Exec=caramos-app-center --app-list %f`)
- Modify: `$P/ui/app.py` (`--app-list FILE` and the `open-app-list` action, like `--windows-file`), `$P/ui/window.py` (the menu actions `win.export-list` and `win.import-list`), `debian/install` (both new files)
- Test: `tests/test_applist_ui.py` (non-GTK: argparse and desktop/MIME files; GTK: the plan page)

**Interfaces:**
- `export_dialog(parent, entries)`: `Gtk.FileDialog.save` with `applist.file_name(today)`; writes JSON with indent 2. Toast "Saved a list of %d apps."
- `ImportPage(plan: ImportPlan, app_list: AppList, catalog, *, on_install, on_cancel)`:
  - "This list comes from a CaramOS %s computer (%s), exported on %s.";
  - sections "Will be installed" (check rows, hint "%d apps, about %s"), "Already on this computer", "Cannot be installed" (each row with its reason sentence);
  - the size in the hint adds catalog `size_mb`, Flathub download sizes (`flathub.fetch_app`) and apt download sizes (`inventory --apt-sizes`), all fetched in the background. While any is unknown, the hint shows only "%d apps";
  - reason sentences: "Not in this computer's software sources." for `not-in-archive`, "Installing it would remove part of the system." for `would-remove`, "The App Center does not know this app." for `unknown-app`;
  - button "Install %d apps".
- Install:
  - catalog apps with warnings are asked first (`ask_before_install`);
  - then one job with the step from `applist.import_step` (one `batch` run, so one password);
  - an import progress page shows one row per item; the done page lists what failed.

- [ ] **Step 1: Write the failing tests**
  - `test_app_list_argument`.
  - `test_mime_and_desktop_files`.
  - GTK: `test_import_page_sections_and_button_label`.
- [ ] **Step 2: Run.** Expected: FAIL.
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run** → PASS. `make run`: export, then import the same file → everything shows under "Already on this computer".
- [ ] **Step 5: Commit.** `git commit -m "Export an app list and install from one, also by double-clicking the file"`

### Task 22: Translations, design checks, packaging

**Files:**
- Modify:
  - `Makefile` and `tests/test_i18n.py`: `UI_SOURCES` gains `$P/rowmodel.py` and `$P/texts.py`;
  - `po/caramos-app-center/vi.po` and the `.pot` (`make pot`);
  - `tests/test_app_center_design.py`;
  - `debian/control`: `python3-apt` in `Depends`; the description covers the four sections in plain words;
  - `README.md`;
  - `debian/changelog`: `make changelog VERSION=1.0.0`, then write the entries.

**Steps:**
- [ ] **Step 1: Write the failing design test** `test_new_strings_follow_design`:
  - no vi msgstr contains "·";
  - no vi msgstr contains gói, PPA, systemd, unit, daemon, dependency, migration or repository, except msgids in the test's `DETAILS_ALLOWED` set (strings shown only inside "Chi tiết");
  - `add_css_class` values in the new UI files are within `{"tinted", "suggested-action", "destructive-action", "flat", "dim-label", "success", "error", "monospace", "navigation-sidebar", "boxed-list", "heading", "caption", "paragraph", "secondary-text", "title-1", "title-2", "title-3", "title-4", "pill"}`, and `pill` appears only on status pages.
- [ ] **Step 2: Run.** `$UT 'test_app_center_design.py'` and `$UT 'test_i18n.py'`. Expected: FAIL (untranslated strings).
- [ ] **Step 3: Translate.** Run `make pot`, then write every Vietnamese msgstr. Use the spec's exact copy where it gives one, e.g.:
  - "Máy vẫn tự cập nhật ngầm như trước. Ở đây bạn cập nhật ngay, không phải chờ."
  - "Cần cho hệ thống"
  - "Chạy ngầm, không có cửa sổ"
  - "Dịch vụ này chạy ngầm, không có cửa sổ. Bạn dùng nó qua trình duyệt, qua ứng dụng khác, hoặc qua tệp cấu hình."
  - "Danh sách phần mềm đã cũ hơn một ngày. Làm mới cần mật khẩu quản trị."
  - "Tệp này không phải danh sách ứng dụng của CaramOS"
  - "Gỡ %s sẽ kéo theo %s, phần CaramOS cần để chạy. App Center không gỡ, máy không thay đổi gì."
  - "%s do CaramOS thêm qua bản cập nhật. Một bản cập nhật sau có thể cài lại nó."

  One action keeps one name through the whole flow (spec 7.6): Cài đặt / Đang cài… / Đã cài; Cập nhật / Đang cập nhật… / Đã cập nhật; Gỡ / Đang gỡ… / Đã gỡ; Cài lại / Đang cài lại… / Đã cài lại. Keep the spoken style and avoid translationese.
- [ ] **Step 4: Run.** `make test` → PASS. Then `make build`: the `.deb` is built and `lintian`-clean like before.
- [ ] **Step 5: Commit.** `git commit -m "Vietnamese texts and packaging for App Center 1.0"`

### Task 23: Machine checks, screenshots, PR, release question [coordinator]

- [ ] **Step 1: Install the built `.deb`** on snapshots of fresh `caram1.5.4` and `caramxfce1.5.4` (`STATS=no`). Run the spec section 8 checklist, item by item:
  - placement of the examples;
  - nginx through "Install from a list": service actions, logs as admin and as a normal account, removal with `nginx-common`, `/etc/nginx` kept;
  - locked refusals;
  - Zalo downgraded to 26.10.11, then updated;
  - an old apt package and an old Flatpak; "Update all"; history;
  - Krita install and remove; a no-Flathub app; Zalo found as the catalog app;
  - autostart off across logout and login;
  - offline behaviour.
- [ ] **Step 2: Measure on a 2 GB VM** (`virsh setmaxmem`/`setmem`):
  - scan time (`time python3 -m caramos_app_center.inventory --updates local > /dev/null`) under 3 s;
  - App Center RSS/PSS with Đã cài open, against 0.7.3 on the same VM: at most +30 MB.

  Fix what fails in the owning task's files, with a test.
- [ ] **Step 3: Owner review of the lock list.** Send `protected.json` to the owner as a readable list (vi), with what each lock protects (spec 7.7: "Chủ dự án xem lại danh sách này"). Apply the changes the owner asks for.
- [ ] **Step 4: Note for migration authors.** Open a small docs PR in the CaramOS repo, where its docs explain how to write caramos-ota migrations (find the place with `git grep -il migration -- docs packages/caramos-ota/*.md`). Add the spec 7.7 note: a migration that touches a package that was already installed must cope with the package being gone; it reinstalls it or skips it, and never fails. Docs only; no caramos-ota code change.
- [ ] **Step 5: Screenshots.** Every section, light and dark, wide and narrow, both editions. Push them to the `pr-screenshots` orphan branch; raw URLs pinned to the commit SHA.
- [ ] **Step 6: Open the PR.** Push the branch and open a PR in `VN-Linux-Family/CaramOS-app-center`. The body starts with "## Tóm tắt (tiếng Việt)", carries the screenshots, ends with the Claude Code line, and has no session links. Wait for every check to be green (`gh pr checks --watch`), then merge.
- [ ] **Step 7: Ask the owner before tagging `v1.0.0`.** After the yes:
  - `make release VERSION=1.0.0`, push the tag, check the signed `latest.json`;
  - check one VM picks it up through the OTA's daily App Center update;
  - then follow the CaramOS release process: a PR moving the submodule pointer in the CaramOS repo, the landing page notes, the GitHub release text, and unikorn.
