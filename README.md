# App Center CaramOS

App Center (`caramos-app-center`) là nơi cài, cập nhật và gỡ ứng dụng trên CaramOS. Thanh bên trái có các mục:

- **Gợi ý**: trình chọn ứng dụng, xem đoạn dưới. Mở App Center không kèm tùy chọn nào thì vào mục này.
- **Tìm ứng dụng** (`ui/search.py`): tìm trong các ứng dụng của App Center trước, rồi tới ứng dụng trên apps.vietnamlinuxfamily.net, qua API chỉ đọc của trang. Khi ô tìm còn trống, mục này hiện danh mục và ứng dụng nổi bật của trang.
- **Nhờ tìm app** (`ui/requests.py`): gửi tên app chưa có để nhóm Vietnam Linux Family tìm hộ, rồi xem câu trả lời (tìm thấy thì có nút Cài đặt) và bình luận mới của mọi người. Đăng nhập thì danh sách đi theo tài khoản VNLF, có cả app nhờ tìm trên máy khác. Bên dưới là các báo cáo đã gửi (nút "Báo cáo app" trên trang mỗi app, `ui/report.py`, `app_reports.py`).
- **Tìm hộ người khác** (`ui/help_board.py`, `help_board.py`): những app và phần mềm Windows người dùng CaramOS đang cần, kèm số lượt hỏi; tổng số hiện ở thanh bên. Mỗi lời nhờ có trang riêng để gợi ý app và viết bình luận. "Bạn đã tìm hộ" là những lời nhờ mình từng gợi ý hoặc bình luận, kèm kết quả.
- **Đã cài** (`ui/installed.py`): mọi thứ trên máy, gom thành từng mục người dùng nhận ra được chứ không liệt kê từng gói, chia hai thẻ "Ứng dụng của bạn" và "Hệ thống". Bấm vào một mục thì mở trang riêng của nó: nó là gì, cài từ đâu, chiếm bao nhiêu dung lượng và RAM, dịch vụ của nó (các nút Chạy, Dừng, Khởi động lại, Chạy cùng máy, Xem nhật ký), cùng các nút Cập nhật, Cài lại và Gỡ. Thứ hệ thống cần thì bị khóa, không có nút Gỡ (`protected.json`). Danh sách này do tiến trình quét máy đọc ra, xem [Tiến trình quét máy](#tiến-trình-quét-máy).
- **Cập nhật** (`ui/updates.py`): ứng dụng có bản mới, nút "Cập nhật tất cả", trang "Thành phần hệ thống" (bản mới của các phần hệ thống), dòng Cập nhật CaramOS (mở Trung tâm cập nhật) và lịch sử cập nhật gần đây. Máy vẫn tự cập nhật ngầm như trước; mục này để ai muốn thì cập nhật ngay. Từ caramos-ota 1.5.4.9, CaramOS tự cài bản cập nhật hệ thống mỗi ngày (`caramos-ota-system-update.service`, cả nhân Linux theo nhóm, cùng `linux-modules-nvidia-*`) và ẩn Trình quản lý cập nhật của Mint (`system_updates.py`): App Center vẫn không bao giờ cài kernel hay driver đồ họa, các lần chạy apt và công thức cài của nó chờ lượt chạy ngầm đó xong (tối đa 30 phút, rồi báo "busy"), và trang nói rõ máy tự cài bản cập nhật hệ thống. Máy có caramos-ota cũ hơn (không có unit đó) giữ câu chữ cũ, chỉ tới Trình quản lý cập nhật.
- **Lịch sử** (`ui/history.py`): những gì đã cài, gỡ và cập nhật trong 90 ngày, theo từng ngày. App đã gỡ thì cài lại được ngay ở đây.
- **Khởi động cùng máy** (`ui/startup.py`): mọi thứ tự chạy khi đăng nhập, chia theo vai trò của từng thứ chứ không theo danh sách của Linux Mint: app người dùng hay CaramOS đặt vào (có công tắc, thêm và bỏ được), app tự chạy khi bật cài đặt của chính nó, và các phần của hệ thống.
- **Đang chạy** và **Thành phần hệ thống**: mục Đã cài, mở sẵn ở những gì đang chạy (kèm RAM) và ở thẻ Hệ thống.
- **Dọn dẹp** (`ui/cleanup.py`): những gì xóa được để lấy lại chỗ trống: Thùng rác, ảnh thu nhỏ, dữ liệu của app Flatpak đã gỡ (không cần mật khẩu), thành phần không còn dùng và tệp cài đã tải (cần mật khẩu).
- **Sao lưu ứng dụng** (`ui/listspage.py`): lưu tên các app đã cài vào một tệp, hoặc cài lại từ tệp đó; đăng nhập thì sao lưu được vào tài khoản và bật tự động sao lưu. Xem [Danh sách ứng dụng](#danh-sách-ứng-dụng-caramos-apps).

Dưới cùng thanh bên là nút tài khoản VNLF (`ui/account.py`, VNLF ID): đăng nhập để nhờ tìm app, báo cáo app và sao lưu vào tài khoản. Menu ⋮ chỉ còn "Giới thiệu".

**Gợi ý** là **trình chọn ứng dụng**: một trang chia nhóm văn phòng, trình duyệt, liên lạc, tiện ích, học tập và các nhóm khác. Không ứng dụng nào được chọn sẵn, người dùng tự tích ô của ứng dụng mình cần (nhóm nào cũng chọn được nhiều ứng dụng). Mỗi nhóm gập lại được, lúc mở trang thì gập hết; nhóm đang gập ghi có bao nhiêu ứng dụng, đã cài mấy, đã chọn mấy. Nút thông tin trên mỗi dòng mở điểm mạnh và điều cần biết của ứng dụng. Nút **Bỏ chọn tất cả** ở đầu trang bỏ hết một lần, cả trong nhóm đang gập; cạnh đó là liên kết tìm thêm trên apps.vietnamlinuxfamily.net (ticket H-1253). Ứng dụng đã cài có nút **Gỡ** ngay trên dòng của nó (hỏi lại trước khi gỡ; ứng dụng có sẵn trong CaramOS như Firefox thì không có). Nó tự mở ở lần đầu (live session từ USB và lần đăng nhập đầu sau khi cài), và mở bằng biểu tượng trên Desktop hoặc menu (System > App Center CaramOS) bất cứ lúc nào.

App Center chỉ gợi ý các ứng dụng cơ bản. Ứng dụng khác nằm trên [apps.vietnamlinuxfamily.net](https://apps.vietnamlinuxfamily.net/): liên kết "Xem thêm" trong lời mô tả của từng nhóm mở đúng danh mục trên trang đó, dòng cuối trang mở trang chính. Mọi liên kết tới trang đó có thêm `from=caramos` để trang biết người xem dùng CaramOS.

## Dòng lệnh

```
caramos-app-center                       mở cửa sổ ở mục Gợi ý (trình chọn ứng dụng)
caramos-app-center --page installed      mở ở một mục: suggest, search, requests, installed, updates,
                                         history, startup, running, system, cleanup hoặc lists
caramos-app-center --app-list <tệp>      mở một danh sách ứng dụng (.caramos-apps)
caramos-app-center --windows-file <tệp>  mở một file cài của Windows (.exe, .msi)
caramos-app-center caramos-app://install/<id>
                                         mở một liên kết cài của trang apps
caramos-app-center --first-run           autostart: mở trình chọn lần đầu (xem Lần đầu đăng nhập)
```

- `--page`: menu chuột phải của biểu tượng App Center có "Ứng dụng đã cài" (`--page installed`) và "Cập nhật ứng dụng" (`--page updates`).
- `--app-list`: `usr/share/applications/caramos-app-center-app-list.desktop` (`NoDisplay=true`) nhận kiểu tệp `application/x-caramos-apps` (`usr/share/mime/packages/caramos-app-center.xml`, đuôi `.caramos-apps`), nên bấm đúp tệp danh sách là mở lệnh này.
- App Center đang mở thì nhận `--page`, `--app-list`, `--windows-file` và liên kết ngay trong cửa sổ đang có, không mở cửa sổ thứ hai.

## Bấm đúp file cài của Windows (.exe, .msi)

`usr/share/applications/caramos-app-center-windows.desktop` (`NoDisplay=true`) nhận các kiểu file của Windows (`application/x-msdownload` và tên khác `x-ms-dos-executable`, `vnd.microsoft.portable-executable`, `x-dosexec`, `x-msi`, `msix`, `appx`...) và mở `caramos-app-center --windows-file <file>`. App Center đang mở thì nhận file qua action `open-windows-file`, như liên kết cài.

- `windows_files.py` đọc tên phần mềm ghi trong phần version information của file (ProductName, FileDescription, CompanyName), chỉ đọc, không chạy gì. Luật tạo khoá tên giống `backend/src/lib/names.ts` của trang apps; test giữ các ca của trang.
- "Tìm hộ người khác" đọc file tĩnh trên R2, không gọi API của trang: `https://apps-media.vietnamlinuxfamily.net/data/v1/help.json` (danh sách) và `data/v1/help/<id>.json` (bình luận của một lời nhờ, chưa có bình luận thì 404). Bản lưu nằm trong `~/.cache/caramos-app-center/api`: danh sách đọc lại sau 15 phút khi mở mục này, 6 giờ khi chỉ cần con số ở thanh bên; bình luận sau 1 phút. API chỉ được gọi khi đã đăng nhập và gửi, xóa, báo cáo bình luận, gợi ý app, hoặc xem "Bạn đã tìm hộ" (giữ 1 giờ). Trạng thái app mình nhờ tìm được hỏi lại nhiều nhất 10 phút một lần.
- Danh sách phần mềm thay thế lấy từ `GET https://apps-api.vietnamlinuxfamily.net/api/alternatives/export` (cộng đồng bình chọn trên trang), lưu một ngày trong `~/.cache/caramos-app-center/alternatives.json`; không có mạng thì dùng bản cũ trong cache, rồi tới bản đóng kèm gói (`usr/share/caramos-app-center/alternatives.json`).
- Trang (`ui/windowspage.py`) hiện ứng dụng của App Center trước (mở đúng thẻ của nó: Zalo, Cốc Cốc, bộ văn phòng...), rồi tới ứng dụng Flathub khác (mở trang như liên kết cài). Đứng đầu là chính phần mềm đó nếu App Center có: `CATALOG_FOR_SOFTWARE`, hoặc app trong catalog có id trùng slug của trang (`line`, `teamviewer`, `notion`...); bản chạy qua Wine hay bản cộng đồng vẫn đứng đầu nhưng không ghi "chính phần mềm này, làm cho Linux". Ứng dụng đã có trên máy ghi "Đã cài", có nút Mở. UniKey, EVKey và các bộ gõ khác: trang nói CaramOS gõ tiếng Việt sẵn và dẫn tới trang hướng dẫn gõ.
- Chưa ai biết phần mềm đó: phần "Nhờ cộng đồng tìm giúp" gửi `POST /api/installers/report` với tên file, tên ghi trong file và câu người dùng tự gõ (không bắt buộc), chỉ khi người dùng bấm Gửi. Ô "Luôn gửi tên các file cài Windows bạn mở" mặc định tắt (`~/.config/caramos-app-center/windows-files.json`).
- File Windows không phải file cài (.dll...) chỉ có một câu: CaramOS không mở được.

## Liên kết cài ứng dụng từ trang apps.vietnamlinuxfamily.net

Nút "Cài trên CaramOS" của trang mở `caramos-app://install/<Flathub app id>` (ví dụ `caramos-app://install/org.gimp.GIMP`).

- `usr/share/applications/caramos-app-center-link.desktop` (`MimeType=x-scheme-handler/caramos-app;`, `NoDisplay=true`) đưa liên kết cho `caramos-app-center <liên kết>`. App Center đang mở thì nhận liên kết qua action `open-link` của GApplication (D-Bus), không mở cửa sổ thứ hai.
- `links.py` chỉ nhận đúng dạng `caramos-app://install/<id>`, id theo luật id ứng dụng của Flatpak (ít nhất ba phần, chữ, số, `_`, dấu `-` chỉ ở phần cuối). Không có query, fragment hay ký tự mã hoá; sai thì App Center hiện trang báo lỗi. Từ liên kết chỉ lấy id đó.
- Start menu của CaramOS (bản Cinnamon) mở `caramos-app://install/<id trong catalog>` (ví dụ `caramos-app://install/zalo-full`) cho ứng dụng App Center cài theo cách riêng: id chữ thường, số và `-`, không có dấu chấm, nên không lẫn với id Flathub. Id không có trong catalog thì App Center hiện trang báo lỗi.
- Id có trong catalog (`install.flatpak`, hoặc trường `flathub` của ứng dụng cài bằng cách khác như VLC của Ubuntu, Chrome của Google, Firefox có sẵn) thì mở đúng thẻ của ứng dụng đó, với nút Cài đặt hoặc Gỡ.
- Id khác: App Center hỏi API của Flathub (`/appstream/<id>`, `/summary/<id>`, `/verification/<id>/status`, `flathub.py`) rồi hiện tên, biểu tượng, nhà phát triển, giấy phép, dung lượng, câu "Ứng dụng từ Flathub" và hai nút Cài đặt, Để sau. Không có mạng, Flathub không trả lời, hay Flathub không có ứng dụng đó thì báo bằng lời thường. Cài và gỡ đi qua helper: `flathub-install <id>` / `flathub-remove <id>`, chỉ từ remote `flathub`, cho cả máy. Mở lại liên kết thì trang báo đã cài và có nút Gỡ.
- Trước khi cài một ứng dụng Flatpak (từ liên kết hay từ catalog), helper cài Flatpak nếu máy không có (`flatpak`, `gir1.2-flatpak-1.0`) và thêm hoặc bật lại remote `flathub` của hệ thống từ `usr/share/caramos-app-center/flathub.flatpakrepo` (file của Flathub, chìa ký `6E5C05D979C76DAF93C081354184DD4D907A7CAE`). Trang liên kết báo trước cho người dùng việc đó.

Giao diện: Python + GTK4 + libadwaita, chạy trên CaramOS (Linux Mint 22.3 / Ubuntu 24.04). Kiểu dáng theo `DESIGN.md` của CaramOS: thanh tiêu đề và nền của libadwaita, chỉ đổi màu nhấn sang xanh rừng (`usr/share/caramos-app-center/style.css`, `style-dark.css`), danh sách khung thay cho thẻ. Bản C++/GTK3 cũ vẫn còn trong lịch sử git (tag `legacy-cpp`).

## Tiến trình quét máy

Cửa sổ không tự đọc máy trong tiến trình của nó: một lần quét đọc hàng nghìn tệp và chạy cả chục lệnh, trên máy chỉ có 2 GB RAM. Mục Đã cài và Cập nhật chạy một tiến trình con với mức ưu tiên thấp:

```bash
nice -n 10 python3 -m caramos_app_center.inventory [--ram] [--updates none|local|network]
```

- Tiến trình con (`inventory.py`) đọc dpkg, lịch sử của apt, Flatpak, AppImage của App Center, launcher, autostart và dịch vụ của systemd, gom chúng thành từng mục (`classify.py`), in đúng **một dòng JSON** rồi thoát. Cửa sổ đọc dòng đó (`ui/inventory_store.py`).
- `--ram` đo RAM từng mục đang dùng; `--updates` thêm phần cập nhật: `local` chỉ dùng những gì có sẵn trên máy (bộ đệm của apt và câu trả lời đã lưu lần trước), `network` hỏi thêm các kho Flatpak và GitHub (bản Zalo mới).
- Một nguồn đọc không được thì tên nó vào `errors` và phần đó để trống; tiến trình con vẫn thoát 0.
- Tên, mục và lời giải thích của từng thứ nằm trong `usr/share/caramos-app-center/classify.json` và `explain.json`; thứ hệ thống cần (không cho gỡ) nằm trong `protected.json`. Mỗi chuỗi có `vi` và `en`.
- `--timing` in thời gian từng bước ra stderr.

## Danh sách ứng dụng (`.caramos-apps`)

- "Lưu…" ở mục Sao lưu ứng dụng lưu một tệp JSON nhỏ (`applist.py`): ứng dụng App Center đã cài, ứng dụng Flathub và các gói người dùng tự cài, ở cả hai thẻ của mục Đã cài. Gói apt tự kéo về, thư viện một công thức cài kèm cho app của nó (`needs` trong `recipes/specs`), runtime Flatpak và gói do bản cập nhật CaramOS thêm vào thì không ghi.
- "Mở tệp…", hay bấm đúp tệp đó trên máy khác, mở trang so danh sách với máy đang dùng (`ui/applist_page.py`): cái gì đã có, cái gì sẽ cài, cái gì không cài được và vì sao (apt chạy thử trước). Người dùng bỏ chọn được từng mục, rồi App Center cài cả lượt bằng một yêu cầu `batch` tới helper, nên chỉ hỏi mật khẩu một lần.
- Tệp đến từ bên ngoài nên `applist.parse_list` không tin gì trong đó: tối đa 1 MiB và 200 mục, mỗi tên phải khớp luật của catalog, Flathub hay tên gói.

## Phát triển

```bash
make test          # unit test; test GTK chỉ chạy khi có màn hình (DISPLAY hoặc WAYLAND_DISPLAY)
make run           # chạy giao diện từ mã nguồn ở chế độ giả lập (không cài gì thật)
make build         # build dist/caramos-app-center_<version>_all.deb
make pot           # cập nhật po/caramos-app-center/*.pot và gộp vào vi.po sau khi sửa chuỗi giao diện
make scan-fixture  # dựng lại tests/data/inventory/cinnamon/scan.json sau khi sửa classify.json hay explain.json
```

`make run` mở trình chọn từ mã nguồn, với bản dịch dựng từ `vi.po` và hai thứ giả:

- `CARAMOS_APP_CENTER_FAKE_HELPER=1`: helper giả (`fake_helper.py`) gửi đúng các sự kiện như helper thật mà không cài, gỡ hay chạy gì bằng quyền root. Ứng dụng, gói hay dịch vụ ghi trong `CARAMOS_APP_CENTER_FAKE_FAIL` (cách nhau bằng dấu phẩy) thì báo lỗi, để xem trạng thái lỗi.
- `CARAMOS_APP_CENTER_FAKE_INVENTORY=tests/data/inventory/cinnamon/scan.json`: tiến trình quét in tệp này (`--fixture`) thay vì đọc máy. Tệp là lần quét một máy CaramOS 1.5.4 Cinnamon mới cài thêm nginx, git, Zalo và ONLYOFFICE (`tests/data/inventory/README.md`), cộng vài bản cập nhật giả, nên mục Đã cài và Cập nhật trông như trên máy thật.

Gói build cần `debhelper dpkg-dev gettext python3`; chạy giao diện cần `gir1.2-gtk-4.0 gir1.2-adw-1`, và tiến trình quét cần `python3-apt`.

Chuỗi giao diện viết bằng tiếng Anh trong code (`_("...")`), bản tiếng Việt ở `po/caramos-app-center/vi.po`. Tên, mô tả, ưu/nhược điểm của ứng dụng nằm trong `catalog.json` dạng `{"vi": ..., "en": ...}`. Test chặn chữ tiếng Việt viết thẳng trong giao diện và chuỗi chưa dịch.

## Phát hành

App Center có phiên bản riêng (không đi theo phiên bản CaramOS) và **không lên PPA**: mỗi bản là một GitHub Release.

```bash
make changelog VERSION=0.2.0    # mở mục mới trong debian/changelog, rồi ghi các thay đổi vào đó
git commit -am "Release 0.2.0"
make release VERSION=0.2.0      # test, build, gắn tag v0.2.0
git push origin HEAD v0.2.0     # GitHub Actions build, ký và đăng release
```

Workflow `.github/workflows/release.yml` chạy khi có tag `vX.Y.Z` (phải trùng phiên bản trong `debian/changelog`): test, build `caramos-app-center_X.Y.Z_all.deb`, viết `latest.json` (phiên bản, tên file, SHA-256) bằng `tools/release-manifest.py`, ký thành `latest.json.sig` rồi đăng cả ba lên release.

Máy CaramOS tự nhận bản mới trong vòng một ngày: lần kiểm tra OTA hằng ngày (`caramos-ota --check`, chạy bằng root) tải `latest.json` của release mới nhất, kiểm tra chữ ký bằng chìa công khai có sẵn trong `caramos-ota` (`/usr/share/caramos-ota/keys/caramos-app-center-release.gpg`), rồi cài `.deb` khi SHA-256 khớp và phiên bản mới hơn bản đang cài. Thêm hay sửa ứng dụng gợi ý chỉ cần release App Center, không cần ra bản CaramOS mới.

### Chìa ký

- Chìa riêng cho App Center (Ed25519, chỉ dùng để ký), fingerprint `9326538C708A3A6533D98EAFCC6853D8DA2155B6`. Phần công khai: `keys/caramos-app-center-release.asc`.
- Phần bí mật nằm trong secret `APP_CENTER_SIGNING_KEY` của repo (Settings > Secrets and variables > Actions). Thiếu secret thì workflow dừng, không đăng release.
- Đổi chìa: tạo chìa mới, cập nhật secret, `keys/` ở đây và `usr/share/caramos-ota/keys/` trong `caramos-ota`, rồi ra bản OTA trước khi phát hành App Center bằng chìa mới.

## Trong CaramOS

- Repo này là submodule `packages/caramos-app-center` của [CaramOS](https://github.com/VN-Linux-Family/CaramOS). Build ISO dựng gói từ submodule và cài vào rootfs.
- ISO tạo `/etc/caramos-app-center/first-run` (overlay `config/includes.chroot`) để bật trình chọn ứng dụng lần đầu.
- Máy đã cài nhận App Center qua OTA: migration `20261009120000_add_app_center_launcher` của `caramos-ota` cài bản mới nhất từ GitHub Release (nếu máy chưa có) và đặt biểu tượng lên Desktop. Từ đó lần kiểm tra OTA hằng ngày giữ nó luôn mới. Trên những máy đó trình chọn không tự bật lần đầu; người dùng mở bằng biểu tượng Desktop hoặc menu.

## Cài ứng dụng như thế nào

| Cách cài (`install` trong catalog) | Dùng khi | Ví dụ |
|---|---|---|
| `flatpak` | Flathub có bản chính chủ (verified), hoặc bản Flathub dễ cài hơn bản của hãng (Spotify không phải thêm kho phần mềm) | ONLYOFFICE, LibreOffice, Brave, Telegram, LeoCAD, Spotify |
| `recipe` | Phải dùng gói chính hãng của nhà phát hành, hoặc Flathub chỉ có bản cộng đồng/cũ | WPS, Chrome, Edge, Cốc Cốc, Zoom, Zalo, eXeLearning, AnyDesk |
| `apt` | Gói trong kho Ubuntu/Mint là đủ | VLC, KTouch, LeoCAD, OpenConnect, Bộ gõ tiếng Trung |
| `web` | Một trang web dùng như ứng dụng: mở trong cửa sổ riêng, hoặc bằng trình duyệt | TheColor.com, MiniMouse, Tangram (Polypad) |
| `preinstalled` | Có sẵn trong CaramOS, chỉ để hiển thị | Firefox |

### Trang web như ứng dụng (`web`)

```json
"install": {"web": {"url": "https://www.thecolor.com/", "hosts": ["thecolor.com"], "block_ads": true}}
```

- Cài là helper viết một launcher `/usr/share/applications/caramos-web-<id>.desktop` chạy `/usr/lib/caramos-app-center/caramos-web-app <id>`; gỡ là xoá launcher đó. Không tải gì: cửa sổ dùng GTK 3 và WebKitGTK 4.1 có sẵn trong cả hai bản CaramOS (helper chỉ cài `gir1.2-webkit2-4.1` nếu ai đó đã gỡ).
- Cửa sổ (`caramos_app_center/webview.py`) đọc địa chỉ và `hosts` từ catalog thuộc root, theo id. Chỉ trang của `hosts` (https) ở lại trong cửa sổ; người dùng bấm link sang trang khác thì mở bằng trình duyệt mặc định; cửa sổ trang tự mở (pop-up) bị bỏ; không tải tệp, không cho camera, micro, vị trí, thông báo, không có công cụ lập trình; menu chuột phải không có "Lưu ảnh". Mỗi trang có cookie và dữ liệu riêng trong `~/.local/share/caramos-web-app/<id>`; mở launcher lần nữa chỉ đưa cửa sổ đang mở lên trước.
- `block_ads: true` chặn các máy chủ quảng cáo và theo dõi trong `web-blocklist.txt` (luật chặn nội dung của WebKit). Chỉ bật khi điều khoản của trang không cấm.
- `"open": "browser"`: trang mở bằng trình duyệt mặc định của người dùng, không có cửa sổ của mình (launcher vẫn chạy `caramos-web-app <id>`, chương trình chỉ chuyển địa chỉ cho trình duyệt rồi thoát). Dùng khi điều khoản của trang không cho đóng khung hay chặn gì: Amplify (Polypad) cấm "frame or mirror" và cấm chặn hay che bất kỳ phần nào, nên Tangram mở bằng trình duyệt. Không đi cùng `block_ads`.
- Không dùng logo của trang làm biểu tượng khi điều khoản không cho (TheColor.com cấm sao chép bất kỳ phần nào của trang, Amplify chỉ cho đối tác dùng logo): dùng `icon_name` của theme. Logo của hãng mà không ghi giấy phép cũng vậy: VGCA_XeOnline (biểu tượng của nó là logo VGCA của Ban Cơ yếu) và Ký số đa năng (FlyGo không ghi giấy phép cho logo) dùng `x-office-document` và `application-certificate` của theme (không dùng `application-pdf`: hình đó trong Tela-circle là dấu Adobe Acrobat).

Gỡ một app cài bằng apt: helper chạy thử `apt-get -s remove` trước. Nếu apt sẽ gỡ kèm một gói người dùng tự cài (không phải gói apt tự kéo về làm phụ thuộc), helper không gỡ và báo phần mềm nào còn cần nó, ví dụ mục Hỗ trợ USB token cũ (đến bản 0.4, cài pcscd, libccid, OpenSC) khi Ký số đa năng hay VGCA_XeOnline còn trên máy: gỡ thẳng thì apt gỡ luôn hai phần mềm đó mà không chạy phần dọn dẹp của công thức (chứng thư gốc của FlyGo). Từ bản 0.5 mục đó thành Ký số CaramOS, một gói `caramos-ky-so` của PPA CaramOS kéo các gói token theo làm phụ thuộc; gỡ nó chỉ gỡ đúng một gói đó. Gói cần nó mà không phải app trong catalog (một phần của hệ thống, như metapackage của Linux Mint) thì App Center chỉ nói một phần khác của hệ thống cần nó, không bảo người dùng gỡ phần đó. Lời báo hiện trọn câu trong hộp thoại có nút Đóng, không có nút Nhờ giúp đỡ: đây không phải lỗi cần báo.

Flatpak được cài cho toàn hệ thống (mọi user), qua libflatpak để có % tiến độ thật. App Flatpak gõ tiếng Việt bằng Lotus bình thường và thấy font của hệ thống (đã thử ONLYOFFICE, LibreOffice trên CaramOS 1.0.19).

## Bảo mật

```
caramos-app-center (user)  ──pkexec──>  /usr/lib/caramos-app-center/caramos-app-center-helper (root)
        gửi ID ứng dụng, tên gói              tra cách cài trong /usr/share/caramos-app-center/catalog.json,
        hay tên dịch vụ                       kiểm tra trọn yêu cầu (helper_actions.py)
        đọc tiến độ dạng JSON lines           chạy flatpak / apt / recipe / systemctl, in sự kiện ra stdout
```

- Với ứng dụng của catalog, helper chỉ nhận ID khớp `^[a-z0-9][a-z0-9-]{0,40}$` và tra mọi thứ trong catalog của gói (thuộc root). Không có lệnh hay URL nào đi từ phía user sang root. Riêng `flathub-install`/`flathub-remove` nhận đúng một id ứng dụng Flatpak (luật của `links.py`) và chỉ cài `app/<id>/x86_64/stable` từ remote `flathub`.
- Mục Đã cài, Cập nhật và danh sách ứng dụng gửi thêm tên gói, id Flathub và tên dịch vụ (`pkg-upgrade`, `pkg-reinstall`, `pkg-remove`, `pkg-install`, `flathub-update`, `flathub-reinstall`, `recipe-reinstall`, `service`, `service-log`, `apt-refresh`, `batch`). `helper_actions.py` kiểm tra trọn yêu cầu trước khi chạy lệnh nào: tên có thể bị đọc thành tùy chọn hay đường dẫn, tên có dấu cách, tên lặp hay quá nhiều tên đều bị từ chối. Lệnh là danh sách tham số (không qua shell), có `--` trước các tên.
- Ngay trước khi gỡ gói, helper chạy thử `apt-get -s remove` lại và từ chối nếu kết quả khác lần chạy thử của giao diện (máy đổi giữa chừng) hoặc nếu việc gỡ chạm thứ hệ thống cần (`protected.json`, `check_helper_removal`).
- Polkit action `net.vietnamlinuxfamily.caramos-app-center.manage` (`auth_admin_keep`): hỏi mật khẩu một lần cho cả lượt cài.
- Công thức chỉ tải qua HTTPS, kể cả khi máy chủ chuyển sang địa chỉ khác. Chrome, Edge, Zoom và WPS chỉ được cài khi tệp tải về đúng là gói đó; WPS có thêm sha256 ghi cạnh số phiên bản trong công thức (đổi phiên bản thì đổi cả hai). Zalo, eXeLearning và VGCA_XeOnline được đối chiếu sha256 GitHub công bố (eXeLearning và VGCA_XeOnline có thêm bản ghim sẵn sha256 cho khi API của GitHub hết lượt). Ký số đa năng (FlyGo) được đối chiếu kích thước và sha256 trong `release.json` của FlyGo; tệp này nằm cùng máy chủ với gói và FlyGo không ký gì, nên phép đối chiếu chỉ bắt được tệp tải hỏng. Công thức FlyGo còn ghi đè quy tắc udev của gói để bỏ `MODE="0666"` (mọi tài khoản trên máy mở được token), và khi gỡ thì xóa chứng thư gốc chương trình đã thêm vào kho tin cậy của máy và vào `~/.pki/nssdb` của từng người dùng. AnyDesk và Cốc Cốc chỉ thêm kho của hãng khi chìa ký đúng fingerprint ghi trong công thức, và kho đó chỉ tin đúng chìa đó (`signed-by`). Tệp tải về nằm trong thư mục riêng chỉ root đọc được; công thức Python chạy bằng `python3 -I`. Test `test_app_center_packaging` chặn URL `http://`.
- Biến `CARAMOS_APP_CENTER_DATA` và `CARAMOS_APP_CENTER_FAKE_HELPER` chỉ để chạy thử giao diện; helper root không đọc biến môi trường nào.

## Thêm một ứng dụng

1. Thêm mục vào `usr/share/caramos-app-center/catalog.json`:
   ```json
   {
     "id": "ten-app",
     "name": "Tên hiển thị",
     "category": "tools",
     "icon": "ten-app.png",
     "summary": {"vi": "...", "en": "..."},
     "pros": {"vi": ["..."], "en": ["..."]},
     "cons": {"vi": ["..."], "en": ["..."]},
     "size_mb": 300,
     "website": "https://...",
     "install": {"flatpak": "org.example.App"}
   }
   ```
   - `badge` (không bắt buộc): `recommended` hoặc `popular`.
   - `warning` (không bắt buộc): điều cần biết trước khi cài, cho phần mềm CaramOS không làm và chưa thử kỹ (mục Chữ ký số). Bốn phần, mỗi phần có `vi` và `en`: `heading`, `body`, `points` (danh sách) và `learn_more` (địa chỉ `https://` của trang giải thích). Trước mỗi lần người dùng chọn cài (tích trong trình chọn, nút Cài đặt), App Center hỏi bằng hộp thoại ba nút Hủy / Tìm hiểu thêm / Cài đặt; nút mặc định là Tìm hiểu thêm, chỉ Cài đặt mới cài. App có `warning` không được chọn sẵn (`default`) và chỉ nằm trong bước `multi`.
   - `recommends` (không bắt buộc, chỉ với `apt`): `false` thì cài không kèm các gói mà gói đó chỉ gợi ý (Recommends, `apt-get install --no-install-recommends`). Linux Mint cài cả các gói gợi ý; gói Pinyin của Bộ gõ tiếng Trung gợi ý một trình quản lý từ điển dùng Qt WebEngine, nên cài kèm thì thành 59 gói, 105 MB thay vì 17 gói, 37 MB. Gỡ thì như mọi app `apt`.
   - `detect` bắt buộc với `recipe` và `preinstalled`: `{"deb": "ten-goi"}`, `{"zalo_flavour": "full"}` hoặc `{"appimage": "/opt/ten-app/Ten-App.AppImage"}`. `appimage` là file AppImage công thức cài đặt vào `/opt` (CHITUP Office): đã cài là khi có file đó. Đường dẫn phải nằm dưới `/opt/`, viết gọn (không có `..`, `.` hay `//`), đuôi `.AppImage`, và `appimage` đứng một mình trong `detect`. Trang Đã cài hiện app đó một lần, kèm dung lượng file. App `web` không có `detect`: đã cài là khi có launcher của nó.
   - `size_mb`: dung lượng sau khi cài (ước lượng). Runtime Flathub dùng chung tính riêng (`FLATPAK_RUNTIME_MB` trong `plan.py`).
2. Thêm icon PNG 128×128 vào `usr/share/caramos-app-center/icons/` (với app Flathub, lấy từ `https://flathub.org/api/v2/appstream/<id>` trường `icon`), hoặc đặt `icon_name` theo theme icon.
3. Thêm ID vào `apps` của một bước trong `steps` (`default` là các mục được chọn sẵn). Một bước có thể có `link`: `{"url": {"vi": "https://...", "en": "https://..."}, "label": {"vi": "...", "en": "..."}}`, hiện sau dòng mô tả thay cho "Xem thêm" (bước Chữ ký số trỏ tới trang chữ ký số của CaramOS). Mỗi app nằm trong đúng một bước (test `test_every_app_can_be_reached_in_the_picker`).
4. Chạy `make test`, rồi `make run` để xem dòng mới trong trình chọn.

## Viết công thức cài (`recipe`)

File thực thi trong `usr/share/caramos-app-center/recipes/<tên>`, nhận đúng một tham số `install` hoặc `remove`, chạy bằng root.

```bash
#!/bin/bash
. /usr/share/caramos-app-center/recipes/lib/common.sh
require_action "${1:-}"

if [ "$1" = remove ]; then
    remove_packages ten-goi
    exit 0
fi

download "https://example.com/app.deb" "$WORK_DIR/app.deb"   # báo tiến độ 0-80 %
install_deb "$WORK_DIR/app.deb"                              # 80-100 %
```

- Dòng `PROGRESS <0-100>` trên stdout thành thanh tiến độ; các dòng khác vào nhật ký.
- Thoát khác 0 là báo lỗi cho app đó; các app còn lại vẫn cài tiếp.
- Ưu tiên gói `.deb` tự thêm kho apt của hãng (Chrome, Edge, Cốc Cốc) để app tự cập nhật cùng hệ thống.

## Lần đầu đăng nhập

- `etc/xdg/autostart/caramos-app-center-first-run.desktop` chạy `caramos-app-center --first-run`.
- Chỉ mở khi có `/etc/caramos-app-center/first-run` (ISO tạo qua overlay `config/includes.chroot`) và user chưa có `~/.config/caramos-app-center/first-run-done`: trong live session từ USB (user `caram`, home nằm trong RAM nên mỗi lần boot USB đều hiện) và ở lần đăng nhập đầu sau khi cài (uid ≥ 1000). Trong live session trang chọn nhắc ứng dụng cài lúc đó sẽ mất khi tắt máy.
- Khi đóng trình chọn (nút "Để sau" hoặc nút X), App Center nhắc cách mở lại: biểu tượng trên Desktop hoặc menu Start.
- Máy nhận App Center qua OTA không có file cờ nên chỉ thấy mục trong menu.
- Từ bản 1.1 trình chọn không chọn sẵn gì: `default` của mọi bước đều rỗng. `~/.config/caramos-app-center/picker.json` (`{"unticked": [...]}`, `picker_memory.py`) vẫn còn, cho trường hợp sau này một bước lại có `default`: ứng dụng đề xuất mà người dùng đã bỏ chọn hoặc đã gỡ nằm trong đó, tích lại thì bỏ khỏi danh sách. Bây giờ xóa file này không làm thay đổi gì.
- "Để sau" hoặc không có mạng: không ghi dấu, lần đăng nhập sau hỏi lại. Cài xong hoặc bấm "Hoàn tất": ghi dấu.

## Chạy thử trên VM

Cài `.deb` vào VM rồi mở **trong phiên desktop** (Alt+F2 → `caramos-app-center --first-run`). Mở qua SSH thì `pkexec` không có polkit agent nên báo huỷ xác thực ngay. Tạo cờ để thử trình chọn lần đầu:

```bash
sudo mkdir -p /etc/caramos-app-center && sudo touch /etc/caramos-app-center/first-run
rm -f ~/.config/caramos-app-center/first-run-done
```
