# App Center 1.1 (nothing preselected, folding groups, CHITUP Office) Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** The Suggestions page ticks nothing, uses only square check boxes and folds each group; CHITUP Office is offered 2nd in Office and listed on the VNLF app site; released as App Center 1.1.0.

**Architecture:** Catalog data changes (every step multi, no defaults) plus a new catalog detection kind `appimage`; a Python recipe installs the vendor's AppImage under /opt; the wizard puts each step in an `Adw.ExpanderRow`; the app site gets a D1 migration.

**Tech Stack:** Python 3.12, GTK 4 + libadwaita 1.5 (PyGObject), unittest, debhelper; apps site: Cloudflare Workers + D1 (SQLite), wrangler.

**Spec:** `docs/superpowers/specs/2026-12-07-picker-unticked-chitup-design.md` (owner approved 2026-12-07). Read it first.

## Tóm tắt (tiếng Việt)

Năm việc. (1) Danh mục: không chọn sẵn gì, mọi nhóm chọn nhiều, thêm CHITUP Office thứ 2 nhóm Văn phòng. (2) Cách cài CHITUP: tải AppImage từ chitup.com vào /opt, có lối tắt trong menu, gỡ được; mục Đã cài nhận ra nó. (3) Trang Gợi ý: mỗi nhóm một dòng gập lại, mở ra mới chọn; bản dịch và ghi chú 1.1.0. (4) Trang apps.vietnamlinuxfamily.net: thêm CHITUP và đưa vào danh sách thay cho Microsoft Office. (5) Thử trên máy ảo hai bản, ảnh chụp, PR, phát hành.

## Global Constraints

- App Center version `1.1.0`. No caramos-ota change.
- CHITUP: catalog id `chitup-office`, name `CHITUP Office`, office step order `["onlyoffice", "chitup-office", "wps-office", "libreoffice"]`, no `badge`.
- CHITUP download URL `https://office-s1.chitup.com/CHITUP-OFFICE-LINUX.AppImage` (HTTPS only); installed file `/opt/chitup-office/CHITUP-Office.AppImage`; launcher `/usr/share/applications/chitup-office.desktop`; icon `/usr/share/caramos-app-center/icons/chitup-office.svg`.
- Every catalog step: `"choice": "multi"`, `"default": []`, no `"allow_none"` key.
- Copy is Vietnamese first, spoken, no marketing words; CHITUP is never called recommended; its card says it is made by Vietnamese people, free with activation on 1 computer, closed source, new.
- GTK tests, `make test`, `make build` run only through `/tmp/claude-1001/-home-dungleviet-Documents-CaramOS/7fcec692-0b55-4439-920f-d4de90fcfa16/scratchpad/dc-harness/env-run.sh <cmd>`. Never DISPLAY=:0. Non-GTK runs: `env -u DISPLAY -u WAYLAND_DISPLAY PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=usr/lib/python3/dist-packages python3 -W error -m unittest discover -s tests -p '<file>'`.
- Tests must pass in any time zone and without GTK typelibs (CI is Ubuntu, UTC, no GTK): GTK test classes skip when Gtk 4/Adw 1 are missing.
- Commits: one plain English sentence, blank line, exactly `Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>`. No other trailer. `git add` by name, no `git stash`, no push.

## Review Focus

1. The vendor URL answers with an HTML page or a cut-off file instead of the AppImage → the recipe refuses, says so, and leaves no launcher pointing at a missing file (Task 2 test).
2. Reinstall while CHITUP is open → the new file replaces the old one atomically (temp file + `os.replace`), the running copy keeps working (Task 2 test).
3. Half-installed machine (launcher there, AppImage gone, or the reverse) → remove cleans both and succeeds; the App Center calls it installed only when the AppImage file is there (Task 1 and Task 2 tests).
4. An account that ticked or unticked suggestions under 0.7.3/1.0 (picker memory file present) → nothing is ticked anyway (Task 1 test).
5. 720 px window → a folded group's title and summary wrap instead of being cut off (Task 3 test).

---

### Task 1: Catalog — nothing preselected, CHITUP entry, `appimage` detection

**Files:**
- Modify: `usr/share/caramos-app-center/catalog.json`
- Create: `usr/share/caramos-app-center/icons/chitup-office.svg` (from `/tmp/claude-1001/-home-dungleviet-Documents-CaramOS/7fcec692-0b55-4439-920f-d4de90fcfa16/scratchpad/dl-chitup/logo.svg`, the vendor's own logo: copy the three paths unchanged, set `viewBox="-9.5 0 1228 1228"` and `width="1228" height="1228"` so it is square)
- Modify: `usr/lib/python3/dist-packages/caramos_app_center/catalog.py` (`DETECT_KEYS`, detect validation)
- Modify: `usr/lib/python3/dist-packages/caramos_app_center/detect.py` (`is_installed`)
- Test: `tests/test_app_center_catalog.py`, `tests/test_app_center_logic.py` (or wherever `default_selection` / `is_installed` are tested now), and any test that relied on the old defaults

**Interfaces:**
- Produces: `DETECT_KEYS` gains `"appimage"`; a catalog app may have `"detect": {"appimage": "/opt/<dir>/<Name>.AppImage"}` (alone in `detect`, path under `/opt/`, ending `.AppImage`); `detect.is_installed(...)` is True exactly when that path is a regular file. Task 2 reads `app.detect["appimage"]`.

- [ ] **Step 1: Write the failing tests**

```python
def test_every_step_takes_any_number_and_ticks_nothing(self) -> None:
    raw = json.loads(CATALOG_PATH.read_text())
    for step in raw["steps"]:
        self.assertEqual(step["choice"], "multi", step["id"])
        self.assertEqual(step["default"], [], step["id"])
        self.assertNotIn("allow_none", step, step["id"])
    self.assertEqual(default_selection(load_catalog(), set(), unticked={"onlyoffice"}),
                     {step.id: set() for step in load_catalog().steps})

def test_chitup_office_is_second_in_office(self) -> None:
    catalog = load_catalog()
    self.assertEqual(catalog.step("office").apps, ("onlyoffice", "chitup-office", "wps-office", "libreoffice"))
    app = catalog.app("chitup-office")
    self.assertEqual((app.name, app.method, app.recipe, app.badge), ("CHITUP Office", "recipe", "chitup-office", ""))
    self.assertEqual(app.detect, {"appimage": "/opt/chitup-office/CHITUP-Office.AppImage"})
    self.assertEqual(app.licence_class, "freeware")
    self.assertTrue((DATA / "icons/chitup-office.svg").is_file())

def test_appimage_detection_needs_a_path_under_opt_alone(self) -> None:
    # rejected: {"appimage": "/usr/local/bin/X.AppImage"}, {"appimage": "/opt/x/x.deb"},
    #           {"appimage": "/opt/x/X.AppImage", "deb": "x"}  -> CatalogError
    ...

def test_an_appimage_app_is_installed_only_when_its_file_is_there(self) -> None:
    # tmp file present -> True; missing -> False (a launcher alone does not count)
    ...
```

Use the catalog/accessor names the existing tests already use (`load_catalog`, `catalog.app`, the step lookup, `App` fields); adapt the snippets to them, keep the assertions.

- [ ] **Step 2: Run and see them fail**

Run: `env -u DISPLAY -u WAYLAND_DISPLAY PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=usr/lib/python3/dist-packages python3 -W error -m unittest discover -s tests -p 'test_app_center_catalog.py'`
Expected: the new tests FAIL (office is `single`, no `chitup-office`, unknown detect key).

- [ ] **Step 3: Implement**

- `catalog.json`: every step `"choice": "multi"`, `"default": []`, remove `"allow_none"`. Office subtitle: vi `"Soạn văn bản, bảng tính và trình chiếu. Chọn bộ bạn muốn, sau này cài thêm bộ khác cũng được."`, en `"Documents, spreadsheets and presentations. Pick the suites you want; you can add others later."`.
- CHITUP entry, placed after `onlyoffice` in `apps`: `"category": "office"`, `"icon": "chitup-office.svg"`, `"size_mb": 180`, `"website": "https://chitup.com/"`, `"install": {"recipe": "chitup-office"}`, `"detect": {"appimage": "/opt/chitup-office/CHITUP-Office.AppImage"}`, and:
  - summary: vi `"Bộ văn phòng của người Việt: văn bản, bảng tính, trình chiếu và PDF"`, en `"An office suite made in Vietnam: documents, spreadsheets, slides and PDF"`
  - pros: vi `["Của người Việt làm, chạy không cần mạng, không cần tài khoản", "Văn bản, bảng tính, trình chiếu và PDF trong một ứng dụng", "Mở được tệp DOC, DOCX, XLSX, PPTX"]`, en `["Made in Vietnam, works offline, no account needed", "Documents, spreadsheets, slides and PDF in one app", "Opens DOC, DOCX, XLSX and PPTX files"]`
  - cons: vi `["Còn mới: bản cho Linux 0.8.0 ra ngày 27/11/2026", "Mã nguồn đóng; mỗi máy kích hoạt miễn phí cho cá nhân", "Chưa công bố giá cho doanh nghiệp"]`, en `["New: the Linux version 0.8.0 came out on 27/11/2026", "Closed source; free activation for personal use, per computer", "No price for companies announced yet"]`
  - licence: `{"class": "freeware", "note": {"vi": "Của người Việt làm. Miễn phí cho cá nhân, kích hoạt cho 1 máy. Mã nguồn đóng; giá cho doanh nghiệp chưa công bố.", "en": "Made in Vietnam. Free for personal use, activated on 1 computer. Closed source; the price for companies is not announced yet."}}`
- `catalog.py`: `DETECT_KEYS = ("deb", "zalo_flavour", "file", "not_file", "appimage")`; `appimage` must be alone (like `zalo_flavour`), a `str` starting `/opt/` and ending `.AppImage`; keep the `/etc/` rule for `file`/`not_file`.
- `detect.py` `is_installed`: `appimage` → `Path(detect["appimage"]).is_file()`.
- Fix tests that asserted the old defaults (office `single` with `onlyoffice`, preticked Chrome/Zalo/fonts/VLC) to the new data; do not delete coverage of `single`/`allow_none` in `catalog.py` validation or the wizard: the schema keeps them, the shipped catalog no longer uses them.

- [ ] **Step 4: Run the catalog, logic and picker-memory tests**

Run the Step 2 command for `test_app_center_catalog.py`, `test_app_center_logic.py`, `test_picker_memory.py`, `test_app_center_licence.py`, `test_app_center_names.py`.
Expected: OK.

- [ ] **Step 5: Commit**

---

### Task 2: CHITUP recipe, and Installed sees catalog AppImages

**Files:**
- Create: `usr/share/caramos-app-center/recipes/chitup-office` (Python 3, executable, same shape as `recipes/exelearning` / `recipes/zalo-full`: module docstring, `main(argv)`, `say()`, importable by tests)
- Modify: `usr/lib/python3/dist-packages/caramos_app_center/classify.py` (`catalog_groups`: `group.appimage = detect["appimage"]` when present, next to the Zalo case)
- Modify: `usr/lib/python3/dist-packages/caramos_app_center/inventory.py` (`file_sizes()` also stats every catalog app's `detect["appimage"]`)
- Test: `tests/test_chitup_office_recipe.py` (new), `tests/test_classify.py`, `tests/test_inventory.py`

**Interfaces:**
- Consumes: Task 1's `detect["appimage"]`.
- Produces: `recipes/chitup-office install|remove`, exit 0 on success, non-zero with a one-line reason on stderr otherwise. Constants `URL`, `APPIMAGE = Path("/opt/chitup-office/CHITUP-Office.AppImage")`, `LAUNCHER = Path("/usr/share/applications/chitup-office.desktop")`, `MIN_BYTES = 50 * 1024 * 1024`, `MAX_BYTES = 1024 * 1024 * 1024`. Functions tests call: `check_appimage(path: Path) -> None` (raises `RecipeError`), `install(fetch=download) -> None`, `remove() -> None`, with module-level paths patchable.

- [ ] **Step 1: Write the failing tests** (`tests/test_chitup_office_recipe.py`, temp dirs for `/opt` and the launcher, a fake `fetch` writing bytes)

```python
ELF_APPIMAGE = b"\x7fELF" + b"\x02\x01\x01\x00" + b"AI\x02" + b"\x00" * 64   # ELF64 + AppImage type-2 magic at offset 8

def test_installs_the_appimage_and_a_launcher_with_the_app_center_icon(self): ...
    # file mode 0o755 at APPIMAGE; launcher has Name=CHITUP Office, Exec=<APPIMAGE> %F,
    # Icon=/usr/share/caramos-app-center/icons/chitup-office.svg, Categories=Office;, Terminal=false; no MimeType line
def test_refuses_an_html_page_and_installs_nothing(self): ...          # b"<!DOCTYPE html>..." -> RecipeError, no APPIMAGE, no LAUNCHER
def test_refuses_a_file_too_small_or_too_big(self): ...               # < MIN_BYTES / > MAX_BYTES
def test_reinstall_replaces_the_file_atomically(self): ...            # old inode stays readable through an open fd; os.replace used
def test_remove_cleans_a_half_installed_machine(self): ...            # launcher without file, file without launcher: both gone, exit 0
def test_download_is_https_only(self): ...                            # URL starts with https://
```

The size check in tests patches `MIN_BYTES` small rather than writing 50 MB.

- [ ] **Step 2: Run and see them fail**

Run: the non-GTK command with `-p 'test_chitup_office_recipe.py'`. Expected: FAIL (no recipe).

- [ ] **Step 3: Implement the recipe**

- Download with `urllib.request` over HTTPS to a temp file in `/opt/chitup-office/` (created 0755), with `say()` progress lines like the other Python recipes, timeout, then `check_appimage`: size within bounds, bytes 0–3 `\x7fELF`, bytes 8–10 `AI\x02`. Then `chmod 0o755` and `os.replace` onto `APPIMAGE`; write the launcher last (so a failure never leaves a launcher). Clean the temp file on any failure.
- `remove`: delete `LAUNCHER` and `APPIMAGE` if present, then the directory if empty; exit 0.
- No SHA-256 (the vendor publishes none); say so in the docstring, as the Chrome and Zoom recipes trust their vendor's HTTPS download.

- [ ] **Step 4: classify + inventory**

Test first in `test_classify.py`: a catalog app with `detect {"appimage": "/opt/chitup-office/CHITUP-Office.AppImage"}` installed and a launcher whose Exec runs that path → one `catalog:chitup-office` entry carrying `appimage` and the file size as disk; no separate `appimage:` entry. Then implement.

- [ ] **Step 5: Run** `test_chitup_office_recipe.py`, `test_classify.py`, `test_inventory.py` (non-GTK command). Expected: OK.

- [ ] **Step 6: Commit**

---

### Task 3: Folding groups on the Suggestions page, translations, 1.1.0

**Files:**
- Modify: `usr/lib/python3/dist-packages/caramos_app_center/ui/wizard.py` (`_section`, `__init__`, `_on_row_activated`)
- Modify: `usr/lib/python3/dist-packages/caramos_app_center/ui/rows.py` only if `ChoiceRow`/`InstalledRow` need to activate inside an `Adw.ExpanderRow`
- Modify: `usr/lib/python3/dist-packages/caramos_app_center/plan.py` (new `group_summary`)
- Modify: `usr/lib/python3/dist-packages/caramos_app_center/ui/window.py` (pass the open groups when it rebuilds the picker with `keep_choices=True`)
- Modify: `usr/share/caramos-app-center/style.css` / `style-dark.css` only if needed
- Modify: `po/caramos-app-center/vi.po` (+ the .pot the Makefile regenerates), `debian/changelog`
- Test: `tests/test_app_center_logic.py` (`group_summary`), `tests/test_app_center_design.py` (GTK, skipped without GTK)

**Interfaces:**
- Consumes: Task 1 catalog.
- Produces: `plan.group_summary(total: int, selected: int, installed: int) -> str`; `WizardView(..., expanded: set[str] | None = None)`; `WizardView.expanded_steps() -> set[str]`.

- [ ] **Step 1: Write the failing tests**

```python
def test_group_summary(self):   # English and Vietnamese sessions (the i18n helpers the other text tests use)
    # en: (4,0,0) "4 apps"; (4,1,0) "4 apps, 1 selected"; (4,2,1) "4 apps, 1 installed, 2 selected"; (1,0,0) "1 app"
    # vi: (4,0,0) "4 ứng dụng"; (4,1,0) "4 ứng dụng, đã chọn 1"; (4,2,1) "4 ứng dụng, 1 đã cài, đã chọn 2"
```

GTK (in the GTK-guarded class of `test_app_center_design.py`, built with the real catalog and a fake `installed`):
- every step is one `Adw.ExpanderRow`, all collapsed when the page opens, titled with the step title, subtitle = `group_summary(...)`, `subtitle_lines == 0` and `title_lines == 0` (they wrap at 720 px);
- no `Gtk.CheckButton` on the page has a group (no radio buttons) and there is no "Not now" row;
- expanding a group shows the step subtitle, the "See more"/step link, and its app rows; activating an app row toggles its check box and the folded subtitle then says "1 selected";
- `WizardView(..., expanded={"office"})` opens only Office; `expanded_steps()` returns the open ones;
- Untick all unticks inside closed groups too.

- [ ] **Step 2: Run and see them fail** — `env-run.sh` + the unittest command for `test_app_center_design.py`; non-GTK command for `test_app_center_logic.py`.

- [ ] **Step 3: Implement**

- `group_summary`: pieces joined with ", ": total via `ngettext("%d app", "%d apps")`, then installed `", %d installed"` when > 0, then selected `", %d selected"` when > 0 (msgids exactly these; vi.po: `"%d ứng dụng"`, `", %d đã cài"`, `", đã chọn %d"`).
- Wizard: all steps' `Adw.ExpanderRow`s in one boxed list under the intro, in catalog order; inside each: first a non-activatable row with the step subtitle and its link (the current `link_label(...)`), then the app rows as today. Remove the per-step "Pick one"/"Pick as many as you like" hint. Update the group's subtitle in `_on_toggled` and after Untick all. Keep the bottom bar and its texts unchanged.
- Window: when it rebuilds the picker keeping choices, pass `expanded=self.wizard.expanded_steps()`.
- `debian/changelog`: new top entry `caramos-app-center (1.1.0) noble; urgency=medium` with bullets: the Suggestions page ticks nothing and has only check boxes; each group folds; CHITUP Office in Office (made in Vietnam, AppImage from chitup.com, free activation for 1 computer); the App Center sees catalog AppImages under /opt. Use `make changelog VERSION=1.1.0` if the Makefile has it, then write the bullets.
- vi.po: every new msgid translated; `msgfmt -c` clean.

- [ ] **Step 4: Run the full suite** — `env-run.sh make test`. Expected: `OK` (skipped=1 or the same skips as before). Then the non-GTK full run in `TZ=UTC` without DISPLAY: `OK` with GTK classes skipped.

- [ ] **Step 5: Commit**

---

### Task 4: CHITUP Office on apps.vietnamlinuxfamily.net

**Repo:** VN-Linux-Family/apps-vietnamlinuxfamily. Work in a new worktree of `/home/dungleviet/Documents/CaramOS/apps-vietnamlinuxfamily` at `origin/main` (branch `chitup-office`); never touch that main checkout's working tree. Local D1 test setup from PR #2: scratchpad `apps-alt/` (`devdb/`, `wrangler-state/`, `shoot.mjs`).

**Files:**
- Create: `backend/migrations/0004_chitup_office.sql`
- Modify: `backend/README`/migration notes only if the repo lists migrations to run

- [ ] **Step 1: Read** `backend/schema.sql` (apps, app_package_types, app_media, app_tags, categories) and `backend/migrations/0002_alternatives.sql` / `0003_alternatives_seed.sql` (software, software_names, alternatives, seed_rank), and how a non-Flathub app (e.g. slug `fcitx5-lotus`) is stored in the dev DB.

- [ ] **Step 2: Write the migration** (idempotent: `INSERT OR IGNORE`, lookups by slug, no hard-coded ids except the new app's):
- `apps`: slug `chitup-office`, name `CHITUP Office`, developer `CHITUP`, category = the Office category by slug, `website_url` `https://chitup.com/`, `download_url` `https://chitup.com/download/`, `flatpak_id` NULL, `install_command` NULL, licence text saying free for personal use and closed source, `short_desc` vi `"Bộ văn phòng của người Việt: văn bản, bảng tính, trình chiếu và PDF"` / en `"An office suite made in Vietnam: documents, spreadsheets, slides and PDF"`, description vi/en from Task 1's pros/cons and licence note, `user_id` = the same owner user the seed used for site-owned rows, `is_verified` as the seed does for curated apps.
- `app_package_types`: AppImage, if the table has such a value; `app_media`: the logo as the icon only if the schema stores icons by URL (`https://chitup.com/images/logo.svg`); otherwise none.
- `alternatives`: CHITUP Office as an alternative (is_same 0) of each Microsoft Office software present in the seed (Office, Word, Excel, PowerPoint: find their slugs in 0003), at `seed_rank` 2; in the same migration move those software's existing alternatives with `seed_rank >= 2` up by 1, so CHITUP is 2nd until votes reorder.

- [ ] **Step 3: Test locally**: apply 0004 to the local D1 copy twice (second run changes nothing), run the Worker + Pages locally as in PR #2, and screenshot `/apps/chitup-office` (or the app page route) and the alternatives page of Microsoft Word showing CHITUP 2nd. Save screenshots under `scratchpad/t24/apps-shots/`.

- [ ] **Step 4: Commit** (no push; the controller opens the PR and runs the remote migration after merge).

---

### Task 5: VM check, screenshots, PRs, release (controller)

- Build the .deb (`env-run.sh make build`), install on `caramxfce1.5.4b` and `caram1.5.4` (latest-release VMs).
- Picker: all groups folded, nothing ticked, check boxes only; open Office, tick CHITUP, Install → AppImage downloaded from the vendor, menu entry "CHITUP Office" opens, Installed lists it with disk size, Remove cleans it. Light/dark, 1280/720, both editions; screenshots to the CaramOS `pr-screenshots` branch.
- App Center PR (Vietnamese summary first, screenshots), CI green, merge; `make release VERSION=1.1.0` via env-run, push tag, verify signed latest.json, VM OTA pickup.
- Apps site PR, merge, `npx wrangler d1 execute vnlf-db --remote --file=migrations/0004_chitup_office.sql`, check the live pages (GET only).
- CaramOS submodule PR, landing note, GitHub release body, message to the Mkt session for unikorn.
