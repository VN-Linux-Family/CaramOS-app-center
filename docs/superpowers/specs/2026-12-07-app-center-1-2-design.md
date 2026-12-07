# App Center 1.2: fast Find apps, install progress everywhere, a right Updates count, less text, Full HD

The owner tested App Center 1.1.0 on 2026-12-07 and listed what is wrong (Vietnamese, verbatim):

> hiện tại đang load API từ apps về nó khá chậm ấy, biết là nó dùng worker rồi, nhưng đang bị siêu chậm, thứ 2 là load
> mấy cái icon về hiển thị cũng chậm, rồi khi đang cài ví dụ tôi đang cài vs code xong nhấn vào vs code thì lại thấy nút
> cài đặt chứ k phải cá process bar để cài, chỗ tìm ứng dụng danh mục thì dài ngoằng ra đó, nó không có được xịn như mấy
> cái app center khác, cái gợi ý quá nhiều chữ dư thừa - ví dụ mô tả caramos tải và cài ở chế độ nền làm gì, tìm ứng
> dụng thì bay qua bên tìm ứng dụng luôn chứ, không thấy phần dung cho giáo dục mà lại là tin học cho các em, lập
> trình, toán... -> vô nghĩa và không hợp lý. bên chỗ đã cài -> hệ thống mấy cái category cũng phải collasp được chứ,
> đang dài quá thể, cập nhật xong cái chỗ đến bên phải cập nhật cũng không có giảm số

and, the same evening:

> bạn chỉ test các app bạn làm ở chế độ màn hình độ phân giải thấp nên khi nhảy qua mấy màn hình full HD thì cái mới
> content ở giữ nó bé tý tẹo teo

The owner's standing instruction is to go ahead and ping when needed; the calls below marked "call" are the builder's
(Claude's) and were sent to the owner with the plan.

## What was measured (7/12, from Vietnam)

- Opening Find apps runs three API calls one after the other before anything draws: `/api/categories`, then
  `/api/apps?featured=1&limit=50` (always empty on the live site, 1.1 s), then `/api/apps/homepage` (183 KB). Then
  12 calls `?category=X&limit=1`, one after the other, only to show "N ứng dụng", while up to 50 threads fetch icons.
- Each call opens a new TLS connection: 0.2–0.4 s warm, about 1 s cold. The disk cache drops an answer after 1 h and
  then waits for the site again.
- Icons: 0.2–0.7 s each; 11 icons one by one 8.1 s, 8 at a time 0.5 s. Each icon is decoded at full size on the main
  thread (one site icon is a 175 KB PNG). Every return to Find apps rebuilds every row and decodes every icon again.
  `ApiCache.evict()` lists the whole cache folder after every write.
- Installing VS Code from Find apps moves the window to Suggestions (the install page). Find apps' rows and detail
  pages only look at what is installed, so VS Code's page shows "Cài đặt" while it installs. The job has no app ids
  and no percent (the sidebar shows a spinner).
- The Updates count only changes when a full scan ends (up to tens of seconds, longer with the network Flatpak
  check). When that check fails, the cached Flatpak list is kept unpruned, so an updated Flatpak stays counted.
  Installs from Suggestions and Find apps never rescan.
- At 1920x1080, maximized, every page is a 720 px column (`CONTENT_WIDTH`, `Adw.Clamp` with
  tightening_threshold = maximum_size) in a ~1660 px area. The window opens at 1080x760 whatever the screen.

## Goals

1. **Find apps opens at once.**
   - The window fetches the categories and the home picks in the background as soon as it opens (any section, when
     online), so Find apps usually has them before the person clicks it.
   - The browse page asks for the categories and the home picks at the same time. Each part draws as soon as its
     answer comes; one part failing does not hide the other.
   - Home picks: `featured=1` and `/api/apps/homepage` are asked in parallel; the featured list wins when it is not
     empty, as today.
   - No per-category count calls. The site's `/api/categories` gains `app_count` (apps site PR, below). Categories
     with `app_count` 0 are hidden, in the grid and in the dropdown. Without the field (an older site), all show.
   - Stale-while-revalidate disk cache: a cached answer is used at once up to 7 days old. When it is older than 1 h,
     the client asks the site again in the background. The page redraws only if the new answer differs. Search answers
     work the same way.
   - Requests ask for gzip. Size limits apply after decompression, and so do the redirect rules and the
     `install_command` removal of today.
   - API calls run on one shared pool of 4 threads, icon fetches on one pool of 6, instead of one thread per call.
   - The cache is evicted at most once a minute, not after every write.
2. **Icons show fast.**
   - Fetched on the icon pool in the order the rows are drawn.
   - Decoded off the main thread at the size shown times the scale factor.
   - Kept in memory, at most 500 textures by URL, so an icon is decoded once per session.
   - Coming back to Find apps no longer rebuilds the rows; install states change in place.
3. **An app being installed shows its progress wherever it appears.**
   - The job state names the apps it installs or removes (`app_ids`). This covers every install or removal: from
     Suggestions, Find apps, install links, the .exe page and app lists.
   - The picker's install page reports its overall percent to the job controller, so the sidebar's job bar shows a
     bar and a percent, not a spinner.
   - In Find apps, the row and the detail page of an app in the running job show "Đang cài… N%" (or "Đang gỡ…") with a
     progress bar in place of the button. When the job ends, they show the new state at once.
   - (call) Installing or removing from Find apps no longer moves the window to Suggestions. The person stays where
     they were. The sidebar's job bar opens the install page, and the result toast and the failure dialog stay as
     today.
4. **The Updates count goes down right after an update.**
   - When an update job ends, from the Updates page or from Installed, the rows that updated leave the Updates page
     and the sidebar count at once, before the rescan. Rows that failed stay.
   - Every install or removal (Suggestions, Find apps, links, app lists) is followed by a local rescan.
   - A failed network Flatpak check prunes the cached list with Flatpak's history, as the local mode does.
   - A job that ends while the window is hidden still rescans.
5. **Find apps categories are a compact grid.**
   - "Danh mục" is a grid of buttons (platform button style, 6 px radius). Each button shows a symbolic icon and the
     name, without a count.
   - 2 per row in a narrow window, up to 6 per row when wide, so 12 categories make 2 rows at Full HD.
   - Icons by slug (all present in the Tela-circle theme of CaramOS):

     | slug | icon |
     |---|---|
     | network | applications-internet-symbolic |
     | development | applications-development-symbolic |
     | graphics | applications-graphics-symbolic |
     | audiovideo | applications-multimedia-symbolic |
     | office | applications-office-symbolic |
     | game | applications-games-symbolic |
     | system | applications-system-symbolic |
     | education | applications-education-symbolic |
     | security | security-high-symbolic |
     | communication | chat-symbolic |
     | science | applications-science-symbolic |
     | utility | applications-utilities-symbolic |
     | any other | preferences-other-symbolic |

   - The header dropdown stays, for narrowing a search, without empty categories.
6. **Suggestions says less** (call: what goes).
   - The intro keeps the logo and the title "Chọn những ứng dụng bạn cần". These sentences go:
     - "CaramOS tải và cài ở chế độ nền…";
     - every group's subtitle and its "Xem thêm" link;
     - "Đề xuất cho hầu hết mọi người.";
     - the bar's "Gồm … dùng chung cho các ứng dụng từ Flathub, chỉ tải một lần.";
     - the second site link ("Không thấy ứng dụng bạn cần?").
   - The live-USB warning stays: it tells the person their apps will be lost.
   - One link, "Tìm ứng dụng khác", without the site name, opens Find apps with the search box focused.
   - Typing letters on the Suggestions page, while no text box has focus, opens Find apps and searches for them. On
     Find apps, typing anywhere goes to its search box.
7. **One "Giáo dục" group.** The steps "Tin học cho các em" and "Lập trình, Toán, Khoa học và soạn bài giảng" become
   one step, id `education`, title "Giáo dục" / "Education", with the same 19 apps in this order:
   - gcompris, turbowarp, geogebra, tuxpaint, kolourpaint;
   - ktouch, klavaro, tuxtype, minimouse, klickety;
   - thecolor, polypad-tangram, kturtle, thonny, stellarium;
   - leocad, exelearning, veyon-4-11, veyon-4-7.

   The catalog's group subtitles are removed; the loader accepts a step without one.
8. **Installed → System folds.**
   - Each System section (CaramOS parts, login session, services, settings, drivers) is one folding row in a boxed list,
     like the Suggestions groups. The row shows the section title and how many items it has, and is collapsed when the
     tab opens. Libraries keep their summary row.
   - While the Installed search filters, the sections with matches open.
   - An Installed search with no match shows a button that searches Find apps for the same text ("Tìm "…" trong Tìm
     ứng dụng").
9. **Full HD.**
   - The content grows with the window. Lists (Suggestions, Installed, Updates, detail pages, link pages) go up to
     1040 px, Find apps up to 1240 px, both easing in from 720 px. Paragraph labels keep at most about 80 characters
     a line.
   - Find apps shows the home picks and the results of a search or a category as a grid of app tiles:
     - 1 column below about 760 px of content, 2 from 760, 3 from 1100;
     - a tile holds the icon (48 px), the name, a one-line summary and the action button (or the progress);
     - the tile looks like a boxed list of one row: list colours, 12 px radius, 1 px border, no shadow;
     - clicking the tile opens the detail page.
   - The window opens at 80% of the monitor's width and 85% of its height. The size stays between 1080x760 and
     1600x1000, and never larger than the monitor minus 48 px wide and 64 px high.
   - Every changed page has screenshots at 1366x768 maximized, 1920x1080 maximized and 720x800, light and dark.
10. Version **1.2.0** (call).

## Apps site (VN-Linux-Family/apps-vietnamlinuxfamily)

`GET /api/categories` returns each category with `app_count`, the number of its apps. The KV key becomes
`categories:v2`, so the new answer is live at once. It ships as its own PR, deployed before the App Center release.
The site's own pages ignore the new field.

## Non-goals

- Persistent (keep-alive) HTTP connections: they would bypass urllib's proxy handling. Later, if still slow.
- Server-side icon resizing; any change to the site's home picks.
- A Full HD pass on the other CaramOS apps (Update Center, Driver Check, Control Center…): a separate caramos-ota PR
  after this one.
- Collapsing the "Ứng dụng của bạn" groups (not asked).

## Approaches considered

- Speed: (A, chosen) fix the client (parallel, prefetch, stale-while-revalidate, no count calls, shared pools,
  in-memory icons) plus one additive site field. (B) A new site endpoint that returns the whole browse page in one
  answer: fewer calls, but a new API to keep and a deploy that blocks the client. (C) Keep-alive connections: saves
  about 0.2 s a call, but bypasses the proxy support and adds connection state.
- Install progress: (A, chosen) the job names its apps, and Find apps listens to the job controller. (B) Keep
  moving the window to the install page and only fix the button: fewer changes, but the window still jumps away.
- Categories: (A, chosen) a grid of native buttons. (B) Two boxed-list columns: still 6 rows. (C) Chips: pills are
  banned by DESIGN.md.
