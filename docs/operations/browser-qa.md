# Kiểm tra giao diện bằng trình duyệt

Tài liệu này dành cho chủ sở hữu installation.

## 1. Khi nào chạy

- `design_check` chạy sau prototype. Nó mở route thật của bản prototype, kiểm token, hành vi, console, request và axe. Lượt đạt thì ảnh vừa chụp thành bộ chuẩn, duyệt cùng cửa Design.
- `base_capture` chạy trước `gate_plan` khi workflow `refactor` có UI. Nó mở `base_sha` để tạo bộ chuẩn cho plan; bản ứng viên sau đó phải so với chính bộ này.
- `browser_qa` chạy ở cuối request có `touches_ui`. Nó mở route thật của ứng viên cuối và so với bộ chuẩn đã duyệt, đồng thời kiểm hành vi, axe, console và request. Mỗi ảnh xét riêng, không lấy trung bình.

| Request | Bộ chuẩn | Được duyệt ở |
|---|---|---|
| Có nhóm Design | ảnh của `design_check` | cửa Design |
| `refactor` có UI | ảnh của `base_sha`, không cho lệch pixel nào | cửa Plan |
| Có ảnh chuẩn sẵn | ảnh nạp ở mục 4 | cửa Plan |

Môi trường so ảnh gồm digest image, bản Chrome, viewport, DPR, locale, theme,
timezone, giờ cố định và `reducedMotion`. Khác một mục là không so được.

## 2. Cấu hình UI

Tên file là `config/ui/<binding id>.yaml`; `<binding id>` là
`repository_binding.id`, còn API hiển thị nó ở `repositoryId`. Ví dụ nhỏ này
được `load_ui` chấp nhận:

```yaml
build: [npm, run, build]
start: [npm, run, start]
port: 3000
ready_path: /
locale: vi-VN
theme: light
timezone: Asia/Ho_Chi_Minh
now: 2026-12-25T09:00:00+07:00
viewports:
  - {width: 1440, height: 900}
states:
  success:
    ready: {test_id: app-ready}
```

| Field | Ý nghĩa |
|---|---|
| `build`, `start` | argv dựng và chạy ứng dụng |
| `port`, `ready_path` | cổng và đường dẫn chờ sẵn sàng |
| `locale`, `theme`, `timezone`, `now` | môi trường cố định |
| `viewports` | các kích thước `width` × `height` |
| `threshold_ppm` | ngưỡng pixel lệch mỗi ảnh; mặc định 10.000 (1%), `refactor` luôn là 0 |
| `preview_files` | file mới được phép xem ở preview |
| `axe_exceptions` | rule axe được miễn, kèm `reason` |
| `states` | trạng thái, `ready`, query/env và `network` fixture |
| `behaviours` | các bước `goto`, `click`, `fill`, `press`, expect |

`UiTarget` dùng đúng một trong `role`+`name`, `label`, hoặc `test_id`.
`UiConfig.digest` bao phủ toàn bộ file trong `config/ui`; đổi cấu hình nghĩa là
phải duyệt lại plan.

## 3. Thư viện của repo

`YUCREW_DEPENDENCIES` mặc định là `off`. Khi tắt, stage không cài
`node_modules`; repo cần thư viện thì dừng với `dependencies_disabled` (hoặc
thiếu môi trường). Khi bật, worker chạy `npm ci --ignore-scripts` trong
container riêng, khóa theo SHA-256 lockfile và gắn volume chỉ đọc. Bật nghĩa là
sản phẩm tải gói từ registry npm trên Internet.

## 4. Ảnh chuẩn có sẵn

Chỉ khi request còn là draft và đã chọn `approved baseline`, chạy:

```bash
python -m aegisflow.admin.cli baseline-import --project … --request REQ-001 --folder …
```

Thư mục có PNG và `baseline.json`, ví dụ:

```json
[{"file": "home.png", "route": "/", "state": "success", "viewport": "1440x900"}]
```

Bộ mới nhất được dùng và phải đủ mọi khóa của ma trận; bộ cũ không ghi đè.
Duyệt plan cũng duyệt các ảnh trong bộ đó. Ảnh chụp bằng browser khác hoặc font
khác thường sẽ trượt so sánh; đó là chủ ý, không có cách nào làm nó đạt nhầm.

## 5. Mã lỗi thường gặp

| Mã | Nghĩa | Cách xử lý |
|---|---|---|
| `baseline_missing` | không có bộ chuẩn | tạo/duyệt baseline rồi chạy lại |
| `baseline_missing_key` | thiếu khóa trong bộ | bổ sung đúng route/state/viewport |
| `baseline_environment_mismatch` | môi trường ảnh khác | chụp lại bằng browser/config đúng |
| `baseline_corrupt` | manifest, blob hoặc digest hỏng | tạo bộ mới; không sửa ảnh cũ |
| `baseline_superseded` | nạp lại đúng một bộ cũ, không phải bộ mới nhất | tạo request mới nếu muốn quay về bộ cũ |
| `baseline_manifest_invalid` | `baseline.json` sai dạng, tên file có đường dẫn, trùng khóa | sửa theo ví dụ ở mục 4 |
| `baseline_request_invalid` | request không còn là bản nháp, thiếu lựa chọn ảnh có sẵn, hoặc là `refactor` | tạo request đúng loại rồi nạp trước khi gửi |
| `baseline_base_unavailable` / `clone_required` | bản clone của repo thiếu nhánh mặc định hoặc chưa có | đồng bộ repo rồi nạp lại |
| `baseline_empty` | thư mục không có ảnh | cung cấp PNG hợp lệ |
| `baseline_key_invalid` | khóa hoặc viewport sai | sửa `baseline.json` |
| `baseline_image_invalid` | PNG/kích thước không hợp lệ | xuất lại PNG đúng viewport |
| `baseline_request_missing` | request không thuộc project | dùng đúng request/project |
| `ui_matrix_too_large` | quá 64 khóa | giảm ma trận; không tự cắt |
| `ui_config_missing` / `no_ui_config` | thiếu cấu hình UI | tạo đúng `config/ui/<binding id>.yaml` |
| `ui_config_invalid` | YAML hoặc field sai | sửa theo bảng field |
| `ui_state_unknown` | plan dùng state chưa khai báo | thêm state hoặc sửa plan |
| `ui_key_invalid` | comparison key sai | tạo lại key từ config |
| `no_tools` / `browser_missing` | thiếu tool hoặc Chrome | đặt đủ `YUCREW_BROWSER_CHROME`, `_NODE`, `_PLAYWRIGHT`, `_AXE`, `_FONTS` |
| `dependencies_disabled` | dependency bị tắt | bật `YUCREW_DEPENDENCIES` nếu repo cần |
| `browser_timeout` / `browser_result_invalid` | browser quá hạn/kết quả hỏng | kiểm app, tool và log mã lỗi |
| `app_not_ready` / `app_exited` | app không sẵn sàng/bị thoát | sửa lệnh build/start hoặc cổng |
| `capture_unstable` | hai lần chụp khác nhau | cố định animation, giờ và random |
| `static_html_unsupported` | prototype tĩnh không phải route thật | chạy route thật trước QA |

## 6. Góp ý ở cửa Design

Comment còn `open` giữ cửa Design. Có version mới cũng không tự đóng comment.
Chủ sở hữu phải đóng hoặc xử lý từng comment. Nút **Request changes** gửi góp ý
cho designer; bản mới chỉ được duyệt sau khi các góp ý mở đã được xử lý.

## 7. Giới hạn đã biết

K11 chưa dùng vision model; tiêu chí cần nhìn bằng mắt là `manual`. Prototype
`static_html` chỉ duyệt ý tưởng, không bao giờ thỏa kiểm cuối. Tất cả UI config
hiện dùng một digest chung, nên sửa một file làm plan của mọi repo phải duyệt lại.
