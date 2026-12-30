# Cài YuCrew bằng Docker

Bản cài dành cho Ubuntu amd64 có Docker Engine, Compose từ 2.24, Git và Bash. Chưa hỗ trợ Windows, WSL, ARM hoặc macOS. Người cài cần quyền dùng Docker; không chạy lệnh cài bằng root và không dùng chung thư mục dữ liệu cho hai bản cài.

## Cài và đăng nhập

Mở thư mục YuCrew đã được cấp quyền và chạy:

```bash
./yucrew install
```

Bản mới mặc định chạy giả lập, không cần tài khoản model. Tạo mật khẩu chủ sở hữu khi được hỏi; không đưa mật khẩu vào dòng lệnh. Mở địa chỉ được in sau khi cài, mặc định là `https://console.yucrew.localhost:18443/login`. Trước khi đăng nhập, thêm chứng chỉ công khai `caddy/caddy/pki/authorities/local/root.crt` trong thư mục dữ liệu YuCrew vào danh sách tin cậy của máy hoặc trình duyệt. Thư mục mặc định là `~/.local/share/yucrew`. Lưu riêng `backups/owner-recovery` để dùng khi cần khôi phục mật khẩu.

Để chuyển sang chạy thật, cấu hình công cụ trên máy theo [hướng dẫn vận hành lần đầu](first-run.md), sau đó dùng `./yucrew install --execution claude`. Kiểm chứng từng công cụ bằng `./yucrew certify claude` hoặc `./yucrew certify codex`, rồi bật công cụ đã kiểm bằng `./yucrew enable claude` hoặc `./yucrew enable codex` sau khi đọc và đồng ý các điều kiện hiển thị. Khi công cụ thay đổi, kiểm chứng lại trước khi dùng. Sau đó thêm tài khoản trên trang.

## Docker và hệ thống

Sau khi đăng nhập, mở **Docker & hệ thống** để xem tình trạng các dịch vụ của bản cài, hộp đang chạy, dung lượng và phiên bản công cụ. Tại đây có thể xem nhật ký đã che thông tin bí mật và thực hiện những thao tác dịch vụ được phép. Cơ sở dữ liệu chỉ cho xem nhật ký; một số dịch vụ không có nút dừng để giữ trang hoạt động.

Khi khởi động lại dịch vụ xử lý có việc đang chạy, đọc cảnh báo và chọn cách chờ phù hợp. Nếu thông tin có thể đã cũ hoặc dịch vụ quản lý không hoạt động, trang sẽ báo; hãy khôi phục dịch vụ trước khi tin vào trạng thái hoặc gửi thao tác mới. Mục dọn dung lượng cho xem danh sách trước khi xác nhận, chỉ xử lý tài nguyên đủ điều kiện của bản cài này và không xóa dữ liệu. Dịch vụ của dự án khác không hiện trên trang.

## Cài đặt

Mở **Cài đặt** để đổi múi giờ, ngôn ngữ mặc định, hạn mức và các tính năng được phép; **Về mặc định** khôi phục giá trị mặc định sau khi xác nhận. Múi giờ dùng để tính hạn mức theo ngày. Model tự động được đặt ở **Phân công**. Những tùy chọn có ảnh hưởng lớn chỉ hiển thị để xem; trang không hiện khóa bí mật hay đường dẫn trên máy. Xem thêm [Chi phí và hạn mức](cost-and-limits.md).

## Sao lưu, khôi phục và cập nhật

Giữ bản sao lưu và khóa khôi phục ở nơi an toàn riêng với máy đang chạy. Bản sao lưu cùng ổ không bảo vệ khi ổ hỏng và không chứa thông tin đăng nhập tài khoản. Sau khi khôi phục, dịch vụ giữ trạng thái tạm dừng; kiểm tra dữ liệu và kết nối lại tài khoản trước khi tiếp tục.

Các lệnh sau dùng cho những việc chưa có trên trang; chạy trong thư mục YuCrew:

- `./yucrew backup`: tạo và kiểm tra bản sao lưu.
- `./yucrew backups`: xem các bản sao lưu.
- `./yucrew restore <tên-bản-sao-lưu>`: khôi phục bản đã chọn sau khi xác nhận tên bản cài. Dữ liệu trước khôi phục được giữ lại để kiểm tra.
- `./yucrew update`: sao lưu, cập nhật và kiểm tra dịch vụ. Nếu cập nhật lỗi, dữ liệu sau thời điểm sao lưu có thể mất khi trở về bản trước.
- `./yucrew start`: mở lại bản cài hoặc tiếp tục xử lý cập nhật bị gián đoạn.
- `./yucrew admin service-resume`: mở nhận việc sau khi đã kiểm tra bản khôi phục. Nếu được yêu cầu kiểm tra GitHub, xem các đề xuất liên quan trước rồi dùng thêm `--github-checked`.
- `./yucrew uninstall`: gỡ dịch vụ của bản cài và giữ dữ liệu.

Đừng tự xóa dữ liệu hoặc sửa các tệp cập nhật đang dang dở. Nếu tài khoản mất đăng nhập sau khôi phục, dùng trang [Tài khoản và model](accounts.md) để kết nối và kiểm tra lại.

## Chi tiết vận hành

### Dữ liệu và cấu hình

Thư mục mặc định `${YUCREW_HOME:-$HOME/.local/share/yucrew}` có quyền 0700. Dùng đường dẫn tuyệt đối, ngắn, không symlink; độ dài đường dẫn
`data/tmp` cộng 40 phải nhỏ hơn 100 byte vì Unix socket. Không dùng dấu cách,
ký tự shell hay dấu phẩy trong đường dẫn. Những thư mục chính:

| Mục                  | Nội dung                                                       |
| -------------------- | -------------------------------------------------------------- |
| `data/`              | Artifact, clone, runtime và chỗ đăng nhập do sản phẩm quản lý  |
| `postgres/`          | Database PostgreSQL, bind mount, không dùng named volume       |
| `secrets/`           | Mật khẩu DB, URL DB, khóa mã hóa; từng file 0600               |
| `backups/`           | Bundle đã kiểm chứng và file khôi phục chủ                     |
| `caddy/`             | Chứng chỉ HTTPS và khóa Caddy                                  |
| `config`             | Cấu hình không bí mật, từng dòng `KEY=VALUE`, không phải shell |
| `compose-vars`       | Cổng, UID/GID, tên bản cài và image đang phục vụ               |
| `tools.json`         | Compose override sinh tự động, không sửa tay                   |
| `releases/`          | Bản Compose và Caddyfile tương ứng từng revision               |
| `update-state`       | Nhật ký bước cập nhật đang dang dở                             |
| `restore-preserved/` | Dữ liệu cũ giữ lại sau khôi phục; kiểm trước khi tự dọn        |

Không `source` hay `eval` file cấu hình. Các giá trị không được đặt dấu nháy
hay phép thay biến. Dùng `config` cho `YUCREW_GITHUB`, `YUCREW_MERGE`,
`YUCREW_BOOTSTRAP`, `YUCREW_DEPENDENCIES`, `YUCREW_KNOWLEDGE`, đường dẫn công cụ. Chỉ dùng khóa mà worker S1 hỗ trợ. Sau khi sửa, khởi động lại và kiểm tra dịch vụ. Bí mật không nằm trong
Compose environment hay image; helper chỉ đọc file sau khi container chạy.

Cổng mặc định: DB 55432, API 18100, web 13100, console HTTPS 18443, preview
18102 và preview HTTPS 18444; tất cả chỉ nghe 127.0.0.1. Để cài song song,
chọn tên riêng và cả sáu cổng **trước lần cài đầu**, ví dụ:

```bash
YUCREW_HOME=/srv/aegisflow-demo YUCREW_INSTALL=demo \
YUCREW_DB_PORT=55480 YUCREW_API_PORT=18200 \
YUCREW_WEB_PORT=13200 YUCREW_CONSOLE_PORT=18480 \
YUCREW_PREVIEW_PORT=18202 YUCREW_PREVIEW_HTTPS_PORT=18481 \
./yucrew install
```

Thư mục cha phải cho người cài tạo thư mục con. Dùng cùng `YUCREW_HOME`
cho mọi lệnh sau. Cổng và tên được lưu trong `compose-vars`; đổi cổng DB
không tự đổi URL bí mật của một bản cài hiện hữu.

### Các lệnh vận hành

| Lệnh                                      | Hành vi                                                                                                                                                                                      |
| ----------------------------------------- | -------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `install [--execution simulated\|claude]` | Cài hoặc sửa bản hiện có; giữ nguyên bí mật và dữ liệu. Thư mục có sẵn mà không do lệnh này tạo thì từ chối                                                                                  |
| `start`                                   | Phục hồi cập nhật dang dở nếu có, rồi đợi dịch vụ khỏe                                                                                                                                       |
| `backup`                                  | Tạo bundle và kiểm lại bằng lệnh quản trị hiện có. Mỗi ngày chỉ giữ bản mới nhất, trong 7 ngày gần nhất, cộng một bản mỗi tuần cho 4 tuần; muốn giữ thêm thì chép bản đó ra ngoài `backups/` |
| `backups`                                 | Tên bundle cùng `verified` hoặc `invalid`                                                                                                                                                    |
| `restore <tên-bundle>`                    | Gõ đúng tên bản cài để xác nhận; khôi phục và giữ paused                                                                                                                                     |
| `update`                                  | Backup, cập nhật fast-forward, dựng, migrate và kiểm sức khỏe                                                                                                                                |
| `certify claude\|codex`                   | Dựng target kiểm thử và nhập báo cáo chứng nhận                                                                                                                                              |
| `enable claude\|codex`                    | Hiện điều khoản/ngoại lệ, yêu cầu gõ tên CLI để đồng ý                                                                                                                                       |
| `admin …`                                 | Chuyển tiếp tới `python -m aegisflow.admin.cli` trong image                                                                                                                                  |
| `uninstall`                               | Gỡ container, network, image có nhãn bản cài; giữ dữ liệu                                                                                                                                    |
| `uninstall --delete-data <tên-bản-cài>`   | Gỡ và xóa dữ liệu do lệnh cài tạo ra khi tên khớp; file khác trong thư mục được giữ lại                                                                                                      |

`doctor` kiểm Docker, Compose, amd64, dung lượng trống (ngưỡng phòng ngừa
5 GiB, không phải số đo yêu cầu thực tế), chủ/quyền thư mục, đường dẫn,
cổng trống hoặc thuộc bản cài và công cụ. Công cụ thiếu khi giả lập là
`optional`; CLI đã cấu hình mà hash khác chứng nhận là mục chặn.
Nếu socket có GID khác giữa host và container do namespace/sandbox, chạy
ngoài môi trường đó; không mở quyền socket cho mọi người.

Timer thay hai systemd timer: backup lúc 03:15 và retention lúc 04:15 theo
múi giờ máy. Lần bị bỏ lỡ khi máy tắt chạy một lần lúc mở; lỗi ghi mã và thử
lại vào ngày kế tiếp. Không bật cả timer systemd lẫn timer container cho
cùng dữ liệu.

### Khôi phục và cập nhật

`backup` gọi `aegisflow.admin.cli backup`, rồi xác minh bundle. Khóa mã hóa
và vật liệu đăng nhập không nằm trong bundle artifact; lưu khóa riêng ở nơi
an toàn. Backup cùng ổ không bảo vệ trước hỏng ổ.

`restore` thay dữ liệu hiện tại bằng bundle đã chọn. Lệnh sao lưu trạng thái
hiện tại trước; nếu sao lưu hỏng thì hỏi thêm một lần rồi mới làm tiếp. Sau
đó lệnh xác minh bundle, dừng dịch vụ và giữ bản `data` cũ ở
`restore-preserved/manual-<tên-bundle>-<thời điểm>`, mỗi lần một thư mục. Chỉ cho phép bundle ngay trong
`backups`, không nhận đường dẫn tùy ý. Lệnh quản trị hiện có khôi phục vào DB
và thư mục rỗng, thu hồi phiên/tài khoản như trước và đặt paused. Khi đã kiểm
artifact và khóa, người vận hành mở lại bằng:

```bash
./yucrew admin service-resume
```

Nếu lệnh báo `reconciliation_required` thì bản sao lưu có request đang mở pull
request hoặc đang gửi dở lên GitHub. Xem các pull request đó trên GitHub (đã
merge, đã đóng hay còn mở), rồi xác nhận đã xem:

```bash
./yucrew admin service-resume --github-checked
```

`update` từ chối checkout bẩn hoặc khác nhánh đã cài. Nó ghi commit và image
ID cũ, dừng worker và tạm khóa nhận việc trước snapshot, tạo/kiểm backup, chạy `git pull --ff-only`, dựng image gắn commit rồi
dừng, migrate, mở và đợi health check. Bản Compose cũ cũng được giữ, để rollback
không lấy nhầm cấu hình mới. Lỗi trước khi dừng chỉ mở lại bản cũ; sau khi bắt
đầu dừng toàn bộ để migrate sẽ dùng image ID cũ và khôi phục DB từ backup, đối soát qua
`service-resume`, rồi mở lại. Dữ liệu sau thời điểm backup có thể mất khi
rollback. Bước lùi này không hỏi về GitHub vì worker đã dừng trước khi sao lưu. Worker mới mở trong trạng thái paused; chỉ mở nhận việc sau khi health
đạt và ghi quyết định commit. Nếu ngắt sau quyết định này, `start` hoàn tất bản
mới thay vì khôi phục lần nữa. Trạng thái paused có từ trước cập nhật được giữ. Nếu thiếu artifact hoặc khóa, nhật ký vẫn giữ và dịch vụ không mở cưỡng bức.

Nếu bị ngắt, chạy `./yucrew start` hoặc `./yucrew update`. Không tự sửa
hay xóa `update-state`, các file `update-old-*` và `update-backup`. Checkout
Git có thể đã ở commit mới trong khi bản đang phục vụ là commit cũ: đây là
lý do image ID, revision và Compose phục vụ được lưu riêng. Không tự reset
checkout hay ghi đè thay đổi của người dùng. Cài lại chỉ dựng lại đúng nhánh và
commit đã cài; nếu checkout đã đổi, dùng `start` hoặc `update`. Không dựng đè
tag image thuộc nhãn khác.

### Công cụ và chứng nhận CLI

Worker, preview và ops có Docker socket. Ops ghi báo cáo trạng thái và xử lý lệnh quản trị cho bản cài. Quyền này gần tương đương kiểm soát
máy; chỉ dùng với repository và máy đã được cho phép. API/web không nhận
socket, khóa mã hóa hay thư mục đăng nhập của host. Worker đọc/ghi dữ liệu tại
đúng đường dẫn host; controller mượn chỗ đăng nhập riêng do sản phẩm tạo.
Không gắn thư mục đăng nhập cá nhân của host.

Đặt đường dẫn native tuyệt đối trong `config`, không symlink ở bất kỳ đoạn
nào. Các file cần chạy phải có quyền thực thi. CLI không được đóng vào image.
`YUCREW_CODEX_PATH` cần `codex-code-mode-host` nằm cạnh và có quyền chạy.
Các khóa mount: `YUCREW_CLAUDE_PATH`, `YUCREW_CODEX_PATH`,
`YUCREW_GITLEAKS_PATH`, `YUCREW_SEMGREP_VENV`, `YUCREW_LIBRARY_TOOLS`,
`YUCREW_BROWSER_CHROME`, `YUCREW_BROWSER_NODE`,
`YUCREW_BROWSER_PLAYWRIGHT`, `YUCREW_BROWSER_AXE`,
`YUCREW_BROWSER_FONTS` (phân cách bằng `:`), `YUCREW_SKILL_ROOTS`
(`tên=đường-dẫn`, phân cách bằng `:`). Bash kiểm nguồn trên host, sau đó
`launch_arguments` của S1 kiểm lại trong image. Override chỉ thêm mount chỉ đọc
cho worker/preview; không sao chép quy tắc S1 sang một bộ kiểm tra độc lập.

Target `certify` của `backend.Dockerfile` có dev dependency khóa và test suite
qua BuildKit named context, tách khỏi context allowlist của image phục vụ.
`./yucrew certify claude` hoặc `codex` dựng target đó, chạy ca cách ly bằng
CLI thật/model giả qua Docker, rồi mới `runtime-certify`. Tài nguyên chứng
nhận có nhãn `p-certify-…` riêng và được dọn; báo cáo ở
`data/certification/<cli>/report.json`. Không có tài khoản model thật tham gia.
Đổi binary hoặc companion làm chứng nhận cũ hết hiệu lực: chạy lại chứng nhận.
Chứng nhận không tự bật CLI. `enable` phải có đồng ý riêng; Codex hiện có ngoại
lệ `codex-mcp-resources`, được in ra trước khi hỏi. Đăng nhập và tạo tài khoản qua trang sau khi chứng nhận.

Chuyển khỏi giả lập bằng `./yucrew install --execution claude`; đây là tên
chế độ chạy thật hiện tại của backend. Codex được chọn qua cấu hình CLI/tài
khoản của sản phẩm, không có chế độ execution tên `codex`. Preview chỉ bật khi
chạy thật. Các khóa worker, retry, fence, ngân sách và cửa duyệt không thay đổi.

S1 đặt `TMPDIR=data/tmp`, giữ `.worker.lock`, chỉ dọn mục tạm khi đã inspect
mount Docker thành công và không còn hộp thuộc bản cài dùng nó. Lease/fence
vẫn quyết định phục hồi sau kill. Launcher cũ còn phục vụ ca S1 ở
`backend/tests/conformance/test_worker_container.py`; cài thường dùng Compose.

### Chuyển từ systemd

Không trỏ bản Docker mới vào container DB cũ hay named volume cũ. Trên bản
systemd, tạo và kiểm backup bằng lệnh quản trị hiện có; cất khóa và mã khôi
phục riêng. Dừng API, worker, preview và hai timer cũ trước khi chuyển, xác
nhận không còn lượt chạy hay tác dụng ngoài chưa đối soát. Không xóa bản cũ.

Cài vào `YUCREW_HOME` mới với cổng khác. Chép bundle đã kiểm vào `backups`,
chuyển khóa bằng thao tác file an toàn giữ quyền 0600, rồi dùng `restore`.
Khôi phục hiện tại giữ paused, thu hồi phiên và vô hiệu vật liệu tài khoản
được phục hồi; nối lại tài khoản theo quy trình sản phẩm, kiểm trước khi
`service-resume`. Dữ liệu của named volume chỉ đi qua backup/restore, không
đổi quyền hay gắn trực tiếp volume đó. Giữ bản cũ cho tới khi nghiệm thu xong.

### Kiểm chứng

Test shell dùng Docker/Git giả trong PATH, kiểm cài hai lần, từ chối thao tác,
secret không đi qua argv/đầu ra và phục hồi khi lỗi/SIGKILL từng bước cập nhật.
`backend/tests/conformance/test_home_install.py` dùng bản cài, cổng và clone
tạm riêng, đăng nhập HTTPS bằng Playwright, tạo/duyệt request giả lập,
backup/restore, cập nhật hai commit và migration lỗi, rồi gỡ trong `finally`.
Test này cần Docker socket dùng được từ container và Chrome; nếu sandbox
không cho bind socket/cổng, phải chạy ngoài sandbox. Không coi test giả là
bằng chứng toàn bộ stack đã chạy thật. Không prune và không dọn theo tên chung.
