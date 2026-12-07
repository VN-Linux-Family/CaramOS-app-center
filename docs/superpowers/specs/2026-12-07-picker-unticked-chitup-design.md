# App Center 1.1: nothing preselected, collapsible groups, CHITUP Office

Approved by the owner on 2026-12-07 (answers in the session: "Xếp thứ 2, ghi là của người việt, kích hoạt miễn phí
1 máy như mô tả"; apps explorer = apps.vietnamlinuxfamily.net; "Xong là phát hành").

## Why

The owner looked at the Suggestions page of App Center 1.0 and wants it neutral: the person opts in, nothing is
ticked for them. Every app is a square check box, also in the office group, and each group folds so the page starts
short and the person opens the groups they care about. The owner also wants a Vietnamese office suite, CHITUP Office,
offered next to the others and listed on the VNLF app site.

## Goals

1. **Nothing preselected.** Every catalog step takes any number of apps (`"choice": "multi"`), has `"default": []`
   and no `"allow_none"`. The office step's subtitle no longer says "pick one".
2. **Square check boxes only.** No radio buttons and no "Not now" row on the Suggestions page.
3. **Collapsible groups.** Each step is one row that folds, collapsed when the page opens. The folded row shows the
   step title, how many apps it has, and how many are ticked once any are. Opening it shows the subtitle, the app rows
   and the step's "more on the app site" link, as today. Links that open the App Center on one app
   (`caramos-app://install/`, the .exe page, the Start Menu entry) keep their own page, unchanged.
4. **The Install bar** stays at the bottom, unchanged: with nothing ticked it says "No apps selected" and its button
   is "Done", which ends the first run without installing, as today.
5. **CHITUP Office** in the catalog, 2nd in the office step (ONLYOFFICE, CHITUP Office, WPS Office, LibreOffice):
   - described as an office suite made by Vietnamese people, offline, documents, spreadsheets, slides and PDF, opens
     DOC/DOCX/XLSX/PPTX; free for personal use with activation on 1 computer; closed source; the company price is not
     announced yet; new (Linux build 0.8.0 from 27/11/2026). No "recommended" badge (ONLYOFFICE keeps it).
   - installed by a recipe from the vendor's HTTPS download (`https://office-s1.chitup.com/CHITUP-OFFICE-LINUX.AppImage`,
     the newest build, like the Chrome and Zoom recipes), with a menu launcher and the App Center's own icon; removed by
     the same recipe. Reinstall fetches the newest build.
   - the App Center sees it as installed (a new catalog detection kind for a file path), Installed lists it under its
     catalog name, and Find apps finds it (the catalog is searched first).
6. **The VNLF app site** (apps.vietnamlinuxfamily.net, repo VN-Linux-Family/apps-vietnamlinuxfamily) lists CHITUP
   Office in Office with a button to the vendor's download page, and the alternatives of Microsoft Office (Word, Excel,
   PowerPoint) include it. Done by a D1 migration in a PR, then deployed like PR #2.
7. Release as App Center **1.1.0** right after the PR is green and merged.

## Non-goals

- No update detection for CHITUP: its download URL has no version. Reinstall gets the newest build.
- No SHA-256 pin: the vendor publishes none for Linux. The recipe checks that the download is an ELF AppImage of a
  sane size, as far as the Chrome and Zoom recipes check their packages.
- No caramos-ota change. No change to the other three sections.

## Anti-goals

- Anything ticked by default, anywhere on the Suggestions page.
- Calling CHITUP "recommended" or hiding that it is closed source, new, and activated per computer.

## Approaches

- **Groups as `Adw.ExpanderRow`s** (picked): libadwaita's own folding row, already used for "Details" in dialogs; the
  app rows go inside it. Keeps the page one list per group, works at 720 px, keyboard and screen readers come free.
- A custom header button that shows/hides a box: more code, same result.
- One page per step (the old wizard): the owner asked for folding groups on one page.

## Left to the builder

The exact folded-row wording (Vietnamese first, spoken), the icon for CHITUP (from the vendor's own artwork, as for the
other closed apps), where the AppImage lives (`/opt/chitup-office/`), and the D1 rows' exact fields.
