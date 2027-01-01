# YuCrew

[English](README.md)

YuCrew chạy Claude Code và Codex trên máy của bạn theo quy trình lập kế hoạch, thực hiện, kiểm tra, quét và review để tạo pull request nháp. Bạn duyệt kế hoạch, thiết kế nếu có và pull request. Đây là bản xem trước; hãy đọc các giới hạn bên dưới trước khi sử dụng.

## Cách hoạt động

Mỗi yêu cầu đi qua workflow tương ứng trong [workflows](workflows/). YuCrew có thư viện quy tắc và kiểm tra theo stack, skill, Ask Manager chỉ đọc, giới hạn token và trang theo dõi dịch vụ. Agent chạy trong container với quyền theo [cấu hình](config/permissions.yaml). Code map có hướng dẫn [riêng](docs/operations/code-map.md).

K32 thêm thiết kế hệ thống trước kế hoạch theo dữ kiện thay đổi dữ liệu, API và mức lớn; thay đổi lớn có bước rà thiết kế. Bạn có thể trả về sửa thiết kế hoặc chỉ sửa kế hoạch, và chọn cách xử lý stack ngoài Library. Xem [hướng dẫn thiết kế hệ thống](docs/operations/system-design.md), gồm ghi hiện trạng repo cũ, giới hạn 10 skill và giới hạn sơ đồ trên bản cài Docker. Hiệu quả với model thật chưa được xác minh trong phần tài liệu này.

## Bắt đầu

Yêu cầu Ubuntu amd64, Docker Engine với Compose từ 2.24, Git, Bash và ít nhất 5 GiB trống. Người dùng phải chạy được Docker không cần sudo. Windows, WSL, ARM và macOS chưa được hỗ trợ. Để chạy thật cần Claude Code 2.1.319 hoặc 2.1.332, hoặc Codex 0.167.0 hoặc 0.171.0, và tài khoản hoặc API key.

```bash
git clone https://github.com/QuyTran-3012/yucrew.git
cd yucrew
./yucrew install
./yucrew doctor
```

Chạy bằng người dùng thường. Lần đầu tạo mật khẩu chủ sở hữu; địa chỉ mặc định là `https://console.yucrew.localhost:18443/login`. Thêm chứng chỉ `caddy/caddy/pki/authorities/local/root.crt` trong thư mục dữ liệu vào danh sách tin cậy của trình duyệt. Giữ `backups/owner-recovery` ở nơi an toàn khác máy. Bản mới mặc định mô phỏng, không gọi model hay GitHub; tạo project và gửi yêu cầu để thử.

Để chạy thật, cấu hình đường dẫn CLI, Gitleaks và Semgrep theo [hướng dẫn Docker](docs/operations/docker-install.md), chạy `./yucrew install --execution claude`, `./yucrew certify claude` và `./yucrew enable claude` (thay `claude` bằng `codex` cho hai lệnh cuối nếu dùng Codex). Thêm tài khoản và đặt giới hạn trong giao diện, nối repository rồi gửi yêu cầu. Chứng nhận lại sau khi đổi CLI.

## Thiết lập

Các biến sau chọn trước lần cài đầu; các thiết lập thời gian, ngôn ngữ và giới hạn có trong trang Cài đặt. Nếu đổi `YUCREW_HOME`, đặt lại biến này cho các lệnh sau.

| Biến | Mặc định | Ý nghĩa |
| --- | --- | --- |
| `YUCREW_HOME` | `~/.local/share/yucrew` | Thư mục dữ liệu tuyệt đối, không symlink |
| `YUCREW_INSTALL` | ngẫu nhiên | Tên bản cài |
| `YUCREW_CONSOLE_PORT` | `18443` | Console HTTPS |
| `YUCREW_API_PORT` | `18100` | API |
| `YUCREW_WEB_PORT` | `13100` | Web |
| `YUCREW_DB_PORT` | `55432` | PostgreSQL |
| `YUCREW_PREVIEW_PORT` | `18102` | Preview |
| `YUCREW_PREVIEW_HTTPS_PORT` | `18444` | Preview HTTPS |

Các cổng chỉ nghe trên `127.0.0.1`. Trong file `config` không chứa bí mật, có thể đặt các khóa sau; sau khi sửa cần khởi động lại và kiểm tra dịch vụ. Đường dẫn công cụ phải tuyệt đối và không có symlink. Xem [hướng dẫn Docker](docs/operations/docker-install.md) để biết định dạng và giới hạn.

| Khóa | Mục đích |
| --- | --- |
| `YUCREW_GITHUB` | Chế độ GitHub; mặc định mô phỏng |
| `YUCREW_MERGE` | Chế độ merge |
| `YUCREW_BOOTSTRAP` | Chế độ tạo repository |
| `YUCREW_DEPENDENCIES` | Chế độ cài phụ thuộc |
| `YUCREW_KNOWLEDGE` | Chế độ nguồn kiến thức |
| `YUCREW_CLAUDE_PATH`, `YUCREW_CODEX_PATH` | Đường dẫn CLI |
| `YUCREW_GITLEAKS_PATH`, `YUCREW_SEMGREP_VENV` | Công cụ quét bảo mật |
| `YUCREW_LIBRARY_TOOLS` | Công cụ cho Library |
| `YUCREW_BROWSER_CHROME`, `YUCREW_BROWSER_NODE`, `YUCREW_BROWSER_PLAYWRIGHT`, `YUCREW_BROWSER_AXE`, `YUCREW_BROWSER_FONTS` | Công cụ và font cho kiểm tra trình duyệt |
| `YUCREW_SKILL_ROOTS` | Các thư mục skill |
| `YUCREW_CODEX_MODEL_CHEAP`, `YUCREW_CODEX_MODEL_STRONG` | Tên model Codex |

## Lệnh và dữ liệu

`./yucrew install` cài hoặc sửa bản cài; `start`, `stop`, `status`, `logs`, `doctor` vận hành và kiểm tra. `backup`, `backups`, `restore` quản lý sao lưu; `update` sao lưu rồi cập nhật, lỗi thì quay lại. Sau restore kiểm dữ liệu rồi chạy `./yucrew admin service-resume`. `uninstall` giữ dữ liệu; `uninstall --delete-data <install-name>` xóa dữ liệu không thể hoàn tác. Sao lưu không chứa đăng nhập; giữ một bản sao ở đĩa khác.

## Chi phí và bảo mật

Bạn trả tiền trực tiếp cho nhà cung cấp model. Mặc định giới hạn mỗi ngày là 2 triệu token cho mỗi project và 4 triệu cho bản cài; chỉnh ở trang Chi phí. Giảm giới hạn không dừng bước đang chạy. Quyền Docker gần tương đương root: chỉ cài trên máy và repository bạn tin cậy. Agent chạy lệnh thật; code cần thiết được gửi tới nhà cung cấp model bạn chọn. Đăng nhập CLI được lưu riêng trong thư mục dữ liệu YuCrew. Xem [chính sách bảo mật](SECURITY.md).

## Gỡ lỗi và giới hạn

Chạy `./yucrew doctor` và `./yucrew logs worker`. Cảnh báo chứng chỉ: nhập chứng chỉ gốc và khởi động lại trình duyệt. Nếu cổng bận, chọn cổng khác trước khi cài. Nếu tài khoản cần đăng nhập lại, dùng trang tài khoản và kiểm tra lại. Xem thêm [hướng dẫn vận hành](docs/operations/docker-install.md).

Khôi phục tự động của Manager chưa hoàn tất kiểm tra quyền; tắt tính năng Manager tự sửa lỗi trong Cài đặt. Trên Docker chưa thể kích hoạt thay đổi Agent Registry; skill và Library đi kèm vẫn dùng được. Chuyển bản cài cũ sang Docker bằng một lệnh chưa sẵn sàng. Chưa có kiểm tra bảo mật độc lập.

## Mã nguồn và đóng góp

`backend/` chứa API và worker, `web/` là console, `workflows/` định nghĩa quy trình, `config/` và `prompts/` chứa quyền và prompt, `library/` và `skills/` chứa quy tắc và skill, `deploy/` chứa cấu hình Docker. Xem [CONTRIBUTING.md](CONTRIBUTING.md), [LICENSE](LICENSE) và [NOTICE](NOTICE). YuCrew không do Anthropic hay OpenAI tạo hoặc chứng thực; điều khoản của họ áp dụng khi dùng CLI.

### Các lệnh khác

| Lệnh | Công dụng |
| --- | --- |
| `./yucrew adopt <old folder>` | Chuyển bản cài cũ vào Docker; giữ bản cũ. Cách chuyển bằng một lệnh chưa sẵn sàng. |
| `./yucrew logs [service]` | Xem 100 dòng log cuối của dịch vụ. |
| `./yucrew certify <cli>` / `enable <cli>` | Chứng nhận rồi cho phép CLI `claude` hoặc `codex`. |
| `./yucrew admin …` | Chạy lệnh quản trị. |

Cập nhật có thể làm mất dữ liệu ghi sau bản sao lưu nếu phải quay về phiên bản trước. Không dùng bản sao lưu trên cùng ổ làm bản sao duy nhất. Các bước chạy thật, điều kiện chứng nhận và hướng dẫn cho coding agent nằm trong [bản tiếng Anh](README.md#quick-start).

### Một số lỗi thường gặp

| Dấu hiệu | Cách xử lý |
| --- | --- |
| `home_permissions_fix_chmod_700` | Đặt quyền `700` cho thư mục dữ liệu. |
| `command_already_running` | Chờ lệnh YuCrew khác hoàn tất. |
| `compose_version_requires_2_24` | Cập nhật Docker Compose. |
| `home_path_invalid` hoặc `home_symlink` | Chọn đường dẫn tuyệt đối không có khoảng trắng hoặc symlink. |

Library đi kèm các quy tắc và kiểm tra cho nhiều stack; xác nhận lựa chọn trên trang Project stacks của từng project. Trang Skills cho biết skill được chọn và nguồn; trang System hiển thị trạng thái, log và dung lượng. Mỗi bước để lại kết quả và log. Một thay đổi nhỏ có thể thực hiện nhanh hơn bằng CLI trực tiếp.
