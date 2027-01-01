# Cài YuCrew bằng Docker

Bản cài dành cho Ubuntu amd64 có Docker Engine, Compose từ 2.24, Git và Bash. Chưa hỗ trợ Windows, WSL, ARM hoặc macOS. Người cài cần quyền dùng Docker; không chạy lệnh cài bằng root và không dùng chung thư mục dữ liệu cho hai bản cài.

## Cài và đăng nhập

Mở thư mục YuCrew đã được cấp quyền và chạy:

```bash
./yucrew install
```

Bản mới mặc định lấy `YUCREW_EXECUTION=simulated`, không cần tài khoản model; biến môi trường là giá trị mặc định lúc tạo bản cài. Sau đó đổi chế độ chạy và các chế độ GitHub, merge, bootstrap, dependencies trong **Cài đặt** trên trang. Các thay đổi có hiệu lực ngay trong API; worker nhận revision mới, dừng nhận stage, đợi stage đang chạy kết thúc rồi tự khởi động lại. Tạo mật khẩu chủ sở hữu khi được hỏi; không đưa mật khẩu vào dòng lệnh. Mở địa chỉ được in sau khi cài, mặc định là `https://console.yucrew.localhost:18443/login`. Trước khi đăng nhập, thêm chứng chỉ công khai `caddy/caddy/pki/authorities/local/root.crt` trong thư mục dữ liệu YuCrew vào danh sách tin cậy của máy hoặc trình duyệt. Thư mục mặc định là `~/.local/share/yucrew`. Lưu riêng `backups/owner-recovery` để dùng khi cần khôi phục.

Để chuyển sang chạy thật, cấu hình công cụ trên máy theo [hướng dẫn vận hành lần đầu](first-run.md), rồi kiểm chứng từng công cụ bằng `./yucrew certify claude` hoặc `./yucrew certify codex`. Bật công cụ đã kiểm bằng `./yucrew enable claude` hoặc `./yucrew enable codex` sau khi đọc và đồng ý các điều kiện hiển thị. Khi công cụ thay đổi, kiểm chứng lại trước khi dùng. Sau đó thêm tài khoản và đổi chế độ **Thực thi** trong Cài đặt trên trang.

Lệnh cài dựng thêm image kiểm chứng từ target `certify` và bộ test trong
`backend/tests`. Image được gắn nhãn bản cài và ID image được ghi vào
`compose-vars` để dịch vụ `ops` chạy lượt kiểm tra. Nếu bước dựng image này lỗi,
cài đặt vẫn tiếp tục; `certify` sẽ báo `certify_image_missing` cho tới lần cài
hoặc cập nhật dựng thành công. Cập nhật lưu ID cũ cùng cấu hình Compose; khi
rollback, `start` dùng lại ID cũ. `uninstall` chỉ xóa image mang nhãn bản cài.

## Docker và hệ thống

Sau khi đăng nhập, mở **Docker & hệ thống** để xem tình trạng các dịch vụ của bản cài, hộp đang chạy, dung lượng và phiên bản công cụ. Tại đây có thể xem nhật ký đã che thông tin bí mật và thực hiện những thao tác dịch vụ được phép. Cơ sở dữ liệu chỉ cho xem nhật ký; một số dịch vụ không có nút dừng để giữ trang hoạt động.

Khi khởi động lại dịch vụ xử lý có việc đang chạy, đọc cảnh báo và chọn cách chờ phù hợp. Nếu thông tin có thể đã cũ hoặc dịch vụ quản lý không hoạt động, trang sẽ báo; hãy khôi phục dịch vụ trước khi tin vào trạng thái hoặc gửi thao tác mới. Mục dọn dung lượng cho xem danh sách trước khi xác nhận, chỉ xử lý tài nguyên đủ điều kiện của bản cài này và không xóa dữ liệu. Dịch vụ của dự án khác không hiện trên trang.

## Cài đặt

Mở **Cài đặt** để đổi múi giờ, ngôn ngữ mặc định, hạn mức, thực thi, GitHub, merge, bootstrap, dependencies và các tính năng được phép; **Về mặc định** khôi phục giá trị mặc định sau khi xác nhận. Chế độ thực thi và các chế độ chạy áp dụng ngay cho API; worker tự khởi động lại an toàn khi thấy revision mới. Preview luôn chạy như một dịch vụ, nhưng không nhận việc khi thực thi đang mô phỏng. Múi giờ dùng để tính hạn mức theo ngày. Model tự động được đặt ở **Phân công**. Trang không hiện khóa bí mật hay đường dẫn trên máy. Xem thêm [Chi phí và hạn mức](cost-and-limits.md).

## Đăng nhập trên máy cá nhân

Trong Cài đặt, tắt **Đăng nhập bằng mật khẩu** bằng mật khẩu hiện tại để mở YuCrew trực tiếp trên máy này. Bất kỳ người hoặc chương trình nào trên máy đều có thể mở YuCrew khi tính năng tắt. Bật lại để thu hồi các phiên không dùng mật khẩu. Tại terminal, dùng `./yucrew admin password-login off`, `on` hoặc `status` để đổi hoặc xem trạng thái. Phiên đăng nhập có thời hạn tối đa 30 ngày và hết hạn sau 30 ngày không hoạt động. Qua proxy khác hoặc tên miền công khai luôn cần mật khẩu.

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
`install` và `update` dựng image này cùng image dịch vụ; lỗi dựng chỉ in một
dòng và không dừng cài đặt/cập nhật. `ops` dùng ID image trong `compose-vars`
để chạy `./yucrew certify claude` hoặc `codex`, với cấu hình người dùng, giới
hạn, mount và network mode lấy từ container worker đang chạy. Hộp ngoài dùng
cùng mạng với worker để positive control của `egress-closed` tới listener qua
gateway; các hộp được kiểm tra bên trong vẫn áp dụng mạng riêng theo bài test.
Lượt kiểm có giới hạn manager 15 phút, pytest bên trong tối đa 14 phút, và dọn
hộp cùng tài nguyên mang install label riêng khi xong, timeout, dừng ops hoặc
ops khởi động lại. Manager tự xác thực report rồi lưu profile khi mọi case
đạt; lượt lỗi vẫn trả report theo từng case và không thay profile đã chứng
nhận. Trang đọc tiến độ và report từ command status. Report file nằm ở
`data/certification/<cli>/report.json`.
Không có tài khoản model thật tham gia. Đổi binary hoặc companion làm chứng
nhận cũ hết hiệu lực: chạy lại chứng nhận. Chứng nhận không tự bật CLI.
`enable` phải có đồng ý riêng; Codex hiện có ngoại lệ `codex-mcp-resources`,
được in ra trước khi hỏi. Đăng nhập và tạo tài khoản qua trang sau khi chứng nhận.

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

## Chuyển từ bản chạy trực tiếp

Dừng API, worker, web và Caddy của bản cũ; giữ PostgreSQL cũ hoạt động để chụp bản sao chỉ đọc. Hoàn tất mọi stage, preview và runtime chưa xác nhận trước khi chuyển. Cần giữ môi trường Python của mã đang chuyển tại `backend/.venv` (cùng các phụ thuộc của backend) để tiền kiểm chỉ đọc trước khi tạo home; thiếu môi trường này lệnh trả `adopt_preflight_python_missing`, không tự cài gói. Dùng thư mục mới trống, quyền `0700`; không dùng thư mục bản cũ làm `YUCREW_HOME`. `install` vẫn từ chối thư mục bản cũ.

```bash
YUCREW_HOME=/duong-dan/ban-moi ./yucrew adopt /duong-dan/ban-cu
# Chọn CLI thật khi cấu hình công cụ đã sẵn sàng:
YUCREW_HOME=/duong-dan/ban-moi ./yucrew adopt /duong-dan/ban-cu --execution claude
# Nhập thêm cấu hình không bí mật từ tệp KEY=VALUE do chủ sở hữu tạo:
YUCREW_HOME=/duong-dan/ban-moi ./yucrew adopt /duong-dan/ban-cu --config /duong-dan/cau-hinh
```

Tệp `--config` thuộc người chạy, có quyền `0600` hoặc `0644`, không phải symlink. Các giá trị trong tệp ghi đè cấu hình không bí mật từ bản cũ; khóa không hỗ trợ bị từ chối bằng `adopt_config_unknown: <tên khóa>`, giá trị có dấu hiệu bí mật trả `adopt_config_invalid`. Đọc được cả tiền tố `AEGISFLOW_` của bản cũ, nhưng chỉ ghi `YUCREW_` vào bản mới. Không ghi bí mật vào tệp này.

Các khóa được mang qua gồm `YUCREW_GITHUB`, `YUCREW_DEPENDENCIES`, `YUCREW_KNOWLEDGE`, `YUCREW_CLAUDE_PATH`, `YUCREW_CODEX_PATH`, `YUCREW_CODEX_MODEL_CHEAP`, `YUCREW_CODEX_MODEL_STRONG`, `YUCREW_GITLEAKS_PATH`, `YUCREW_SEMGREP_VENV`, `YUCREW_LIBRARY_TOOLS` và nhóm trình duyệt `YUCREW_BROWSER_CHROME`, `YUCREW_BROWSER_NODE`, `YUCREW_BROWSER_PLAYWRIGHT`, `YUCREW_BROWSER_AXE`, `YUCREW_BROWSER_FONTS`. Các khóa trình duyệt khác không được hỗ trợ. Đường dẫn công cụ đi qua bước `tools`, gắn chỉ đọc vào worker và preview; CLI phải có chứng nhận phù hợp trước khi nhận việc.

Riêng cây `data/sha256` chấp nhận quyền nhóm đọc và setgid (thường là thư mục `2750`, file `0640`), miễn nhóm không được ghi và người khác không được đọc/ghi. Bản sao dùng thư mục `0700`, file `0600`; các thành phần khác vẫn cần quyền riêng tư như trước. Đối chiếu số hàng hoàn tất trước bước Compose nhập và duyệt Library đi kèm với actor `yucrew-installation`. Con trỏ phiên bản Agent Registry đã chọn ở bản cũ được giữ nguyên, kể cả khi khác phiên bản đi kèm mã mới.

Ví dụ giữ cổng cũ khi chúng đã được giải phóng: `YUCREW_CONSOLE_PORT=8443 YUCREW_API_PORT=8110 YUCREW_PREVIEW_PORT=8112 YUCREW_WEB_PORT=3110 YUCREW_HOME=/duong-dan/ban-moi ./yucrew adopt /duong-dan/ban-cu`. Muốn giữ địa chỉ console, đặt các biến cổng `YUCREW_CONSOLE_PORT`, `YUCREW_API_PORT`, `YUCREW_PREVIEW_PORT`, `YUCREW_WEB_PORT` tương ứng cổng cũ trước khi chạy; PostgreSQL mới phải dùng cổng khác PostgreSQL cũ. Công cụ host được nhập qua `config` và kiểm qua `tools`. Không đưa mật khẩu vào biến môi trường hay dòng lệnh.

Trước khi ghi home mới, lệnh từ chối nguồn thiếu thành phần hoặc sai quyền, tiến trình API/worker còn sống (kể cả không có pidfile), khóa worker đang giữ, stage/sandbox/runtime hoặc thao tác đăng nhập chưa đóng, thiếu dung lượng (hai lần tổng dữ liệu/DB cộng 5 GiB dự phòng như `doctor`) và schema mới hơn mã. Lệnh tạo mật khẩu DB mới, giữ khóa cũ và `data/runtime/box.key`, dump cùng snapshot chỉ đọc, đối chiếu số hàng trước/sau migration, digest blob và thử giải mã từng loại hộp đang có. Đường dẫn `repository_binding.clone_path`, file `.git`, `worktrees/*/gitdir`, `commondir`, `core.worktree` và `objects/info/alternates` đổi sang bản mới. Các symlink nội bộ trong dữ liệu, login và backup cũng đổi đích sang bản sao; không đi theo symlink để đọc file. `runtime/install-id` nhận tên bản cài mới; `certification/` được chuyển bằng bản sao vào `data/certification/`. Nội dung chứng cứ, báo cáo chứng nhận và audit giữ nguyên. Thư mục đăng nhập được sao chép nguyên dạng, không phân tích file đăng nhập. Phiên web bị thu hồi; chỉ credential thiếu cần đăng nhập hoặc lưu lại.

Mã khôi phục chủ cũ được giữ ở `secrets/owner-recovery` trong bản mới. Bản mới khởi động **tạm dừng**. Kiểm `doctor`, project/repository, hai phía dữ liệu, blob, tài khoản CLI và quyền GitHub trước khi `admin service-resume --github-checked`. Xem các dòng `paths.rewritten`, `paths.preserved` và `key.*: yes/no`; dòng `signin.restored` nêu nhãn tài khoản đã che bí mật cần đăng nhập lại. Giữ file khôi phục chủ và tin cậy chứng chỉ Caddy mới nếu cần.

Nếu bị gián đoạn trước khi tạo home hoặc mới có khóa/trạng thái `preparing` chưa ghi định danh, `--again` bắt đầu lại mà không xóa dữ liệu. Nếu bị gián đoạn, xem `adopt-state`, sửa nguyên nhân rồi chạy lại cùng lệnh với `--again`. Chỉ nhận `--again` khi có dấu bản cài và trạng thái adopt; nếu đã `done`, chỉ chạy lại `doctor`, không xóa dữ liệu; `YUCREW_INSTALL`, nếu đặt, phải trùng tên đã ghi trong dấu bản cài. Với pha chưa hoàn tất, lệnh dừng đúng bản Compose đó cùng helper adopt còn sót, rồi xóa các tên do adopt tạo trong thư mục mới, không đụng nguồn. Không dùng thư mục mới để chứa dữ liệu khác trong khi chuyển.

Để quay lại: `YUCREW_HOME=/duong-dan/ban-moi ./yucrew stop`, rồi khởi động PostgreSQL cũ từ đúng container/volume cũ nếu đã dừng, sau đó API, worker, web và Caddy cũ. Không chạy hai bản cùng lúc. Việc đăng nhập hoặc làm mới token ở bản mới có thể làm token của bản cũ hết hiệu lực; sau khi quay lại, tài khoản có thể cần đăng nhập lại. So dump database và digest blob với bản trước chuyển trước khi cho nhận việc. Database, volume, khóa, đăng nhập và dữ liệu nguồn không bị sửa, di chuyển hoặc xóa. Mọi thay đổi phát sinh sau khi mở lại bản mới không tự đồng bộ về bản cũ; đối soát GitHub trước khi chạy tiếp.

### Cách ly khi worker chạy trong Docker

Worker và dịch vụ preview giữ socket Docker để tạo hộp ngang hàng. Socket và
quyền mạng host không được truyền vào hộp của agent. Bộ kiểm S2 mở stage thật
với CLI/model giả; từng probe có đối chứng mở đúng một lớp bảo vệ.

| Hộp / đích | Có thể tới | Lớp chặn phần còn lại |
|---|---|---|
| Sandbox, checks, scan | Workspace được cấp; scratch riêng khi cần | Mount tối thiểu, PID namespace; mạng `none` |
| Controller | Broker, model qua proxy, thư mục đăng nhập được cấp | Mount tối thiểu; mạng request `internal`, gateway `isolated` |
| Cài dependency | Registry được duyệt qua proxy, volume dependency | Mạng nội bộ; proxy kiểm host/port và địa chỉ riêng tư |
| Browser, app preview, relay preview | App cùng mạng, workspace hoặc job/kết quả/socket relay riêng | Mạng nội bộ `isolated`, mount đúng lượt |
| Proxy egress | Internet trực tiếp để chuyển tiếp đích được duyệt | Chỉ chạy mã proxy sản phẩm; allowlist và kiểm địa chỉ riêng tư cho lưu lượng qua proxy |
| Mọi hộp agent | Không có socket Docker, khóa mã hóa, URL DB, home chủ máy, dữ liệu hay `/tmp` của worker, môi trường tiến trình ngoài hộp | Không gắn nguồn đó; namespace PID; quyền file |
| Mọi hộp agent → host | Không tới DB/API/web/preview/đăng nhập OAuth bind loopback; không tới request khác | Bind loopback phía host; mạng tách theo request; gateway `isolated` |
| Mọi hộp agent → metadata | Không được phép qua proxy | Kiểm IP sau phân giải DNS, từ chối địa chỉ riêng/link-local |
| Mọi hộp | Không thêm quyền, capability, thiết bị hay ghi root filesystem; giới hạn PID/RAM | UID thường, `no-new-privileges`, `cap-drop=ALL`, root chỉ đọc, cgroup |

Proxy có egress nên có thể tới listener bind `0.0.0.0` trên host; các dịch vụ
chủ máy cần giữ bind loopback. Proxy không giữ đăng nhập hoặc file dự án.
Worker được phép đọc đúng dữ liệu/secret đã gắn, chạy UID thường với root chỉ
đọc và không capability; giá trị secret không nằm trong `docker inspect`.

Ma trận probe / lớp / đối chứng / kết quả được lưu trong thuộc tính pytest
`worker-isolation`; mã `weakening-red` chỉ được ghi sau khi chính assertion
ban đầu đã đỏ. Thiếu đối chứng của một hộp làm cả bài kiểm thất bại.

| Probe | Lớp | Làm yếu đúng lớp | Kết quả cần đạt |
|---|---|---|---|
| Mở hai đường socket, dữ liệu, login, khóa, URL DB, home, tmp worker và file request khác | Mount tối thiểu | Gắn riêng từng nguồn vào cùng đích | Chặn → đọc/kết nối được; controller chỉ được thấy login đã cấp |
| Đọc environ của worker và các hộp khác | PID namespace | Chỉ đổi sang PID host, dùng tiến trình đối chứng cùng UID | Chặn → đọc được |
| TCP tới DB/API/web/preview/OAuth qua loopback, từng gateway và từng IP LAN | Network namespace, bind loopback, gateway isolated, internal | Đổi sang host; đổi bind; đổi riêng gateway mode; bỏ riêng internal trên cùng mode | Chặn → kết nối được tới listener của bài kiểm |
| TCP tới hộp request khác | Mạng riêng theo request | Chỉ nối thêm mạng request đối chứng | Chặn → kết nối được |
| Metadata và Internet trực tiếp | Không có đường mạng ra ngoài | Nối mạng đích giả có cùng IP, không gửi dữ liệu ra Internet | Chặn → kết nối được; proxy egress là ngoại lệ tin cậy |
| CONNECT tới IP riêng và host ngoài allowlist | Proxy kiểm IP và host/port | Chỉ bật allow_private hoặc thêm host vào allowlist | HTTP 403 → 200 với server giả |
| Ghi root, raw socket, mknod, setuid và cờ no-new-privileges | Root chỉ đọc, cap-drop, UID thường, no-new-privileges | Bỏ riêng từng cờ; raw socket/mknod có đối chứng UID 0 ở cả hai phía | Chặn/cờ đúng → assertion đỏ |
| Fork và cấp phát quá trần | Cgroup PID/RAM | Tăng riêng một trần, vẫn thử theo trần ban đầu | EAGAIN/OOM → vượt được trần cũ |
| Mount và inspect của worker/preview service | Danh sách mount, mount secret chỉ đọc, secret qua file | Thêm mount; bật ghi từng mount; thêm canary vào env | Assertion đỏ; không in giá trị secret |

Các cổng host đều do bài kiểm tự chọn và giữ listener sống đến hết đối chứng;
từng địa chỉ LAN có đối chứng dương từ mạng host, listener chịu được 16 kết
nối chờ đồng thời để tránh báo chặn giả khi probe nối dồn nhiều địa chỉ.
Tên OAuth-1455 mô tả dịch vụ, không chiếm cổng đăng nhập đang dùng. Hộp Node
được gắn riêng Python và thư viện chuẩn chỉ đọc để dùng cùng probe. Hộp phụ
được mở tuần tự bằng hàm sản phẩm trong khi stage gốc còn sống; không chạy
thêm worker tranh database. Không cần tài khoản hay dịch vụ Internet thật.
