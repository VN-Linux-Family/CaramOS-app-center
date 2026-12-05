# Super App Center: thiết kế

Ngày 5/12/2026. Trạng thái: chờ chủ dự án duyệt. Một người đọc độc lập đã đọc bản này như người sẽ làm; câu hỏi chỉ chủ dự án trả lời được (gỡ thứ do bản cập nhật CaramOS thêm) đã có câu trả lời ở mục 7.7. Chưa viết dòng mã nào cho phần này.

Tài liệu này mô tả App Center 1.0. App Center hiện nay (0.7.3) có thêm thanh bên trái với bốn mục, để người dùng CaramOS tìm, cài, xem và quản lý mọi ứng dụng trên máy ở một chỗ. Người đọc là người sẽ lập kế hoạch và viết mã. Giao diện theo `DESIGN.md` ở repo CaramOS. Sơ đồ tính năng chủ dự án đã xem: `super-app-center.png` (gửi ngày 5/12).

## 1. Vì sao làm

Hôm nay App Center chỉ có trang "Chọn những ứng dụng bạn cần", khoảng 50 ứng dụng gợi ý. Muốn tìm ứng dụng khác, người dùng phải mở trình duyệt vào apps.vietnamlinuxfamily.net. Muốn biết máy đang có gì, cái gì chạy ngầm, cái gì tốn RAM, cái gì cần cập nhật, họ phải dùng Terminal hoặc ba bốn công cụ khác nhau của Linux Mint. Phần lớn người dùng CaramOS mới chuyển từ Windows, không quen những thứ đó.

Chủ dự án muốn App Center thành chỗ duy nhất cho mọi chuyện về ứng dụng:

- Mở ra là thấy các ứng dụng nên có, như bây giờ.
- Tìm được mọi ứng dụng của trang ứng dụng VNLF ngay trong App Center. Bấm vào một ứng dụng thì thấy mô tả và nút Cài đặt.
- Thấy hết mọi thứ đã cài, kể cả thứ chạy ngầm không có cửa sổ (chủ dự án lấy ví dụ nginx). Danh sách chia thành ứng dụng của người dùng và phần hệ thống; ví dụ phần cập nhật CaramOS là một ứng dụng hệ thống. Mỗi ứng dụng có nút Cập nhật (nếu có bản mới), Gỡ, Cài lại.
- Có danh sách các ứng dụng vừa được cập nhật.

Chủ dự án nhấn mạnh tab Đã cài là phần quan trọng nhất ("cái này rất quan trọng").

## 2. Ai dùng

Mọi người dùng CaramOS. Chủ dự án chốt: "Tất nhiên là tất cả mọi người rồi". Gồm người dùng ở nhà, giáo viên và phòng máy trường học, nhân viên văn phòng, và cả người rành máy tự cài nginx, Docker. Vì vậy:

- Lời trên màn hình là lời thường. Từ kỹ thuật chỉ nằm trong phần "Chi tiết" thu gọn.
- Người không rành bấm lung tung cũng không làm hỏng máy (mục 7.7, Gỡ an toàn).
- Người rành vẫn thấy đủ: tên gói, phiên bản, tên dịch vụ, nhật ký.
- Tài khoản không có quyền quản trị (học sinh trong phòng máy) xem được mọi thứ. Việc gì làm thay đổi máy thì hỏi mật khẩu quản trị như hiện nay.

## 3. Mục tiêu, những gì không làm, và thế nào là thất bại

### Mục tiêu

- Một cửa sổ có thanh bên trái bốn mục: Gợi ý, Tìm ứng dụng, Đã cài, Cập nhật.
- Tìm và cài ứng dụng của trang ứng dụng VNLF ngay trong App Center.
- Đã cài liệt kê mọi thứ trên máy theo từng mục người dùng hiểu được, chia hai tab con: Ứng dụng của bạn và Hệ thống. Mỗi mục có một câu giải thích nó làm gì, dung lượng và RAM đang dùng.
- Cập nhật, gỡ, cài lại từng mục. Gỡ có khóa an toàn.
- Điều khiển dịch vụ chạy ngầm: chạy, dừng, bật hay tắt chạy cùng máy, xem nhật ký.
- Bật hay tắt ứng dụng tự mở khi đăng nhập.
- Xem và cài các bản mới, xem lịch sử cập nhật.
- Xuất danh sách ứng dụng của một máy và cài theo danh sách đó trên máy khác.

### Không làm trong bản này

- Thay Trung tâm cập nhật. CaramOS vẫn cập nhật qua Trung tâm cập nhật; App Center chỉ mở nó.
- Đổi cách máy tự cập nhật ngầm hôm nay (Trình cập nhật của Mint và phần cập nhật CaramOS). Giữ nguyên, chủ dự án đã chốt.
- Snap (Linux Mint chặn Snap), gói pip hay npm, container Docker, máy ảo, phông chữ, tiện ích của Cinnamon (applet, desklet, extension).
- Đẩy danh sách ứng dụng qua mạng LAN tới các máy khác. Sau này Phòng máy và CaramOS Doanh nghiệp có thể dùng lại định dạng tệp của mục 7.10.
- Gửi thông tin nào về máy người dùng lên trang ứng dụng hay máy chủ VNLF.
- Chạy lệnh cài đặt do cộng đồng gõ trên trang ứng dụng (trường `install_command`).
- Dọn dẹp (runtime Flatpak thừa, nhân Linux cũ, bộ nhớ đệm) và hiện số bản cập nhật trên biểu tượng App Center. Hai việc này có trong sơ đồ đề xuất nhưng không nằm trong bốn tính năng thêm chủ dự án chọn, nên để bản sau.

### Thất bại nếu, dù chạy đúng kỹ thuật

- Người dùng gỡ hay tắt một thứ rồi máy mất mạng, mất màn hình đăng nhập, mất bộ gõ tiếng Việt, hay hết nhận bản sửa lỗi của CaramOS.
- Tab Hệ thống trông như Synaptic: hàng nghìn dòng tên gói tiếng Anh, làm người dùng sợ.
- App Center chậm đi hay tốn thêm RAM thấy rõ trên máy 2 GB. Mở App Center mà phải chờ quét cả máy mới thấy trang Gợi ý.
- App Center và Trình cập nhật của Mint giành nhau cài, làm hỏng việc cài.
- Giao diện trông như sinh ra từ mẫu có sẵn (DESIGN.md, mục "Không dùng").

## 4. Ràng buộc

- Nền tảng: GTK 4 và libadwaita 1.5 (Ubuntu 24.04), Python 3.12. Chạy trên cả bản Cinnamon và bản Xfce.
- Không thêm phụ thuộc ngoài những gói CaramOS nào cũng có. `python3-apt`, `flatpak`, `gir1.2-flatpak-1.0`, `pkexec` đều có sẵn. Lý do: App Center tới máy người dùng qua GitHub Release, do phần cập nhật CaramOS cài hằng ngày bằng `apt-get install ./tệp.deb`. Một phụ thuộc lạ có thể làm việc đó hỏng trên máy cũ hay máy mạng yếu.
- Chỉ một đường chạy quyền root: `caramos-app-center-helper` qua `pkexec`. Polkit dùng `auth_admin_keep`: hỏi mật khẩu một lần, giữ khoảng 5 phút. Giao diện không bao giờ chạy với quyền root.
- Giữ nguyên các luồng đang có:
  - trang chọn ứng dụng lúc đăng nhập lần đầu (`--first-run`);
  - nhớ những ứng dụng người dùng bỏ chọn (0.7.3);
  - liên kết cài `caramos-app://install/<mã Flathub>` từ trang ứng dụng;
  - trang gợi ý khi nhấp đúp tệp .exe hay .msi.
- Tiếng Việt trước, tiếng Anh sau (`po/vi.po`).
- Giao diện theo DESIGN.md:
  - một màu nhấn xanh rừng, nút phụ xanh nhạt (`.tinted`), vạch cam trước tiêu đề mục;
  - phông Be Vietnam Pro, chỉ đậm 400 và 600;
  - danh sách khung, trạng thái viết bằng chữ thay cho nhãn bo tròn.
- Phát hành một lần, không chia đợt. Chủ dự án: "Làm 1 lần luôn".

Số liệu đo trên máy ảo cài mới CaramOS 1.5.4 bản Cinnamon:

- 1.994 gói. 1.009 gói có tên bắt đầu bằng `lib`.
- 111 ứng dụng hiện trong menu.
- 179 dịch vụ: 32 đang chạy, 52 bật chạy cùng máy. 15 lịch chạy định kỳ (timer).
- 236 tiến trình. 49 mục tự mở trong `/etc/xdg/autostart`.
- `apt-mark showmanual` trả về 1.888 gói. Vì vậy dấu "cài tay" của apt không cho biết người dùng tự cài gì.
- Danh sách gói lúc cài máy nằm ở `/var/log/installer/initial-status.gz` (1.970 gói).

Trang ứng dụng VNLF có 976 ứng dụng trong 12 danh mục. Trong 500 ứng dụng đầu, 498 có mã Flathub.

## 5. Các cách làm đã cân nhắc

**A. Mở rộng App Center: tự quét máy, thêm lệnh cho phần chạy quyền root (đã chọn).**

App Center tự đọc dpkg, Flatpak, systemd, tệp tự mở và `/proc`. Phần chạy quyền root hiện có (`helper.py`) thêm lệnh mới.

- Được: một ứng dụng, một cách hỏi mật khẩu, kiểm soát hết lời và giao diện. Nó biết cả các công thức cài riêng của CaramOS (Zalo, Chrome, WPS), thứ công cụ chung không biết.
- Mất: phải tự viết phần phân loại và khóa an toàn, nhiều mã hơn.

**B. Dựa trên PackageKit.** PackageKit có sẵn trên máy (bản của Mint, đang tắt). Bỏ vì:

- nó không biết dịch vụ, mục tự mở, AppImage, hay công thức riêng của CaramOS;
- nó phải chạy thêm một tiến trình nền tốn RAM;
- bản của Mint không đủ tính năng.

**C. Mở Trình quản lý phần mềm và Trình cập nhật của Mint từ App Center.** Bỏ vì:

- đó là ứng dụng riêng, không nhúng vào App Center được;
- không có danh sách đã cài theo kiểu chủ dự án muốn, không có dịch vụ;
- giao diện khác hẳn.

Chủ dự án đã nghe ba cách, không phản đối A, và chốt làm một lần.

## 6. Những gì chủ dự án đã quyết

- Có thanh bên trái. Mở App Center là vào tab đầu, các ứng dụng gợi ý hiện như bây giờ.
- Tab tìm ứng dụng lấy dữ liệu từ API của apps.vietnamlinuxfamily.net. Bấm vào một ứng dụng thì thấy mô tả như trên trang web, có nút Cài đặt.
- Tab Đã cài liệt kê tất cả, kể cả ứng dụng hệ thống và lệnh chạy ngầm. Nó có hai tab con:
  - ứng dụng của người dùng: Zalo, Office; nginx không có giao diện thì hiện là dịch vụ, kèm giải thích;
  - hệ thống: các tiến trình nhỏ; phần cập nhật CaramOS là một ứng dụng hệ thống.
- Bên phải mỗi ứng dụng đã cài có nút Cập nhật (nếu có), Gỡ, Cài lại.
- Có danh sách các ứng dụng đã được cập nhật.
- Tab Đã cài dành cho mọi người.
- Cập nhật:
  - máy vẫn tự cập nhật ngầm như hiện nay;
  - App Center cho cập nhật từng ứng dụng ngay;
  - dòng CaramOS mở Trung tâm cập nhật.
- Phần hệ thống gỡ được nhưng có khóa an toàn: thành phần thiết yếu bị khóa, và người dùng được báo trước những gì bị gỡ theo.
- Gỡ thứ do bản cập nhật CaramOS thêm (CopyQ, fastfetch…): cho gỡ; bản cập nhật sau có thể cài lại; không sửa caramos-ota cho việc này.
- Có trong bản này:
  - dung lượng và RAM của từng ứng dụng;
  - bật, tắt tự mở cùng máy;
  - điều khiển dịch vụ: chạy, dừng, bật cùng máy, xem nhật ký;
  - "Cài giống máy này": xuất, nhập danh sách ứng dụng cho phòng máy và doanh nghiệp.
- Làm một lần, theo cách A.

## 7. Thiết kế

### 7.1 Cửa sổ

Cửa sổ dùng `Adw.NavigationSplitView`, như trang cửa hàng ẩn hiện nay (`ui/store.py`).

- Thanh bên rộng 220–260 px. Cửa sổ hẹp dưới 640 sp thì gập thành một cột, thanh bên thành trang đầu.
- Cửa sổ mặc định 1080 × 760 như cũ.

```
┌──────────────────────┬───────────────────────────────────────────────────┐
│ App Center       [≡] │ Gợi ý                                             │
├──────────────────────┼───────────────────────────────────────────────────┤
│ Gợi ý            ◀── │  [logo] Chọn những ứng dụng bạn cần               │
│ Tìm ứng dụng         │         (trang chọn hiện nay, giữ nguyên)         │
│ Đã cài               │                                                   │
│ Cập nhật           3 │  ▌Văn phòng                                       │
│                      │   ( ) ONLYOFFICE   Văn bản, bảng tính...      (i) │
│                      │   ...                                             │
│ Đang cập nhật Zalo   │                                                   │
│ ████████░░░░ 60%     │                                                   │
└──────────────────────┴───────────────────────────────────────────────────┘
```

- Bốn mục, theo thứ tự: Gợi ý, Tìm ứng dụng, Đã cài, Cập nhật. Khi đã biết, mục Cập nhật hiện số ứng dụng có bản mới ở bên phải, màu chữ phụ.
- Mở App Center là vào Gợi ý. Mỗi mục chỉ dựng khi được mở lần đầu.
- Menu [≡] ở thanh bên có: Xuất danh sách ứng dụng…, Cài theo danh sách…, Giới thiệu.
- Khi có việc đang chạy, đáy thanh bên hiện việc đó và tiến độ (mục 7.9).
- Thanh tiêu đề của mỗi mục mang điều khiển riêng của mục: ô tìm kiếm, nút chuyển hai tab con, nút Kiểm tra lại.
- Lệnh mới để mở thẳng một mục: `caramos-app-center --page search|installed|updates`.
- Tệp `.desktop` có thêm hai mục chuột phải: "Ứng dụng đã cài" và "Cập nhật ứng dụng".

### 7.2 Gợi ý

Trang chọn hiện nay (`ui/wizard.py`) chuyển vào ô nội dung, không đổi hành vi. Vẫn giữ:

- các bước Văn phòng, Trình duyệt, Liên lạc…;
- nút Bỏ chọn tất cả, và nhớ những ứng dụng người dùng bỏ chọn;
- hỏi trước khi cài ứng dụng có cảnh báo;
- trang đang cài và trang xong như cũ.

Một thay đổi nhỏ: liên kết "Xem thêm" của mỗi bước, và liên kết tới apps.vietnamlinuxfamily.net ở đầu trang, giờ mở mục Tìm ứng dụng, lọc sẵn theo danh mục đó, thay vì mở trình duyệt.

Đăng nhập lần đầu (`--first-run`):

- cửa sổ vẫn mở ở mục Gợi ý, có nút "Để sau";
- quy tắc đóng cửa sổ giữ như cũ (`firstrun.closing_marks_done`);
- thanh bên vẫn hiện, người mới có thể bỏ qua nó.

Không có mạng thì mục Gợi ý hiện trang "Không có kết nối Internet" như bây giờ.

### 7.3 Tìm ứng dụng

```
┌ Tìm ứng dụng ─────── [ Tìm ứng dụng, gõ không dấu cũng được ] [Tất cả danh mục ▾] ┐
│                                                                                   │
│ ▌Có trong App Center                                                              │
│  [icon] Zalo           Nhắn tin, gọi điện. CaramOS đã thử.             [Cài đặt]  │
│ ▌Trên trang ứng dụng VNLF                                                         │
│  [icon] Krita          Vẽ tranh kỹ thuật số.                           [Cài đặt]  │
│  [icon] Fotollection   Quản lý ảnh.                               [Mở trang tải]  │
│  ...                                                                              │
│                                  [Xem thêm]                                       │
└───────────────────────────────────────────────────────────────────────────────────┘
```

**Dữ liệu.** App Center chỉ đọc API, không gửi gì về máy ngoài chữ tìm kiếm. User-Agent là `CaramOS-App-Center/<phiên bản>`.

- `GET https://apps-api.vietnamlinuxfamily.net/api/apps?q=&category=&page=&limit=`: danh sách, tối đa 50 ứng dụng một trang.
- `GET /api/apps/<slug>`: trang chi tiết. Có thêm `media` (biểu tượng, ảnh chụp màn hình) và `reviews`.
- `GET /api/categories`: 12 danh mục.

**Tìm.**

- Gõ xong 300 ms thì App Center hỏi API.
- Cùng lúc, nó tìm trong 50 ứng dụng của danh mục App Center, bỏ dấu như `_fold` của `ui/store.py`.
- Ứng dụng của App Center hiện trước, dưới tiêu đề "Có trong App Center". Chúng cài theo cách của App Center: Chrome bằng gói của Google, Zalo bằng công thức riêng.
- Kết quả từ API trùng với một ứng dụng của App Center (cùng mã Flathub, hay trùng `flathub_alias`) thì bỏ, không hiện hai lần.
- Ô tìm trống thì hiện 12 danh mục (tên tiếng Việt và số ứng dụng) và các ứng dụng nổi bật (`is_featured`).

**Trang chi tiết.** Trang này được đẩy vào `Adw.NavigationView`, có nút quay lại.

```
 ←  Krita
 [icon 64]  Krita                                              [Cài đặt]
            Vẽ tranh kỹ thuật số, vẽ truyện tranh.
            Từ Flathub, khoảng 300 MB. Của KDE, giấy phép GPL-3.0.
            Được chấm 4,6 trên 5 qua 12 lượt đánh giá.
 [ảnh chụp màn hình, lướt ngang]
 ▌Giới thiệu
  Mô tả tiếng Việt; không có thì tiếng Anh.
 ▌Liên kết
  Trang chủ                                                          ›
  Mã nguồn                                                           ›
  Xem trên trang ứng dụng VNLF                                       ›
```

**Nút trên trang chi tiết.**

- Ứng dụng có mã Flathub hợp lệ: nút Cài đặt. App Center cài cho cả máy từ Flathub, đúng như liên kết cài hiện nay: lệnh `flathub-install`, kiểm runtime, lấy dung lượng từ Flathub qua `flathub.py`. Đã cài thì có Mở và Gỡ.
- Ứng dụng không có mã Flathub: nút "Mở trang tải về" mở `download_url` (không có thì `website_url`) trong trình duyệt, kèm câu "App Center chưa cài được ứng dụng này. Trang của nhà làm có hướng dẫn cài."
- App Center không bao giờ chạy `install_command`. Đó là chữ do cộng đồng gõ, App Center không kiểm được.
- Ứng dụng của danh mục App Center dùng trang chi tiết hiện nay (`ui/detail.py`), có điểm mạnh và điều cần biết.

**Bộ nhớ đệm.** Nằm trong `~/.cache/caramos-app-center/`, tối đa khoảng 50 MB; quá thì xóa cái cũ nhất.

- Kết quả API giữ 1 giờ. Biểu tượng giữ 30 ngày.
- Ảnh chụp màn hình chỉ tải khi mở trang chi tiết, thu nhỏ khi hiện, bỏ khỏi bộ nhớ khi rời trang.

**Không có mạng, hay API lỗi.** Hiện trang trạng thái "Không có kết nối Internet" hoặc "Trang ứng dụng đang không trả lời", có nút Thử lại. Mục Đã cài và phần đã biết của mục Cập nhật vẫn dùng được.

### 7.4 Đã cài

Đây là phần quan trọng nhất. Nó hiện mọi thứ trên máy theo từng mục người dùng hiểu được, không theo từng gói.

```
┌ Đã cài ─────────── [ Ứng dụng của bạn | Hệ thống ] ──────── [Tìm trong máy] [Lọc ▾] ┐
│                                                                                     │
│ ▌Có cửa sổ                                                          38 ứng dụng     │
│  [icon] Zalo         Nhắn tin, gọi điện.              [Cập nhật] [Cài lại] [Gỡ]     │
│  [icon] ONLYOFFICE   Soạn văn bản, bảng tính, trình chiếu.        [Cài lại] [Gỡ]    │
│  [icon] Tệp          Xem và sắp xếp tệp.                      Cần cho hệ thống      │
│ ▌Chạy ngầm, không có cửa sổ                                                         │
│  [icon] nginx        Máy chủ web. Đang chạy.                      [Cài lại] [Gỡ]    │
│ ▌Lệnh trong Terminal                                                                │
│  [icon] git          Quản lý phiên bản mã nguồn.                  [Cài lại] [Gỡ]    │
│ ▌Trang web                                                                          │
│  [icon] Mini Mouse   Trang tập dùng chuột cho bé.                 [Cài lại] [Gỡ]    │
└─────────────────────────────────────────────────────────────────────────────────────┘
```

```
┌ Đã cài ─────────── [ Ứng dụng của bạn | Hệ thống ] ──────── [Tìm trong máy] [Lọc ▾] ┐
│ ▌Thành phần CaramOS                                                                 │
│  [logo] Cập nhật CaramOS   Nhận bản sửa lỗi và tính năng mới.  [Mở Trung tâm cập nhật]
│  [icon] App Center         Ứng dụng này. Tự cập nhật hằng ngày.   Cần cho hệ thống  │
│  [icon] Bộ gõ tiếng Việt   Gõ tiếng Việt.                         Cần cho hệ thống  │
│ ▌Chạy cùng phiên đăng nhập                                                          │
│  [icon] Biểu tượng mạng    Hiện Wi-Fi và mạng ở khay hệ thống.    Cần cho hệ thống  │
│  [icon] CopyQ              Nhớ những gì bạn đã sao chép.          [Cài lại] [Gỡ]    │
│ ▌Dịch vụ nền                                              32 dịch vụ đang chạy      │
│  [icon] In ấn              Nhận lệnh in, gửi tới máy in. Đang chạy. [Cài lại] [Gỡ]  │
│  [icon] Kết nối mạng       Wi-Fi, mạng dây, VPN. Đang chạy.       Cần cho hệ thống  │
│ ▌Công cụ cài đặt                                                                    │
│  [icon] Ổ đĩa              Xem và định dạng ổ đĩa, USB.           [Cài lại] [Gỡ]    │
│ ▌Driver và nhân Linux                                                               │
│  [icon] Nhân Linux 6.14    Máy đang dùng bản này.                 Cần cho hệ thống  │
│  [icon] Nhân Linux 6.8     Bản cũ, máy không dùng.                           [Gỡ]   │
│  [icon] Driver NVIDIA 580  Cho card đồ họa NVIDIA.           [Mở Kiểm tra driver]   │
│ ▌Thư viện và thành phần dùng chung          1.009 thành phần, khoảng 2,1 GB  [Xem]  │
└─────────────────────────────────────────────────────────────────────────────────────┘
```

#### Một "mục" gồm những gì

Một mục là thứ người dùng hiểu là một ứng dụng hay một thành phần. Nó có:

- mã ổn định, ví dụ `catalog:zalo-full`, `flatpak:org.kde.krita`, `deb:nginx` (theo gói nguồn), `appimage:<đường dẫn>`, `web:minimouse`, `autostart:<tên tệp>`, `kernel:6.14.0-37`;
- tên hiển thị và biểu tượng: lấy từ launcher, Flatpak, danh mục App Center, hay biểu tượng chung theo loại;
- loại: có cửa sổ, chạy ngầm (dịch vụ), lệnh trong Terminal, trang web, chạy cùng phiên đăng nhập, công cụ cài đặt, nhân Linux, driver, thành phần CaramOS, thư viện;
- tab: Ứng dụng của bạn hay Hệ thống;
- nguồn: danh mục App Center, Flathub, kho Ubuntu hay Mint, kho CaramOS, kho khác (ghi tên kho), AppImage, có sẵn trong CaramOS;
- ngày cài nếu biết, từ nhật ký apt `history.log`, lịch sử Flatpak, hay tệp trạng thái của công thức;
- những gói, mã Flatpak, tệp thuộc mục: dùng cho Chi tiết, dung lượng, và lúc gỡ;
- launcher, dịch vụ (unit), lịch chạy, mục tự mở của nó;
- câu giải thích;
- khóa hay không, và vì sao;
- phiên bản đang cài, và bản mới nếu có.

#### Nguồn dữ liệu

Tất cả đọc được không cần quyền root:

- `dpkg-query -W`, chạy một lần: tên, gói nguồn (`${source:Package}`), phiên bản, trạng thái, `Installed-Size`, `Essential`, `Priority`, `Section`, mô tả ngắn.
- `/var/lib/apt/extended_states`: gói được kéo theo tự động.
- `/var/log/installer/initial-status.gz`: gói có lúc cài máy.
- `/var/log/apt/history.log` và các bản `.gz`: ai cài gì, khi nào.
- Danh sách tệp của gói: `dpkg-query -S` một lần cho mọi launcher và unit; `/var/lib/dpkg/info/<gói>.list` cho những gói cần biết có lệnh trong `/usr/bin` hay không.
- Launcher:
  - các thư mục: `/usr/share/applications`, `/usr/local/share/applications`, `~/.local/share/applications`, và thư mục `exports` của Flatpak (cả hệ thống lẫn người dùng);
  - tôn trọng `NoDisplay`, `Hidden`, `OnlyShowIn` và `NotShowIn` theo phiên đang chạy.
- Flatpak: `flatpak list --app` và `--runtime`, cả `--system` lẫn `--user`, với các cột application, name, version, size, installation, origin.
- systemd: D-Bus `org.freedesktop.systemd1` (`ListUnits`, `ListUnitFiles`), cho cả dịch vụ hệ thống lẫn dịch vụ của người dùng.
- Mục tự mở: `/etc/xdg/autostart` và `~/.config/autostart`.
- Công thức của App Center: qua `detect.py`. Tệp trạng thái của Zalo, `/var/lib/caramos-ota/zalo-appimage.json`, có trường `tag`. Launcher trang web nằm trong `webapp.LAUNCHER_DIR`.
- Danh mục App Center: gom các gói của một ứng dụng thành một mục (Gõ tiếng Trung là 5 gói, Remmina là 4 gói). Tên, biểu tượng và mô tả tiếng Việt lấy từ danh mục.
- Tiến trình: `/proc` và cgroup (xem phần RAM).
- Gói do các bản cập nhật CaramOS thêm vào máy, kể cả các bản cũ: ví dụ CopyQ, xclip, fastfetch, systemd-zram-generator. Các migration của caramos-ota cài chúng bằng `context.apt_install`.
  - Lý do cần biết: máy cài từ ISO cũ có những gói này mà `initial-status.gz` không có. Không nhận ra thì chúng bị xếp nhầm là "Bạn tự cài" và lọt vào tệp xuất danh sách.
  - App Center tự nhận ra, không sửa caramos-ota. Nó dùng hai nguồn: các lần cài trong `history.log` do dịch vụ cập nhật của CaramOS chạy (người làm tìm dấu hiệu nhận biết trên máy ảo), và một danh sách viết tay trong `classify.json`. Mỗi khi một migration mới thêm gói, danh sách này được cập nhật theo.
  - Những gói này tính là "Có sẵn trong CaramOS", và không vào tệp xuất (mục 7.10).

#### Gom gói thành mục

Áp các quy tắc theo thứ tự:

1. Mỗi ứng dụng của danh mục App Center đã cài là một mục. Nó gồm các gói hay mã Flatpak của ứng dụng đó.
2. Mỗi ứng dụng Flatpak là một mục. Runtime Flatpak vào nhóm "Thư viện và thành phần dùng chung".
3. Gói deb gom theo gói nguồn.
   - Ví dụ `nginx` và `nginx-common` cùng gói nguồn `nginx`, thành một mục "nginx"; dịch vụ `nginx.service` thuộc `nginx-common` cũng về mục này.
   - LibreOffice có hàng chục gói `libreoffice-*`, gom thành một mục.
4. Một nhóm gói nguồn có dòng riêng khi nó có ít nhất một trong những thứ sau:
   - launcher hiện trong menu;
   - dịch vụ hay lịch chạy định kỳ;
   - mục tự mở;
   - lệnh trong `/usr/bin` hay `/usr/sbin`, nếu người dùng tự cài nó: không có lúc cài máy, không phải gói kéo theo;
   - là nhân Linux hay driver;
   - là thành phần CaramOS.

   Nhóm nào không có những thứ đó thì vào "Thư viện và thành phần dùng chung".
5. Gói kéo theo tự động không có dòng riêng, trừ khi chính nó có launcher hay dịch vụ.

Không biết chắc một mục có sẵn hay người dùng tự cài thì ghi "Có trên máy", không đoán. Máy không có `initial-status.gz` (máy cài lâu, hay phiên chạy thử từ USB) thì người làm chọn cách đoán an toàn.

#### Chia hai tab

Nguyên tắc: Ứng dụng của bạn là những thứ người dùng mở ra dùng hay tự cài. Hệ thống là những thứ máy cần để chạy.

**Ứng dụng của bạn** gồm:

- mọi ứng dụng của danh mục App Center đã cài, mọi ứng dụng Flatpak, AppImage có launcher, và trang web của App Center;
- mọi mục có launcher hiện trong menu, kể cả ứng dụng có sẵn như Firefox, Tệp, Máy tính. Trừ công cụ cài đặt hệ thống, tức launcher có `Categories` chứa `Settings`, hoặc thuộc gói của Cinnamon, Xfce, Mint hay CaramOS mà không phải ứng dụng dùng hằng ngày;
- mọi mục người dùng tự cài có dịch vụ hay lệnh: nginx, Docker, MySQL, git.

Mục có cửa sổ mà bị khóa (Tệp) vẫn nằm ở Ứng dụng của bạn. Thay cho nút Gỡ, nó ghi "Cần cho hệ thống".

**Hệ thống** gồm mọi thứ còn lại, chia thành các nhóm:

- Thành phần CaramOS.
- Chạy cùng phiên đăng nhập: các mục tự mở của hệ thống, ví dụ bộ gõ, biểu tượng mạng, Bluetooth, thông báo cập nhật. Đây là "các tiến trình nhỏ" chủ dự án nói tới.
- Dịch vụ nền có sẵn. Chỉ hiện dịch vụ đang chạy, đang bật cùng máy, hay đang lỗi. Dịch vụ khác nằm sau nút "Hiện cả dịch vụ đang tắt".
- Công cụ cài đặt.
- Driver và nhân Linux.
- Thư viện và thành phần dùng chung: thu gọn, chỉ có một dòng tổng. Bấm Xem thì mở danh sách tìm được. Trong danh sách này không có nút nào, chỉ có Chi tiết.

Một tệp phân loại đóng gói kèm, `usr/share/caramos-app-center/classify.json`, sửa cho những trường hợp quy tắc chung xếp sai. Những ví dụ sau phải đúng:

- Ứng dụng của bạn: Zalo, ONLYOFFICE, Firefox, Tệp, nginx, git.
- Hệ thống: Cập nhật CaramOS, bộ gõ, In ấn (cups), Kết nối mạng (NetworkManager), nhân Linux, libgtk.

#### Câu giải thích

Mỗi mục có một câu tiếng Việt nói nó làm gì. Lấy theo thứ tự:

1. Danh mục App Center: 50 ứng dụng đã có câu tiếng Việt.
2. Tệp giải thích mới, viết tay, đóng gói kèm: `usr/share/caramos-app-center/explain.json`, khoảng 150 mục cho những thứ hay gặp:
   - thành phần CaramOS;
   - dịch vụ có sẵn: in, mạng, Bluetooth, âm thanh, tường lửa, lịch chạy việc…;
   - phần mềm máy chủ người rành hay cài: nginx, Apache, MySQL, MariaDB, PostgreSQL, Redis, Docker, SSH, Samba, FTP, PHP-FPM, Node.js…;
   - lệnh hay dùng: git, curl, htop, pip…;
   - phần mềm điều khiển từ xa: AnyDesk, TeamViewer, RustDesk.
3. `Comment[vi]` hay `GenericName[vi]` trong launcher.
4. Mô tả của gói qua apt: lấy bản dịch tiếng Việt nếu máy có, không thì tiếng Anh.

Mục chạy ngầm còn có câu cố định trong trang chi tiết: "Dịch vụ này chạy ngầm, không có cửa sổ. Bạn dùng nó qua trình duyệt, qua ứng dụng khác, hoặc qua tệp cấu hình." Cách dùng cụ thể, như địa chỉ hay đường dẫn tệp cấu hình, nằm trong phần Chi tiết.

#### Dung lượng

- Gói deb: tổng `Installed-Size` của các gói trong mục.
- Flatpak: kích thước của ứng dụng. Runtime dùng chung tính riêng, có ghi rõ.
- AppImage: kích thước tệp.
- Trang chi tiết có thêm dòng "Dữ liệu của bạn" cho ứng dụng Flatpak (`~/.var/app/<mã>`) và Zalo. Con số này chỉ tính khi mở trang, vì có thể chậm.
- Làm tròn kiểu Việt: "khoảng 210 MB", "khoảng 1,3 GB".

#### RAM

App Center chỉ tính RAM cho mục đang chạy, và ghi "Đang dùng khoảng 420 MB RAM".

**Tiến trình của người dùng.** Tính tổng PSS từ `/proc/<pid>/smaps_rollup`. Gán tiến trình cho mục theo thứ tự:

1. Cgroup scope: Flatpak dùng `app-flatpak-<mã>-*.scope`. Scope của launcher dùng được nếu môi trường làm việc có tạo.
2. Biến `APPIMAGE` (đọc được với tiến trình của chính người dùng).
3. Tệp chạy (`/proc/<pid>/exe`) thuộc gói nào.
4. Tiến trình con không gán được thì tính cho tiến trình cha.

**Dịch vụ hệ thống.** Lấy bộ nhớ của cgroup dịch vụ: `/sys/fs/cgroup/system.slice/<unit>/memory.current`, trừ bộ nhớ đệm tệp trong `memory.stat`. Các tệp này đọc được không cần root.

**Khi nào tính.** Khi mở mục Đã cài, và khi bấm Làm mới. App Center không tự quét liên tục, vì máy 2 GB.

#### Lọc, sắp xếp, tìm

Danh sách gọn: mỗi dòng có tên và một câu. Dung lượng và RAM nằm trong trang chi tiết, và hiện ở bên phải dòng khi danh sách đang sắp theo nó.

- Lọc: Tất cả, Bạn tự cài, Có sẵn trong CaramOS, Có bản mới, Tự mở khi đăng nhập, Đang chạy.
- Sắp xếp:
  - theo tên;
  - theo dung lượng, dòng hiện "210 MB";
  - theo RAM đang dùng, dòng hiện "420 MB RAM".
- Ô "Tìm trong máy" tìm bỏ dấu trong tên, câu giải thích và tên gói.

#### Nút bên phải mỗi dòng

Chủ dự án yêu cầu ba nút:

- Cập nhật: chỉ hiện khi có bản mới. Dùng nút xanh nhạt `.tinted`.
- Cài lại: cài lại đúng bản đang có, giữ nguyên dữ liệu và cài đặt của người dùng.
- Gỡ: hỏi trước (mục 7.7). Mục bị khóa không có nút này, thay bằng chữ phụ "Cần cho hệ thống".

Ngoại lệ và cách dùng:

- Mục có công cụ riêng hiện một nút mở công cụ đó, thay cho ba nút. Cập nhật CaramOS mở Trung tâm cập nhật. Driver mở Kiểm tra driver.
- Cửa sổ hẹp dưới 720 sp: ba nút gom vào một nút menu.
- Bấm vào dòng, ngoài các nút, thì mở trang chi tiết.

#### Trang chi tiết của một mục đã cài

```
 ←  nginx
 [icon 64] nginx                                              [Cài lại] [Gỡ]
           Máy chủ web: đưa trang web tới máy khác trong mạng.
           Dịch vụ này chạy ngầm, không có cửa sổ. Bạn dùng nó qua trình duyệt,
           qua ứng dụng khác, hoặc qua tệp cấu hình.
 ▌Trên máy này
  Nguồn                  Bạn cài từ kho Ubuntu ngày 4/12/2026.
  Phiên bản              1.24.0
  Dung lượng             Khoảng 3 MB.
  RAM                    Đang dùng khoảng 12 MB.
  Cập nhật lần cuối      Chưa cập nhật lần nào.
 ▌Dịch vụ
  nginx.service          Đang chạy từ 9:02 hôm nay.       [Dừng] [Khởi động lại]
  Chạy cùng máy                                                     [công tắc]
  Nhật ký                                                        [Xem nhật ký]
 ▸ Chi tiết
   Gói: nginx 1.24.0-2ubuntu7, nginx-common 1.24.0-2ubuntu7. Tệp cấu hình: /etc/nginx.
```

Mục có cửa sổ có thêm nút Mở. Mục có tệp tự mở có thêm công tắc "Tự mở khi đăng nhập".

#### Tự mở khi đăng nhập

- Mục nào có tệp tự mở (của nó, hay của gói nó) thì có công tắc trong trang chi tiết. Bộ lọc "Tự mở khi đăng nhập" gom các mục này lại.
- Tắt: App Center ghi tệp `~/.config/autostart/<cùng tên>.desktop` với `Hidden=true`. Cinnamon và Xfce đều hiểu dòng này. Cinnamon còn đọc `X-GNOME-Autostart-enabled=false`, nên ghi cả hai.
- Bật lại: nếu chính App Center tạo tệp đè thì xóa nó, không thì ghi `Hidden=false`.
- Chỉ áp cho tài khoản đang dùng, không cần mật khẩu.
- Chỉ hiện những mục chạy trong phiên hiện tại: `OnlyShowIn` và `NotShowIn` khớp `XDG_CURRENT_DESKTOP`.
- Một số mục bị khóa, không tắt được: bộ gõ (Fcitx 5, Lotus), biểu tượng mạng, tác tử polkit, phần cập nhật CaramOS và thông báo của nó, các phần Cinnamon hay Xfce cần cho phiên. Danh sách nằm trong `protected.json` (mục 7.7).

#### Điều khiển dịch vụ

Phần này nằm trong trang chi tiết của mục có dịch vụ (xem hình trên).

- Trạng thái viết bằng chữ, theo DESIGN.md:
  - "Đang chạy": màu xanh;
  - "Đã dừng": màu chữ phụ;
  - "Bị lỗi": màu đỏ, kèm một câu ngắn lấy từ `Result` của unit.
- Nút: Chạy, Dừng, Khởi động lại, và công tắc Chạy cùng máy.
  - Dịch vụ hệ thống: làm qua helper, cần mật khẩu (giữ 5 phút).
  - Dịch vụ của người dùng (`systemctl --user`): không cần mật khẩu.
- Nhật ký: 200 dòng cuối (`journalctl -u <unit> -n 200 -o short-iso`), phông monospace, có nút Sao chép.
  - Tài khoản thuộc nhóm `adm` (tài khoản tạo lúc cài máy) đọc trực tiếp được.
  - Không đọc được thì có nút "Xem bằng quyền quản trị", chạy qua helper.
- Dịch vụ bị khóa không có nút Dừng hay công tắc Chạy cùng máy. Nó ghi "Cần cho hệ thống" và một câu vì sao. Danh sách nằm trong `protected.json`: dbus, systemd-*, NetworkManager, lightdm, polkit, udisks2, accounts-daemon, AppArmor, dịch vụ và lịch chạy của phần cập nhật CaramOS, và những gì phiên đăng nhập hiện tại cần.
- Lịch chạy định kỳ (timer) hiện trong trang chi tiết của mục chủ, điều khiển cùng kiểu.

### 7.5 Cập nhật

```
┌ Cập nhật ───────────────────────────────────────────────────────── [Kiểm tra lại] ┐
│ Máy vẫn tự cập nhật ngầm như trước. Ở đây bạn cập nhật ngay, không phải chờ.      │
│ Kiểm tra lần cuối lúc 9:12 hôm nay.                                               │
│                                                                                   │
│ ▌Có bản mới                                                    [Cập nhật tất cả]  │
│  [icon] Zalo                 Có bản 26.11.20, máy đang dùng 26.10.11.  [Cập nhật] │
│  [icon] Google Chrome        Có bản 132.0, máy đang dùng 131.0.        [Cập nhật] │
│  [icon] Thành phần hệ thống  126 thành phần, tải khoảng 310 MB.             [Xem] │
│  [logo] CaramOS              Cập nhật qua Trung tâm cập nhật. [Mở Trung tâm cập nhật]
│                                                                                   │
│ ▌Đã cập nhật gần đây                                                              │
│  Hôm nay          Zalo 26.11.20, LibreOffice 24.8.3 và 42 thành phần hệ thống.    │
│  Hôm qua          Google Chrome 132.0.                                            │
│  Thứ Năm, 3/12    Firefox 133.0.                                                  │
└───────────────────────────────────────────────────────────────────────────────────┘
```

#### Lấy bản mới

- apt: đọc danh sách gói có sẵn trên máy bằng python3-apt. Việc này không cần root và không giữ khóa. App Center so bản đang cài với bản sẽ cài, tôn trọng pin của CaramOS và gói đang giữ. Phần cập nhật CaramOS và Trình cập nhật của Mint làm mới danh sách này hằng ngày.
- Flatpak: `flatpak remote-ls --updates`, cả hệ thống lẫn người dùng. Cần mạng.
- Zalo: so `tag` trong tệp trạng thái với bản mới nhất có bản ZaDark x86_64 trên `VN-Linux-Family/zalo-for-linux`. Dùng đúng quy tắc chọn bản của công thức `zalo-full`.
  - GitHub API chỉ cho 60 lần một giờ mỗi địa chỉ IP. Phòng máy 30 máy chung một IP rất dễ chạm giới hạn.
  - Vì vậy mỗi máy hỏi tối đa một lần mỗi 6 giờ và lưu kết quả, hoặc dùng trang `releases/latest`, trang này không tính vào giới hạn API.
- Công thức có thêm kho apt của nhà làm (ví dụ Chrome, Edge) thì bản mới tới qua apt như gói thường. Công thức không có kho (ví dụ Zoom, WPS) thì bản này chưa báo bản mới; bấm Cài lại sẽ tải bản mới nhất. Người làm kiểm từng công thức.
- App Center tự cập nhật hằng ngày qua phần cập nhật CaramOS, không hiện ở đây. CaramOS hiện một dòng, bấm thì mở Trung tâm cập nhật.

#### Gom

- Bản mới của apt được gán vào mục (mục 7.4).
- Mục thuộc tab Ứng dụng của bạn hiện từng dòng.
- Phần còn lại gom thành một dòng "Thành phần hệ thống". Bấm Xem để thấy danh sách: tên mục hay tên gói, bản cũ, bản mới. Từ đó có thể cập nhật riêng từng thành phần.

#### Cập nhật tất cả

Một việc gồm mọi dòng, trừ CaramOS.

- Với apt: `apt-get install --only-upgrade <các gói>`. Không gỡ gì. Nếu bản mới của gói nào đòi gỡ một gói khác, gói đó được để lại, kèm câu "Gói này cần cập nhật qua Trung tâm cập nhật".
- Nhân Linux và driver đồ họa không cập nhật từ App Center. Trình cập nhật của Mint và Kiểm tra driver lo phần này, vì cập nhật sai có thể làm máy không khởi động được.

#### Kiểm tra lại

- Làm mới Flatpak và Zalo, và đọc lại danh sách gói apt có sẵn trên máy: không cần mật khẩu.
- Nếu danh sách gói apt đã cũ hơn 24 giờ, nút này làm mới thêm danh sách đó từ mạng (`apt-get update`, lệnh `apt-refresh` của helper). Việc này cần quyền root nên hỏi mật khẩu. Trên trang có câu: "Danh sách phần mềm đã cũ hơn một ngày. Làm mới cần mật khẩu quản trị."
- Bình thường danh sách không cũ tới vậy, vì phần cập nhật CaramOS và Trình cập nhật của Mint làm mới nó hằng ngày. Không thêm đường chạy quyền root nào không cần mật khẩu.

#### Lịch sử "Đã cập nhật gần đây"

Lịch sử 30 ngày gần nhất, gom theo ngày. Nó ghi cả những lần máy tự cập nhật ngầm, nên người dùng thấy được "máy đã tự cập nhật Chrome hôm qua".

- apt: dòng `Upgrade:` trong `/var/log/apt/history.log` và các bản `.gz`, gán vào mục. Thành phần hệ thống được đếm gộp.
- Flatpak: `flatpak history`.
- Công thức (Zalo…): helper ghi một dòng mỗi lần cài, cập nhật hay cài lại vào `/var/log/caramos-app-center/history.jsonl`. Root ghi tệp này, ai cũng đọc được.

Trang chi tiết của mỗi mục trong Đã cài cũng có dòng "Cập nhật lần cuối".

### 7.6 Lời

- Theo DESIGN.md: lời thường, câu chủ động, nút nói đúng việc sẽ xảy ra.
- Một việc giữ một tên suốt luồng:
  - Cài đặt, Đang cài…, Đã cài;
  - Cập nhật, Đang cập nhật…, Đã cập nhật;
  - Gỡ, Đang gỡ…, Đã gỡ;
  - Cài lại, Đang cài lại…, Đã cài lại.
- Không nói với người dùng các từ: gói, PPA, systemd, unit, daemon, dependency, migration, repository.
  - Thay bằng: "thành phần", "dịch vụ chạy ngầm", "thành phần đi kèm", và "kho phần mềm" (chỉ khi buộc phải nói).
  - Tên gói và tên unit chỉ nằm trong Chi tiết.
- Ngày giờ kiểu Việt: "9:12 hôm nay", "Hôm qua", "Thứ Năm, 3/12", "4/12/2026".
- Số kiểu Việt: "1.009", "2,1 GB".
- Mọi chuỗi mới có trong `po/vi.po` và có bản tiếng Anh.

### 7.7 Gỡ an toàn

Mỗi lần Gỡ:

1. App Center mô phỏng việc gỡ (`apt-get -s remove`, không cần root) để biết:
   - mọi gói sẽ bị gỡ theo;
   - các gói kéo theo mà chỉ mục này dùng, sẽ thành thừa sau khi gỡ.

   Những gói thừa đó được gỡ luôn. Gói thừa có từ trước thì không đụng tới.
2. Nếu danh sách bị gỡ theo có thứ bị khóa, App Center không cho gỡ và nói rõ: "Gỡ Thunderbird sẽ kéo theo cinnamon, phần CaramOS cần để chạy. App Center không gỡ, máy không thay đổi gì." Danh sách gói nằm trong Chi tiết.
3. Nếu không có thứ bị khóa, App Center hiện hộp thoại xác nhận bằng lời thường. Hộp thoại nói:
   - gỡ gì, và gỡ theo gì: tên mục người dùng hiểu được, còn tên gói nằm trong Chi tiết;
   - dịch vụ nào sẽ dừng;
   - dữ liệu nào giữ lại: tệp cấu hình trong `/etc` và dữ liệu trong thư mục nhà vẫn còn.
4. Ngay trước khi gỡ, helper mô phỏng lại. Nó từ chối nếu kết quả khác lần mô phỏng của giao diện (máy đổi giữa chừng), hoặc nếu việc gỡ chạm thứ bị khóa. Helper là chốt chặn cuối, không tin giao diện.

```
 Gỡ nginx?
 nginx đang chạy và đưa trang web tới máy khác trong mạng. Gỡ xong, các trang đó ngừng.
 Gỡ theo: nginx-common, chỉ nginx dùng thành phần này.
 Tệp cấu hình trong /etc/nginx vẫn giữ lại.
                                                          [Hủy]  [Gỡ]
```

**Những thứ bị khóa** (không gỡ, không dừng, không tắt được). Danh sách nằm trong `usr/share/caramos-app-center/protected.json` (root sở hữu, đóng gói kèm), cộng với các quy tắc tự tính:

- gói có `Essential: yes` hay `Priority: required`;
- apt, dpkg, systemd, dbus, sudo, polkit, pkexec, NetworkManager, lightdm, grub và shim, AppArmor;
- nhân Linux đang chạy và nhân mới nhất;
- phiên đăng nhập đang chạy: gói meta của Cinnamon hay Xfce (`mint-meta-*`) và các thành phần chính của nó;
- thành phần CaramOS: phần cập nhật CaramOS (`caramos-ota`), App Center (`caramos-app-center`), bộ gõ (Fcitx 5, Lotus), thương hiệu và cấu hình CaramOS, Trung tâm điều khiển của bản Xfce…;
- driver đồ họa đang dùng (NVIDIA): không gỡ ở đây; dòng của nó mở Kiểm tra driver.

Người làm lập danh sách đầy đủ trên máy ảo cài mới cả hai bản. Chủ dự án xem lại danh sách này.

**Thứ do bản cập nhật CaramOS thêm** (CopyQ, fastfetch, zram…): cho gỡ. Chủ dự án chốt ngày 5/12 là không sửa caramos-ota để nhớ những thứ đã gỡ. Vì vậy, nếu một bản cập nhật sau đụng tới thứ đó, nó có thể quay lại.

- Hộp thoại gỡ nói trước: "CopyQ do CaramOS thêm qua bản cập nhật. Một bản cập nhật sau có thể cài lại nó."
- Ghi chú cho người viết migration sau này: migration nào đụng tới một gói đã có từ trước phải chịu được việc gói đó không còn. Nó cài lại gói, hoặc bỏ qua, nhưng không được lỗi, vì một migration lỗi sẽ chặn mọi bản cập nhật sau đó.

**Chỉ cảnh báo, không khóa:**

- gỡ trình duyệt cuối cùng trên máy: "Máy sẽ không còn trình duyệt nào";
- gỡ bộ văn phòng cuối cùng;
- tắt tường lửa (`ufw`);
- dừng Veyon trên máy phòng máy: "Máy giáo viên sẽ không thấy máy này".

### 7.8 Phần chạy quyền root (helper)

Trước đây helper chỉ nhận mã ứng dụng trong danh mục. Giờ nó nhận cả tên gói và tên dịch vụ do người dùng chọn. Nguyên tắc cũ được nới, nhưng:

- mọi đầu vào được kiểm chặt;
- vẫn cần mật khẩu quản trị;
- polkit chỉ giữ quyền cho chính tiến trình App Center đã nhập mật khẩu.

Giữ nguyên các lệnh cũ: `install` và `remove` theo mã danh mục, `flathub-install` và `flathub-remove`. Thêm các lệnh sau:

| Lệnh | Làm gì | Kiểm tra |
|---|---|---|
| `pkg-upgrade <gói>...` | `apt-get install --only-upgrade` | tên hợp `DEB_RE`; gói đã cài; không phải nhân Linux hay driver; mô phỏng không gỡ gì |
| `pkg-reinstall <gói>...` | `apt-get install --reinstall` | gói đã cài; bản đang cài còn tải được |
| `pkg-remove <gói>...` | gỡ, cùng các gói thừa do lần gỡ này tạo ra | mô phỏng lại; không chạm `protected.json` |
| `pkg-install <gói>...` | chỉ dùng cho "Cài theo danh sách" | tên hợp lệ; có trong kho đang bật; mô phỏng không gỡ gì |
| `flathub-install` / `-remove` / `-update` / `-reinstall <mã>...` | nhiều mã một lần | `is_flathub_id` |
| `recipe-reinstall <mã danh mục>` | chạy lại công thức; với Zalo là tải bản mới nhất | mã có trong danh mục |
| `service start\|stop\|restart\|enable\|disable <unit>` | `systemctl` | tên unit hợp lệ, là `.service` hay `.timer` đã nạp; không bị khóa |
| `service-log <unit>` | `journalctl -u <unit> -n 200` | như trên |
| `apt-refresh` | `apt-get update` | — |

Mọi lệnh, cũ và mới:

- vẫn dùng khóa `/run/caramos-app-center.lock`;
- chờ khóa dpkg tới 600 giây, và chờ debconf;
- tự sửa dpkg bị ngắt giữa chừng (`dpkg --configure -a`);
- trả tiến độ bằng dòng JSON như hiện nay;
- ghi một dòng vào `/var/log/caramos-app-center/history.jsonl`: giờ, lệnh, mục, kết quả.

Helper đọc `protected.json` từ đường dẫn cố định, không đọc từ biến môi trường hay tham số, như với danh mục hiện nay.

Lời hỏi mật khẩu của polkit đổi cho đúng việc mới: "Cần mật khẩu để cài, gỡ, cập nhật ứng dụng hoặc điều khiển dịch vụ".

### 7.9 Mỗi lúc một việc

Helper chỉ chạy một việc một lúc, nhờ khóa sẵn có. Trên giao diện:

- Việc đang chạy hiện tiến độ ngay trên dòng của mục ("Đang cập nhật… 45%"), và ở đáy thanh bên ("Đang cập nhật Zalo"). Bấm vào đáy thanh bên thì tới mục đó.
- Trong lúc đó, các nút Cài đặt, Gỡ, Cập nhật, Cài lại khác tạm mờ, chú thích "Chờ việc đang làm xong". Bản này chưa có hàng chờ.
- Chuyển sang mục khác thì việc vẫn chạy.
- Đóng cửa sổ khi đang làm: giữ cách làm hiện nay, App Center chạy ẩn cho xong rồi báo.
- Chạy hay dừng dịch vụ xong nhanh, chỉ hiện vòng quay tại chỗ.
- Cài từ trang Gợi ý và cài theo danh sách dùng trang đang cài chiếm ô nội dung như bây giờ.

### 7.10 Cài giống máy này

Dành cho phòng máy và doanh nghiệp: cài xong một máy mẫu, xuất danh sách, mang qua USB tới các máy khác, nhập vào là cài đủ.

**Xuất** (menu [≡], Xuất danh sách ứng dụng…). App Center lưu tệp `danh-sach-ung-dung-<ngày>.caramos-apps`, nội dung JSON:

```json
{
  "format": "caramos-apps",
  "version": 1,
  "exported": "2026-12-05T10:00:00+07:00",
  "caramos": "1.5.4.4",
  "edition": "cinnamon",
  "catalog": ["zalo-full", "onlyoffice", "google-chrome"],
  "flathub": ["org.kde.krita"],
  "apt": ["nginx", "git"]
}
```

- Tệp gồm:
  - ứng dụng của danh mục App Center đã cài;
  - ứng dụng Flathub khác;
  - gói apt người dùng tự cài từ kho Ubuntu, Linux Mint hay CaramOS. Gói từ kho khác chỉ có mặt nếu thuộc một ứng dụng của danh mục. Gói do bản cập nhật CaramOS thêm thì không có mặt: máy nhận đã có, hoặc sẽ nhận qua chính bản cập nhật.
- Tệp không gồm: tên máy, tên người dùng, dữ liệu, cài đặt, trạng thái dịch vụ, mục tự mở. Bản sau có thể thêm.

**Nhập** (menu [≡], Cài theo danh sách…, hoặc nhấp đúp tệp `.caramos-apps`). Nhấp đúp được nhờ một kiểu MIME và một launcher mới, như với tệp .exe hiện nay.

```
 Cài theo danh sách
 Danh sách từ một máy CaramOS 1.5.4 bản Cinnamon, xuất ngày 5/12/2026.
 ▌Sẽ cài                                          12 ứng dụng, khoảng 2,4 GB
  [x] Zalo
  [x] ONLYOFFICE
  [x] Krita
  ...
 ▌Đã có trên máy                                                5 ứng dụng
 ▌Không cài được                                                2 ứng dụng
  foo            Không có trong kho phần mềm của máy này.
  bar            Cài nó sẽ gỡ một phần của hệ thống.
                                              [Hủy]  [Cài 12 ứng dụng]
```

- Tệp được đọc chặt:
  - đúng định dạng;
  - mã hợp `ID_RE`, `FLATPAK_RE` hay `DEB_RE`;
  - tối đa 200 mục.

  Sai thì báo "Tệp này không phải danh sách ứng dụng của CaramOS".
- Mô phỏng trước khi cài. Gói nào kéo theo việc gỡ thứ gì đó thì bị bỏ ra, ghi trong "Không cài được".
- Ứng dụng có cảnh báo trong danh mục (ví dụ ký số) vẫn hỏi như khi cài tay.
- Cả danh sách cài với một lần nhập mật khẩu:
  - ứng dụng của danh mục cài bằng `install`;
  - Flathub cài bằng `flathub-install`;
  - apt cài bằng `pkg-install`.

  Trang đang cài và trang xong giống trang Gợi ý.
- Danh sách từ bản khác (Cinnamon và Xfce) vẫn cài được. Ứng dụng chỉ dành cho bản kia, nếu danh mục có đánh dấu, thì bị bỏ ra.

### 7.11 Hiệu năng và RAM

- Mở App Center vẫn nhanh như bây giờ: chỉ kiểm ứng dụng của danh mục đã cài (như `detect.installed_apps`), rồi hiện Gợi ý.
- Quét máy cho Đã cài và Cập nhật chạy trong một tiến trình con ngắn hạn, không quyền root (`python3 -m caramos_app_center.inventory`). Nó trả JSON rồi thoát, để bộ nhớ của python3-apt và danh sách gói không ở lại trong App Center.
- Việc quét bắt đầu ngầm khoảng 2 giây sau khi cửa sổ hiện xong, ở mức ưu tiên thấp (`nice`). Nhờ vậy, khi người dùng bấm Đã cài, kết quả thường đã có.
- Mục tiêu:
  - quét xong dưới 3 giây trên máy 2 nhân, ổ HDD, khoảng 2.000 gói;
  - khi mở Đã cài, App Center dùng thêm không quá 30 MB RAM so với bản 0.7.3.
- Danh sách thư viện có hơn 1.000 dòng, dùng `Gtk.ListView` để chỉ dựng những dòng đang thấy. Các nhóm khác dùng danh sách khung bình thường.
- Không quét định kỳ khi cửa sổ không hiện.
- Số bản mới ở thanh bên chỉ dùng dữ liệu apt có sẵn trên máy và kết quả kiểm Flatpak lần trước. Mục Cập nhật không tự hỏi mạng nếu người dùng chưa mở nó.

## 8. Kiểm thử

**Unit test** dùng dữ liệu mẫu: đầu ra `dpkg-query`, `history.log`, `initial-status.gz`, danh sách unit, launcher, mục tự mở, `flatpak list`, JSON của API. Kiểm:

- gom gói thành mục, chia hai tab, câu giải thích;
- dung lượng, gán RAM;
- lịch sử, bản mới;
- khóa an toàn;
- đọc tệp danh sách ứng dụng.

Những ví dụ trong tài liệu này (Zalo, ONLYOFFICE, Firefox, Tệp, nginx, git, Cập nhật CaramOS, bộ gõ, cups, NetworkManager, nhân Linux) phải vào đúng tab, đúng nhóm.

**Test helper:** từ chối tên sai, tên bắt đầu bằng `-`, unit không tồn tại, việc gỡ chạm `protected.json`, và kết quả mô phỏng khác lúc giao diện hỏi.

**Giao diện:** chạy với `CARAMOS_APP_CENTER_FAKE_HELPER=1` và dữ liệu quét mẫu. Chụp từng trang, cả giao diện sáng lẫn tối, cả cửa sổ rộng lẫn hẹp.

**Máy ảo** cài mới từ bản phát hành mới nhất, cả Cinnamon lẫn Xfce. Đặt STATS=no trước khi kiểm.

- Đã cài: các ví dụ trên vào đúng chỗ, số mục khớp thực tế.
- Cài nginx qua "Cài theo danh sách". Kiểm:
  - nó hiện ở Ứng dụng của bạn là dịch vụ, có câu giải thích;
  - dừng, chạy, tắt chạy cùng máy, rồi khởi động lại máy để xem có đúng không;
  - xem nhật ký bằng tài khoản quản trị và bằng một tài khoản thường.
- Gỡ nginx: hộp thoại nói đúng, nginx-common được gỡ theo, `/etc/nginx` còn nguyên.
- Thử gỡ một thứ bị khóa, và một thứ kéo theo thứ bị khóa: cả hai bị từ chối, máy không đổi.
- Cập nhật: hạ Zalo xuống bản cũ (26.10.11) rồi cập nhật; thử với một gói apt cũ và một Flatpak cũ; thử Cập nhật tất cả; lịch sử hiện đúng.
- Tìm:
  - Krita (Flathub) cài và gỡ được;
  - một ứng dụng không có mã Flathub chỉ mở trang tải;
  - tìm Zalo ra bản của App Center.
- Tự mở: tắt một mục, đăng xuất, đăng nhập lại, mục đó không tự mở.
- Máy ảo 2 GB: đo RAM của App Center khi mở Đã cài.
- Mất mạng: Đã cài vẫn dùng được, Tìm ứng dụng báo đúng.

Không cài Steam hay Spotify lên máy ảo thử. Không gửi gì lên API của trang ứng dụng.

## 9. Phát hành

- Phiên bản App Center 1.0.0. Từ 0.7.3 nhảy lên 1.0.0 vì thay đổi lớn.
- Không đặt hạn. Ra khi đã thử đủ trên máy ảo cả hai bản; chất lượng trước, nhanh sau.
- Không cần sửa caramos-ota, nên App Center 1.0 không phải chờ bản CaramOS nào.
- Phát hành bằng GitHub Release như các bản trước, `latest.json` có chữ ký.
- Phần cập nhật CaramOS tự cài App Center mới trên mọi máy trong lần kiểm tra hằng ngày. Bản này sẽ tới mọi máy CaramOS đang chạy trong khoảng một ngày, nên chỉ gắn tag khi đã thử đủ trên máy ảo cả hai bản.
- Hỏi chủ dự án trước khi gắn tag, theo quy tắc về thời điểm phát hành App Center.
- ISO kế tiếp lấy App Center từ submodule như thường lệ. Trang chủ CaramOS, ghi chú phát hành và unikorn làm theo quy trình phát hành.
- PR công khai trong repo App Center, có ảnh chụp, có tóm tắt tiếng Việt.

## 10. Để người làm tự quyết

- Cấu trúc mã. Ví dụ các module mới `inventory.py`, `classify.py`, `updates.py`, `history.py`, `apps_api.py`, `export.py`, `ui/installed.py`, `ui/updates.py`, `ui/search.py`, và các tệp dữ liệu `explain.json`, `classify.json`, `protected.json`. Có thể chia khác.
- Bỏ hay dùng lại trang cửa hàng ẩn `--store` (`ui/store.py`), vì Tìm ứng dụng thay chỗ nó.
- Cách đọc systemd (D-Bus hay `systemctl --output=json`) và cách gán tiến trình cho mục.
- Nội dung đầy đủ của `explain.json`, `classify.json` và `protected.json`, lập trên máy ảo. Chủ dự án xem lại `protected.json`.
- Cách tách những gói nguồn sinh ra nhiều ứng dụng không liên quan nhau.
- Cách đoán "có sẵn hay tự cài" trên máy không có `initial-status.gz`.
- Có báo bản mới cho các công thức không có kho apt (Zoom, WPS) hay không. Bản này có thể bỏ qua.
- Thứ tự làm trong một lần phát hành. Gợi ý:
  1. khung cửa sổ, thanh bên, chuyển Gợi ý vào;
  2. phần quét máy, Đã cài chỉ xem;
  3. lệnh mới của helper, khóa an toàn, Gỡ, Cài lại, Cập nhật;
  4. dịch vụ, tự mở, RAM và dung lượng;
  5. mục Cập nhật và lịch sử;
  6. Tìm ứng dụng;
  7. xuất và nhập danh sách;
  8. lời, bản dịch, thử trên máy ảo, ảnh chụp.

## 11. Các quyết định mình tự đưa ra (chủ dự án kiểm giúp)

1. Tên các mục: "Gợi ý" (thay cho "Khuyến khích", ngắn và tự nhiên hơn), "Tìm ứng dụng", "Đã cài", "Cập nhật". Hai tab con: "Ứng dụng của bạn" và "Hệ thống".
2. Ứng dụng của bạn gồm cả ứng dụng có cửa sổ có sẵn trong CaramOS (Firefox, Tệp, Máy tính…), không chỉ thứ người dùng tự cài. Công cụ cài đặt hệ thống thuộc Hệ thống.
3. Danh sách gọn: mỗi dòng có tên và một câu. Dung lượng và RAM hiện khi sắp xếp theo nó, và trong trang chi tiết.
4. Nhân Linux và driver đồ họa không cập nhật từ App Center, vì cập nhật sai thì máy có thể không lên.
5. Liên kết "Xem thêm" của trang Gợi ý mở Tìm ứng dụng ngay trong App Center, không mở trình duyệt.
6. Mỗi lúc chỉ một việc, chưa có hàng chờ.
7. Tệp `.caramos-apps` mở được bằng nhấp đúp. Tệp không chứa tên máy hay tên người dùng.
8. Dọn dẹp và số bản mới trên biểu tượng App Center để bản sau.
9. Phiên bản 1.0.0.
10. Mở App Center và xem các mục không bao giờ hỏi mật khẩu. Chỉ hỏi khi người dùng bấm một nút làm việc cần quyền quản trị: cài, gỡ, cập nhật, cài lại, điều khiển dịch vụ hệ thống, "Xem bằng quyền quản trị" cho nhật ký, và Kiểm tra lại khi danh sách phần mềm đã cũ hơn một ngày. Không thêm đường chạy quyền root nào không cần mật khẩu.
11. Chỉ cảnh báo, không khóa: gỡ trình duyệt hay bộ văn phòng cuối cùng, tắt tường lửa, dừng Veyon.
12. Nhận ra gói do bản cập nhật CaramOS thêm bằng `history.log` cộng một danh sách viết tay, không sửa caramos-ota. Những gói này tính là "Có sẵn trong CaramOS".
13. Kiểm tra lại chỉ hỏi mật khẩu khi danh sách phần mềm đã cũ hơn một ngày. Không thêm đường chạy quyền root nào không cần mật khẩu.
14. Không đặt hạn phát hành. Ra khi đã thử đủ trên máy ảo cả hai bản.
