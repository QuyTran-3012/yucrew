# Cài đặt và vận hành lần đầu

Cài bằng một lệnh, không cần Python/Node trên host: xem [cài bằng Docker](docker-install.md). Phần dưới dành cho cách cài systemd.

Với bản Docker, dùng `./yucrew certify claude` hoặc `./yucrew certify codex`;
image kiểm chứng được dựng cùng lúc cài/cập nhật và chạy bởi dịch vụ `ops` theo
cấu hình worker. Phần chứng nhận systemd bên dưới vẫn dùng trực tiếp lệnh
Python trên máy.

Xem thêm [hướng dẫn chi phí và hạn mức](cost-and-limits.md) và [CLI và tài khoản](accounts.md)
để hiểu nguồn hạn mức, lịch sử thay đổi, credential, model và quota.

Tài liệu này dành cho chủ sở hữu trên một máy Ubuntu. Mở một shell root bằng
`sudo -i`; mọi lệnh dưới đây chạy trong cùng shell đó, trừ khi khối lệnh nói rõ
khác đi. Không dán mật khẩu hoặc khóa vào terminal.

YuCrew chỉ bind trên loopback: API `127.0.0.1:8100`, web `127.0.0.1:3100`,
console `https://console.yucrew.localhost:8443` và PostgreSQL
`127.0.0.1:5435`. Mặc định stage chạy mô phỏng; có thể chuyển sang CLI đã
chứng nhận sau khi cấu hình tài khoản.

Các biến chế độ chạy trong `api.env` và `worker.env` là giá trị mặc định lúc
khởi tạo dịch vụ. Sau đó, đổi Thực thi, GitHub, Merge, Bootstrap và Dependencies
trong Cài đặt trên trang: API đọc giá trị mới ở request kế tiếp, worker nhận
revision mới và tự khởi động lại sau khi stage đang chạy kết thúc. Worker
systemd dùng `Restart=always` để khởi chạy lại sau khi thoát mã 0. Preview cũng
được cài như dịch vụ thường trực và không nhận việc khi đang mô phỏng.
Sau khi cập nhật unit trên máy đã cài, chạy `systemctl daemon-reload` một lần.

## 1. Chuẩn bị

Cài Docker, `uv`, Node.js 22 cho cả máy (kho NodeSource, hoặc gói của Ubuntu nếu
đúng bản 22; không dùng nvm), `pg_dump` và `pg_restore` 17 (kho PGDG). Xác nhận `uv` nằm trong PATH của root và Node nằm
ở `/usr/bin/node`, kể cả khi kiểm tra bằng tài khoản web:

```bash
docker --version
command -v uv
uv --version
test "$(readlink -f "$(command -v uv)")" = /usr/bin/uv -o "$(readlink -f "$(command -v uv)")" = /usr/local/bin/uv
/usr/bin/node --version
pg_dump --version
pg_restore --version
```

Kết quả cần có Node `v22.x` và hai công cụ PostgreSQL `17.x`.

## 2. Tài khoản, mã nguồn và thư mục

```bash
groupadd --system aegisflow
groupadd --system aegisflow-key
useradd --system --home-dir /nonexistent --shell /usr/sbin/nologin --gid aegisflow aegisflow-api
useradd --system --home-dir /nonexistent --shell /usr/sbin/nologin --gid aegisflow aegisflow-worker
useradd --system --home-dir /nonexistent --shell /usr/sbin/nologin --gid aegisflow aegisflow-web
usermod -a -G aegisflow-key aegisflow-worker
runuser -u aegisflow-web -- node --version
install -d -o root -g aegisflow -m 0750 /opt/aegisflow
install -d -o aegisflow-worker -g aegisflow -m 2750 /var/lib/aegisflow/artifacts
install -d -o root -g root -m 0711 /etc/aegisflow
install -d -o root -g root -m 0700 /etc/aegisflow/recovery
```

Backup phải nằm trên ổ đĩa khác. Thay UUID bằng phân vùng đã chuẩn bị, cấu hình
`/etc/fstab` để mount lại sau khởi động và kiểm tra mount trước khi chạy backup:

```bash
install -d -m 0755 /var/backups/aegisflow
BACKUP_DEVICE=/dev/disk/by-uuid/REPLACE_WITH_BACKUP_UUID
mount "$BACKUP_DEVICE" /var/backups/aegisflow
mountpoint -q /var/backups/aegisflow
chown aegisflow-worker:aegisflow /var/backups/aegisflow
chmod 0700 /var/backups/aegisflow
```

Nếu dùng đường dẫn khác, đổi `YUCREW_BACKUP_DIR` trong `worker.env` và tạo
systemd drop-in cho `aegisflow-backup.service` với `[Service]` và
`ReadWritePaths=/duong-dan-tren-dia-khac`, rồi chạy `systemctl daemon-reload`.

Nếu máy đã có đối tượng tài khoản hoặc nhóm, kiểm tra bằng `getent` rồi bỏ qua
dòng tạo tương ứng. `/etc/aegisflow` để mode `0711`: worker đi qua được để đọc
khóa, nhưng không ai ngoài root liệt kê được file bên trong.

Đặt `SRC` là clone nguồn. `safe.directory` cần có vì clone thuộc tài khoản thường,
root đọc sẽ bị Git từ chối. Archive chỉ
chứa tracked files của commit hiện tại, nên không mang theo `.git`,
`node_modules`, `.next`, `.venv`, cache hoặc database cục bộ:

```bash
SRC=/path/to/aegisflow
git -c safe.directory="$SRC" -C "$SRC" archive HEAD | tar -x -C /opt/aegisflow
cd /opt/aegisflow
UV_PYTHON_INSTALL_DIR=/opt/aegisflow/.python UV_CACHE_DIR=/opt/aegisflow/.uv-cache uv venv backend/.venv --python 3.12
UV_PYTHON_INSTALL_DIR=/opt/aegisflow/.python UV_CACHE_DIR=/opt/aegisflow/.uv-cache uv sync --project backend --locked
npm --prefix web ci
npm --prefix web run build
case "$(readlink -f backend/.venv/bin/python)" in /opt/aegisflow/*|/usr/*) echo ok ;; *) echo "Python nằm sai chỗ" ;; esac
runuser -u aegisflow-api -- backend/.venv/bin/python --version
test -d /opt/aegisflow/web/.next
```

`uv venv` và `uv sync` đều đặt Python và cache ngoài home directory vì các unit
có `ProtectHome=true`.

## 3. Mật khẩu, khóa và file môi trường

Các unit dùng bốn `EnvironmentFile`: `db.env`, `api.env`, `worker.env` và
`web.env`. `systemd` mở chúng bằng root, vì vậy cả bốn file và file mật khẩu
đều là `root:root` với mode `0600`. Tài khoản web thuộc nhóm `aegisflow` nhưng
không có quyền đọc chúng. `service-resume` mở `YUCREW_KEY_FILE` bằng chính
worker, nên khóa thuộc `root:aegisflow-key` mode `0640`; chỉ worker ở nhóm
`aegisflow-key` đọc được, web không đọc được.

```bash
old_umask="$(umask)"
umask 077
openssl rand -hex 32 > /etc/aegisflow/db-password
openssl rand -hex 32 > /etc/aegisflow/key
db_password="$(< /etc/aegisflow/db-password)"
printf '%s\n' 'YUCREW_DB_PASSWORD_FILE=/etc/aegisflow/db-password' > /etc/aegisflow/db.env
printf '%s\n' "YUCREW_DATABASE_URL=postgresql+psycopg://aegisflow:${db_password}@127.0.0.1:5435/aegisflow" 'YUCREW_DATA_DIR=/var/lib/aegisflow/artifacts' 'YUCREW_CONSOLE_ORIGIN=https://console.yucrew.localhost:8443' 'YUCREW_BIND_HOST=127.0.0.1' 'YUCREW_BIND_PORT=8100' > /etc/aegisflow/api.env
printf '%s\n' "YUCREW_DATABASE_URL=postgresql+psycopg://aegisflow:${db_password}@127.0.0.1:5435/aegisflow" 'YUCREW_DATA_DIR=/var/lib/aegisflow/artifacts' 'YUCREW_KEY_FILE=/etc/aegisflow/key' 'YUCREW_BACKUP_DIR=/var/backups/aegisflow' > /etc/aegisflow/worker.env
printf '%s\n' 'YUCREW_DATA_SOURCE=api' > /etc/aegisflow/web.env
unset db_password
umask "$old_umask"
chown root:root /etc/aegisflow/db-password /etc/aegisflow/db.env /etc/aegisflow/api.env /etc/aegisflow/worker.env /etc/aegisflow/web.env
chown root:aegisflow-key /etc/aegisflow/key
chmod 0600 /etc/aegisflow/db-password /etc/aegisflow/db.env /etc/aegisflow/api.env /etc/aegisflow/worker.env /etc/aegisflow/web.env
chmod 0640 /etc/aegisflow/key
stat -c '%U:%G %a %n' /etc/aegisflow/db-password /etc/aegisflow/key /etc/aegisflow/*.env
```

Compose đọc `YUCREW_DB_PASSWORD_FILE` trên host. Entrypoint chính thức của
image `postgres:17` chạy đầu bằng root, đọc secret đã mount tại
`/run/secrets/db_password`, rồi khởi động PostgreSQL bằng user postgres; vì
vậy mode `0600` của file host vẫn đúng và không cần cấp quyền cho web hoặc
worker.

## 4. Database và migration

```bash
(
set -e
install -o root -g root -m 0644 /opt/aegisflow/deploy/systemd/*.service /etc/systemd/system/
install -o root -g root -m 0644 /opt/aegisflow/deploy/systemd/*.timer /etc/systemd/system/
systemctl daemon-reload
systemctl enable --now aegisflow-db.service
systemctl is-active --quiet aegisflow-db.service
set -a
. /etc/aegisflow/api.env
set +a
/opt/aegisflow/backend/.venv/bin/python -c 'import os; from aegisflow.db.engine import make_engine; from aegisflow.db.migrate import migrate; e=make_engine(os.environ["YUCREW_DATABASE_URL"]); c=e.connect(); migrate(c); c.commit(); c.close(); e.dispose()'
)
```

## 5. Unit và TLS nội bộ

```bash
systemctl enable --now aegisflow-api.service aegisflow-web.service aegisflow-worker.service
systemctl enable --now aegisflow-proxy.service
systemctl enable --now aegisflow-backup.timer aegisflow-retention.timer
systemctl --no-pager --plain --type=service --type=timer | grep aegisflow
```

Caddy dùng image `caddy:2.10.2-alpine@sha256:4c6e91c6ed0e2fa03efd5b44747b625fec79bc9cd06ac5235a779726618e530d`, đúng với `ExecStart` của proxy:

```bash
(
set -e
deadline=$((SECONDS + 60))
while (( SECONDS < deadline )); do
  timeout "$((deadline - SECONDS))" docker run --rm -v aegisflow-caddy-data:/data caddy:2.10.2-alpine@sha256:4c6e91c6ed0e2fa03efd5b44747b625fec79bc9cd06ac5235a779726618e530d cat /data/caddy/pki/authorities/local/root.crt > /tmp/aegisflow-root.crt 2>/dev/null || true
  test -s /tmp/aegisflow-root.crt && break
  sleep 1
done
test -s /tmp/aegisflow-root.crt
install -o root -g root -m 0644 /tmp/aegisflow-root.crt /usr/local/share/ca-certificates/aegisflow-local.crt
update-ca-certificates
rm -f /tmp/aegisflow-root.crt
)
```

Bước này không bắt buộc. Chrome và Firefox trên Linux có kho chứng chỉ riêng: nhập
`/usr/local/share/ca-certificates/aegisflow-local.crt` trong phần quản lý chứng chỉ
của trình duyệt. Không nhập thì trình duyệt cảnh báo và hỏi trước khi mở trang.

## 6. Chủ sở hữu, đăng nhập và profile

`owner-init` và `owner-recover` chạy bằng root vì chúng cần đọc `api.env` và
ghi thư mục recovery chỉ root đọc. `owner-init` tạo file mới mode `0600`, hỏi
mật khẩu hai lần và không in mã. `owner-recover` đọc mã đó, đổi mật khẩu và
thu hồi tất cả session hiện có.

```bash
set -a
. /etc/aegisflow/api.env
set +a
/opt/aegisflow/backend/.venv/bin/python -m aegisflow.admin.cli owner-init --recovery-file /etc/aegisflow/recovery/owner-recovery
stat -c '%U:%G %a %n' /etc/aegisflow/recovery/owner-recovery
/opt/aegisflow/backend/.venv/bin/python -m aegisflow.admin.cli project-create --name 'My project'
```

`project-create` in mã project. Trên trang **Repositories**, chọn **Add repository**,
chọn project và nhập URL kho. Nhập tên hồ sơ truy cập và token GitHub vào ô mật khẩu,
giữ ba quyền rồi bấm **Kiểm tra và lưu**. Liên kết tạo token mở GitHub ở tab mới:
chỉ chọn kho này; **Contents** và **Pull requests** đều **Read and write**.
Worker kiểm quyền trước khi lưu; nếu thiếu quyền, token cũ vẫn dùng được. Ô token
được xóa ngay sau khi gửi, kể cả khi có lỗi. Trong chế độ mô phỏng, trang báo rõ
không gọi GitHub. Trang chi tiết kho cho phép thay token, xem lần kiểm gần nhất và
xóa sau xác nhận; đang push thì phải đợi. Bản nháp chưa xử lý hết hạn sau 10 phút;
bản lưu đã bắt đầu được worker phục hồi trước khi nhận bản mới.

Cách thứ hai ở terminal: cấp cho project một profile, tên profile là tên sẽ chọn
khi đăng ký repository:

```bash
/opt/aegisflow/backend/.venv/bin/python -m aegisflow.admin.cli profile-grant --project '<project-id>' --ref github-read --read
```

Chép file recovery sang nơi cất giữ ngoài máy. Chỉ khi quên mật khẩu mới chạy:

```bash
/opt/aegisflow/backend/.venv/bin/python -m aegisflow.admin.cli owner-recover --recovery-file /etc/aegisflow/recovery/owner-recovery
```

Đăng nhập tại console, kiểm tra rồi đăng xuất. Profile repository chỉ được lưu,
không gọi GitHub.

## Ngân sách và đối soát token

Trong cả `api.env` và `worker.env`, đặt cùng giá trị cho `YUCREW_TIMEZONE`,
`YUCREW_PROJECT_DAY_TOKENS` và `YUCREW_GLOBAL_DAY_TOKENS`; nếu bỏ trống cả
hai bên thì mặc định lần lượt là `Asia/Ho_Chi_Minh`, `2000000` và `4000000`.
Ngày ngân sách tính theo múi giờ này. Sau khi sửa, khởi động lại cả API và
worker. Quỹ của một ngày được tạo ở lượt gọi model đầu tiên trong ngày và giữ
hạn mức lúc đó, nên hạn mức ngày mới có hiệu lực từ ngày kế tiếp. Hạn mức của
yêu cầu và của từng bước lấy từ registry; workflow small-change là 800.000 token
và 90 phút chạy, không tính thời gian chờ duyệt.

- **Từ 80%:** quỹ của yêu cầu hoặc của project ghi một cảnh báo; quỹ toàn hệ
  thống mở một sự cố.
- **Không đủ chỗ cho lượt kế:** yêu cầu bị chặn với lý do hết ngân sách hoặc hết
  thời gian chạy, không tạo lượt chạy và không tính là một lần thử.
- **Nâng hạn mức:** mở lượt chạy của yêu cầu, chọn nâng hạn mức, nhập số mới rồi
  bấm thử lại yêu cầu. Hạn mức chỉ nâng được, và không vượt qua quỹ ngày: quỹ ngày
  hết thì chờ sang ngày mới.
- **Khoản chưa rõ:** lượt chạy bị dừng hoặc mất số liệu vẫn giữ nguyên phần đã
  xin. Vào màn Cost, nhập số thực, hoặc chấp nhận toàn bộ khoản giữ là đã dùng.
  Quá 24 giờ chưa đối soát thì hệ thống mở sự cố.

Chưa cài bảng giá nên cột chi phí ghi là chưa có giá; số token vẫn đầy đủ.

## Agent CLI

Worker chạy Claude Code trong container điều khiển riêng. CLI chỉ có các công cụ
của YuCrew; mọi lệnh nó gọi chạy trong một sandbox khác, không có token và mặc
định không có mạng. Mặc định `YUCREW_EXECUTION=simulated`; muốn dùng Claude
thật phải đặt `YUCREW_EXECUTION=claude`, có tài khoản và hoàn tất chứng nhận.
K07 đã soạn context và prompt thật, nhưng các phần chưa có trong K08/K09 vẫn mô
phỏng: bước `verify` chính thức/đối chiếu acceptance của K08 và việc lấy clone
repository thật của K09.

Các quyền, skill và prompt được chọn từ `config/permissions.yaml`,
`config/skills.yaml` và `prompts/stages/`. Sửa nguồn tương ứng rồi chạy lại test
context; không sửa stage id ở nơi khác. Skill có sẵn nằm ở `skills/builtin/` và được
đọc tự động. Chỉ khi thêm skill ngoài repository mới cần `YUCREW_SKILL_ROOTS`,
dưới dạng chuỗi `name=/absolute/path:name2=/absolute/path2`.
Không đặt token hoặc nội dung nhạy cảm vào biến skill.

Các khối dưới đây dùng chung hàm sau. Hàm chạy lệnh quản trị bằng user worker, vì
file token phải thuộc worker thì worker mới đọc được:

```bash
admin() (
  set -a; . /etc/aegisflow/worker.env; set +a
  cd /
  runuser -u aegisflow-worker -- /opt/aegisflow/backend/.venv/bin/python -m aegisflow.admin.cli "$@"
)
```

### Quyền Docker

```bash
usermod -a -G docker aegisflow-worker
```

**Quyền này tương đương root trên máy:** ai điều khiển được worker thì điều khiển
được Docker, rồi cả máy. Cách ly ở đây bảo vệ bạn trước lệnh do agent gọi, không
bảo vệ trước một worker đã bị chiếm. Cần mức cao hơn thì đặt YuCrew trên máy
riêng hoặc máy ảo riêng.

### Cài CLI và image nền

Muốn cài thêm Codex, làm xong phần này rồi theo [CLI thứ hai: Codex](second-cli.md).

Đặt file `claude` ở nơi worker đọc được, thuộc root, người khác không ghi được. Bản
nằm trong home directory không dùng được vì unit có `ProtectHome=true`.

```bash
install -o root -g root -m 0755 "$(readlink -f /path/to/claude)" /usr/local/bin/claude
runuser -u aegisflow-worker -- env HOME=/nonexistent DISABLE_AUTOUPDATER=1 /usr/local/bin/claude --version
printf '%s\n' 'YUCREW_CLAUDE_PATH=/usr/local/bin/claude' >> /etc/aegisflow/worker.env
docker pull ghcr.io/astral-sh/uv:0.6.5-python3.12-bookworm-slim@sha256:cfb37d07d85d4ac9d8d6005fc6f8353695dc52e458f3943d88b69c0b54f7150f
systemctl restart aegisflow-worker.service
```

Phiên bản và format usage được hỗ trợ nằm trong
`backend/aegisflow/usage/cli_versions.json`. Bản không có trong danh sách không
được bật và không bị tính thành 0 token. Xem [quy trình thêm phiên bản CLI mới](new-cli-version.md).
Hai image chạy được dựng tự động từ
image nền ở lần đầu, không cần mạng.

### Chứng nhận

Bộ chứng nhận chạy CLI thật với một model giả ngay trên máy: không cần tài khoản,
không gọi ra Internet, mất khoảng hai phút.

```bash
install -d -o aegisflow-worker -g aegisflow -m 0700 /var/lib/aegisflow/certification
(cd / && runuser -u aegisflow-worker -- /opt/aegisflow/backend/.venv/bin/python -m aegisflow.runtime.conformance --cli /usr/local/bin/claude --out /var/lib/aegisflow/certification)
cat /var/lib/aegisflow/certification/report.md
```

Dòng trạng thái phải là `certified` và mọi dòng kiểm tra đều "Đạt". Khi đó mới nhập báo cáo:

```bash
admin runtime-certify --report /var/lib/aegisflow/certification/report.json
```

### Bật và thêm tài khoản

Trước khi bật, tự đọc điều khoản hiện hành của Anthropic cho gói bạn dùng. Việc chạy
tự động liên tục bằng gói thuê bao có được phép hay không là điều bạn phải tự xác
nhận; `--accept-terms` ghi lại rằng bạn đã đọc.

```bash
admin runtime-enable --profile claude-linux --accept-terms
```

Để agent dùng công cụ `code_map`, chạy lại bộ chứng nhận bằng binary Claude đang dùng,
nhập báo cáo mới và bật lại profile bằng hai lệnh trên. Báo cáo mới phải có mục
`code-map-tool` đạt; báo cáo cũ vẫn dùng được cho lượt không có công cụ này.
Sau khi chứng nhận, công cụ chỉ hiện khi `code_map_prompt` bật và bản đồ đúng commit sẵn sàng.

Thêm tài khoản trên màn **Workspace → CLI và tài khoản**. Sau khi nâng cấp, mỗi tài
khoản hiện có cần được Check một lần: chỉ model đã Check và khả dụng mới được chọn;
nếu chưa kiểm tra, hệ thống báo `model_not_checked`. Hai biến tài khoản cũ được chấp
nhận để tương thích nhưng bị bỏ qua.

Các cách thêm, gồm đăng nhập bằng trình duyệt, dán mã Claude và API key, nằm trong [CLI và tài khoản](accounts.md).
Token thuê bao Claude cũ bị thu hồi khi nâng cấp; bật worker để dọn credential cũ rồi đăng nhập lại.

Bước cuối mới chuyển worker sang chạy thật. Trong bản này chưa có lệnh lấy repo thật về
máy, nên yêu cầu không có bản sao mã vẫn chạy mô phỏng:

```bash
printf '%s\n' 'YUCREW_EXECUTION=claude' >> /etc/aegisflow/worker.env
systemctl restart aegisflow-worker.service
```

Credential nằm trong `/var/lib/aegisflow/artifacts/runtime/accounts`, chỉ worker đọc được
và không vào bản backup; sau khi restore phải đăng nhập hoặc nhập key lại rồi Check.

Tắt CLI, hoặc bỏ một tài khoản. Thu hồi ở đây chỉ xóa token khỏi máy; muốn token hết
hiệu lực thì thu hồi thêm trong trang tài khoản Anthropic:

```bash
admin runtime-disable --profile claude-linux
admin account-revoke --account '<account-id>'
```

### Kiểm tra, quét và pull request nháp trên GitHub

Mục này bật kiểm tra, quét bí mật, quét Semgrep và bàn giao thay đổi lên GitHub.
YuCrew mở một pull request ở trạng thái **DRAFT**, trên nhánh
`aegisflow/<key>`. Merge vẫn tắt mặc định; khi bật, worker chỉ merge pull request
đã được chủ sở hữu duyệt và đã qua các kiểm tra bảo vệ.

Hãy thử trước trên một repository riêng. Tạo một fine-grained personal access
token chỉ có quyền trên repository đó, bật `Contents: Read and write` và
`Pull requests: Read and write`, rồi đặt ngày hết hạn. Token classic và SSH
không được hỗ trợ. Không dán token vào URL hoặc dòng lệnh.

Cài đúng hai phiên bản trong cấu hình. Cài ngoài `/opt/aegisflow` và để user
`aegisflow-worker` đọc được. Gitleaks là `8.30.1`; Semgrep là `1.190.0`. Khác
phiên bản thì bước quét bị chặn.

Tải Gitleaks từ [trang release](https://github.com/gitleaks/gitleaks/releases/tag/v8.30.1).
So SHA-256 của file nén với file checksum đăng cùng release rồi mới giải nén. Số
`sha256` trong `config/checks.yaml` là của bộ luật quét, không phải của file tải về.
Semgrep được cài từ PyPI vào virtual environment riêng, xem
[trang release](https://github.com/semgrep/semgrep/releases/tag/v1.190.0).
Không dùng `curl | sh`.

Ví dụ dưới đây giả sử binary Gitleaks đã kiểm nằm ở `/tmp/gitleaks`:

```bash
install -d -o root -g root -m 0755 /usr/local/lib/aegisflow-tools
install -o root -g root -m 0755 /tmp/gitleaks /usr/local/lib/aegisflow-tools/gitleaks
UV_PYTHON_INSTALL_DIR=/opt/aegisflow/.python UV_CACHE_DIR=/opt/aegisflow/.uv-cache uv venv /usr/local/lib/aegisflow-tools/semgrep-venv --python 3.12
UV_CACHE_DIR=/opt/aegisflow/.uv-cache uv pip install --python /usr/local/lib/aegisflow-tools/semgrep-venv/bin/python 'semgrep==1.190.0'
runuser -u aegisflow-worker -- /usr/local/lib/aegisflow-tools/gitleaks version
runuser -u aegisflow-worker -- /usr/local/lib/aegisflow-tools/semgrep-venv/bin/python -c 'import semgrep'
```

Dòng thứ năm phải in `8.30.1`, dòng cuối không in gì.

Thêm ba dòng sau vào `worker.env`, rồi khởi động lại worker:

```bash
printf '%s\n' 'YUCREW_GITHUB=real' 'YUCREW_GITLEAKS_PATH=/usr/local/lib/aegisflow-tools/gitleaks' 'YUCREW_SEMGREP_VENV=/usr/local/lib/aegisflow-tools/semgrep-venv' >> /etc/aegisflow/worker.env
systemctl restart aegisflow-worker.service
```

API không cần ba biến này. Chúng chỉ cấu hình worker; API vẫn dùng các biến đã có
trong `api.env`.

Đặt token bằng lệnh sau. Lệnh hỏi token hai lần tại prompt ẩn; không truyền token
qua argument:

```bash
admin github-token-set --project '<project-id>' --ref github-read
```

Cấp quyền cho profile đã tạo ở phần trên. Cần đủ quyền đọc, đẩy nhánh và mở pull
request:

```bash
admin profile-grant --project '<project-id>' --ref github-read --read --push --open-pr
```

Trong console, vào workspace Repositories, chọn project, chọn profile
`github-read`, nhập URL repository GitHub và nhánh gốc nếu không phải `main`.
Chỉ dùng URL `https://github.com/<owner>/<repo>`; dạng `.git` cũng được nhận.
Không dùng URL có query, fragment hoặc thông tin đăng nhập. Bấm kiểm tra quyền,
đăng ký repository, rồi chờ trạng thái clone là sẵn sàng trước khi chạy yêu cầu.

Khi thay token hoặc ngừng dùng GitHub, xóa token trên máy bằng lệnh này. Xóa token
sẽ khiến các lần bàn giao tiếp theo dừng vì thiếu quyền, nên chỉ làm sau khi đã
dừng việc giao hàng hoặc ngay trước khi đặt token mới:

```bash
admin github-token-remove --project '<project-id>' --ref github-read
```

Các lý do dừng hiển thị trên thẻ bàn giao có nghĩa như sau:

| Lý do | Nghĩa và cách xử lý |
| --- | --- |
| `auth` | Token thiếu quyền hoặc hết hạn. Kiểm tra quyền rồi đặt lại bằng lệnh quản trị. |
| `stale_revision` | Bằng chứng, commit hoặc nhánh gốc không còn khớp với bản đã kiểm. Hủy request rồi tạo request mới. Riêng nhánh gốc có commit mới ngay trước khi đẩy thì request không dừng ở đây: nó tự theo nhánh gốc mới, xem mục merge bên dưới. |
| `reconciliation_required` | Có người khác đã đổi nhánh hoặc đóng pull request. Xem trên GitHub rồi thử lại. |
| `timeout` | Worker sẽ thử lại. |
| `security_blocked` | Xem phát hiện bảo mật, sửa rồi thử lại. Nếu thiếu scanner, cài lại đúng phiên bản và đường dẫn ở trên. |
| `environment_missing` | Sandbox thiếu công cụ. Cài công cụ còn thiếu vào image sandbox rồi thử lại. Nếu suite không tồn tại, sửa suite về một tên trong `config/scripts.yaml`. |
| `artifact_invalid` | Bằng chứng bàn giao thiếu hoặc không đọc được. Chạy lại các bước kiểm cuối. |

Nếu thấy `scanner_missing`, worker chưa thấy binary Gitleaks hoặc virtual
environment Semgrep. Kiểm tra đường dẫn tuyệt đối, quyền đọc của
`aegisflow-worker` và khởi động lại worker. Nếu thấy `suite_unknown`, suite đó
không có trong `config/scripts.yaml`; chọn một suite đang có trong file đó.

Giới hạn hiện tại: chỉ có các suite trong `config/scripts.yaml` (`pytest`,
`node-test` và `vitest`). Sandbox không có mạng, nên dự án cần cài dependency
trước khi chạy test thì chưa kiểm được. Lint, typecheck và build chưa được chạy.

### Merge pull request đã duyệt

Merge tắt mặc định. Trước khi bật, diễn tập khôi phục một lần rồi ghi nhận bằng lệnh
`restore-rehearsed` ở [mục backup](#7-backup-restore-và-retention). Database chưa có
bản ghi khôi phục nào thì cửa pull request vẫn khóa.

API và worker đều đọc `YUCREW_MERGE`, và cả hai từ chối khởi động nếu
`YUCREW_MERGE=on` mà `YUCREW_GITHUB` khác `real`. Vì vậy cả `api.env` lẫn
`worker.env` phải có đủ hai dòng dưới, mỗi biến một lần:

```ini
YUCREW_GITHUB=real
YUCREW_MERGE=on
```

Với bản systemd, đây là cấu hình khởi đầu. Sau khi dịch vụ đã chạy, đổi GitHub và
Merge trong Cài đặt trên trang; API áp dụng ngay, worker tự khởi động lại sau khi
stage đang chạy xong. Muốn tắt, đặt Merge thành tắt trong Cài đặt.

Trên GitHub, bảo vệ nhánh đích phải có các điều kiện sau:

- Với rule kiểu cũ: có required status checks, bật yêu cầu nhánh phải cập nhật
  với base trước khi merge, và bật `enforce_admins` để token này không vượt được
  bảo vệ.
- Với ruleset: có required status checks, bật yêu cầu nhánh phải cập nhật với
  base, và danh sách được vượt (bypass list) không có tài khoản sở hữu token này.
  GitHub khi đó trả `current_user_can_bypass` là `never`.
- Nếu có cả hai kiểu, các check bắt buộc được gộp lại. Merge queue không được
  hỗ trợ; khi có merge queue, pull request sẽ dừng.

Token cần thêm quyền đọc `Administration`, `Checks` và `Commit statuses`, ngoài
quyền đọc, đẩy nhánh và mở pull request đã nêu ở trên. YuCrew không thử vượt
bảo vệ nhánh.

Sau khi chủ sở hữu duyệt, một vòng riêng của worker đọc lại PR, quyền, nhánh,
bảo vệ và kết quả check ngay trước khi gọi GitHub. Worker chuyển PR nháp sang
sẵn sàng nếu cần, rồi gọi **squash merge** với đúng `head` đã được duyệt. SHA
được ghi nhận là SHA của commit squash GitHub trả về.

Nếu nhánh đích đổi, worker đánh giá lại phạm vi đã duyệt. Không chồng lấn và
patch vẫn áp dụng được thì giữ bản duyệt plan và chạy lại các kiểm tra cuối; nếu có
chồng lấn, patch không áp dụng được hoặc refactor có giao diện thì lập plan mới.
Pull request luôn phải duyệt lại. Nếu lịch sử không còn hợp lệ thì dừng với
`stale_revision`. Request đang chờ bước này hiện câu: “Nhánh đích vừa thay đổi. Đang
kiểm xem plan đã duyệt còn dùng được không, rồi mới chạy các bước kiểm cuối.”

Nhánh đích đổi ngay giữa các bước kiểm cuối và lần đẩy cũng đi đường này: chưa có gì
được đẩy, request quay về đầu các bước kiểm cuối, chờ worker đánh giá (thường trong một
phút) rồi tự chạy tiếp. Bạn không phải làm gì, và lần này không tính vào số lượt thử lại;
các bước kiểm cuối chạy lại nên có tốn thêm token. Request đang tạm dừng thì chờ như vậy
sau khi bạn bấm chạy tiếp. Nếu nhánh đích quay về commit cũ, các bước kiểm cuối chạy lại
trên commit đó.

Các mã thường gặp:

| Mã | Nghĩa | Cách xử lý |
| --- | --- | --- |
| `merge_off` | Merge đang tắt. | Bật như trên, nếu bạn muốn hệ thống merge. |
| `restore_not_rehearsed` | Chưa có lần khôi phục nào được ghi nhận. | Diễn tập khôi phục rồi chạy `restore-rehearsed`. |
| `merge_protection_required` | Bảo vệ nhánh hoặc check bắt buộc chưa đạt. | Xem lý do cụ thể ở pull request; các mã bên dưới nói từng trường hợp. |
| `check_missing`, `check_pending`, `check_failed` | Check bắt buộc chưa có, đang chạy hoặc đỏ. | Chờ hoặc sửa check trên GitHub; worker tự đọc lại. |
| `merge_failed` | GitHub từ chối merge. | Xem điều kiện bảo vệ và các check trên GitHub; sửa nguyên nhân rồi để worker kiểm tra lại. |
| `protection_missing` | Nhánh đích chưa có required protection. | Tạo rule hoặc ruleset theo các điều kiện ở trên. |
| `protection_unreadable` | Token không đọc được bảo vệ nhánh. | Cấp quyền đọc `Administration`, rồi kiểm tra lại token. |
| `protection_bypassable` | Token có thể vượt bảo vệ. | Bật `enforce_admins` hoặc bỏ tài khoản của token khỏi bypass list của ruleset. |
| `branch_not_strict` | Nhánh đích không yêu cầu cập nhật theo base. | Bật yêu cầu “up to date before merging”. |
| `merge_queue_unsupported` | Repository có merge queue. | Tắt merge queue cho nhánh này; YuCrew chưa hỗ trợ hàng đợi. |
| `unknown_outcome` | Chưa biết GitHub đã merge hay chưa. | Không thao tác tay; xem mục Recovery rồi chờ worker đối soát. |
| `pull_closed` | Pull request đã đóng. | Không duyệt đồng thời; mở một request mới nếu vẫn cần thay đổi. |
| `pull_merged` | Pull request đã merge trước đó. | Kiểm tra commit và trạng thái được ghi nhận; không merge lần nữa. |
| `stale_revision` | Lịch sử nhánh gốc bị viết lại, hoặc bằng chứng không còn khớp commit. Nhánh gốc chỉ có thêm commit mới thì không ra mã này. | Hủy request rồi tạo request mới. |

`head_changed`, `base_branch_changed`, `repository_changed` và
`pull_changed` cũng có thể xuất hiện khi nhánh hay repository của PR đổi. Kiểm tra PR trên GitHub
trước khi quyết định bước tiếp theo.

#### Recovery khi kết quả merge chưa rõ

`unknown_outcome` giữ ý định merge ở trạng thái chưa đối soát. Vì vậy merge tiếp
theo của cùng project bị chặn. Vòng merge sẽ hỏi lại PR trên GitHub; nếu PR đã
merge với đúng head đã duyệt và có merge commit, worker nhận biên nhận đó. Nếu
chưa rõ, trạng thái vẫn là `unknown`.

Chủ sở hữu cần kiểm tra trên GitHub: PR còn mở hay đã merge, head và base có đúng
biên nhận không, và SHA của merge commit là gì. Không merge bằng tay trong lúc
đang có approval chờ đối soát. Merge ngoài hệ thống chỉ được ghi là `source:
external`; nó không tạo approval. Nếu cây sau merge không khớp cây đã kiểm,
trạng thái là `external_unverified`.

Nếu phải restore một bundle cũ sau khi đã merge, trước hết kiểm tra PR và commit
merge trên GitHub, rồi đối soát trạng thái trước khi cho dịch vụ chạy lại. Đừng
coi bundle cũ là bằng chứng rằng PR chưa merge. Restore rehearsal vẫn phải hoàn
tất trước khi bật merge; lệnh `restore-rehearsed` ghi `backup.rehearsed` vào
database đang chạy.

### Khi màn CLI & Accounts báo khóa

| Lý do | Nghĩa | Cách xử lý |
| --- | --- | --- |
| `service_paused` | Dịch vụ đang dừng, thường là sau restore | `admin service-resume` |
| `not_supported` | YuCrew chưa chạy được CLI này | Chờ bản hỗ trợ |
| `not_certified` | Chưa có báo cáo chứng nhận | Làm mục Chứng nhận |
| `not_enabled` | Đã chứng nhận, chưa bật | `admin runtime-enable ...` |
| `disabled` | Bạn đã tắt | `admin runtime-enable ...` |
| `probe_stale` | Worker lâu chưa kiểm tra lại | Xem `systemctl status aegisflow-worker` |
| `not_configured` | Thiếu `YUCREW_CLAUDE_PATH` | Đặt trong `worker.env`, khởi động lại worker |
| `not_found` | Không có file ở đường dẫn đó | Cài lại hoặc sửa đường dẫn |
| `binary_unsafe` | Tài khoản khác sửa được file | Trả về `root:root`, mode `0755` |
| `binary_changed`, `version_changed` | File đã khác bản được chứng nhận | Chứng nhận lại |
| `version_failed` | CLI không trả lời phiên bản | Chạy lại lệnh `--version` ở trên |

Mỗi lần cập nhật CLI **hoặc thay đổi danh sách công cụ/quyền sandbox** đều phải
chứng nhận lại rồi bật lại. K07 thêm tool broker và skill mount, vì vậy bản
chứng nhận cũ không đủ.

### Ổ đĩa, dọn dẹp và bản xem thử

- Ổ còn dưới 20 GB thì worker ngừng nhận bước mới, vẫn dọn dẹp. Trần 20 GB của mỗi
  sandbox là phép đo định kỳ, không phải chặn ở kernel.
- Container, mạng, volume và thư mục của một yêu cầu được dọn sau khi yêu cầu kết
  thúc 24 giờ, trừ khi còn lượt chưa dừng hẳn hoặc token chưa đối soát.
- Bản xem thử dùng địa chỉ `https://pv-<mã>.localhost:8444`. Proxy đã giữ cổng này,
  nhưng phiên bản này chưa có bước nào mở bản xem thử.

## 7. Backup, restore và retention

Dữ liệu bản đồ mã không nằm trong backup. Sau khi khôi phục, bản đồ của repository
đang bật trở lại hàng chờ để worker dựng lại; repository tắt chỉ xếp lại khi bật.
Retention giữ bản đồ của base hiện tại, ba commit gần nhất đã thấy trên nhánh
chính và các commit thuộc yêu cầu chưa kết thúc. Bản đồ khác được dọn cùng hàng
trạng thái; hàng đang chờ hoặc đang dựng được giữ để worker xử lý. Lượt dọn bỏ
qua khi có bản đồ đang được dựng hoặc tra cứu. Khi lưu
trữ hoặc xóa repository, worker dọn các tệp còn lại sau khi chúng hết được dùng.

Backup bỏ dữ liệu hộp nhận, bản nháp, phiên đăng nhập và ý định Save; sau restore,
mọi tài khoản chưa thu hồi phải đăng nhập hoặc nhập key và Check lại trên máy này.
Nếu mất khóa hộp nhận hoặc gặp `account_box_unavailable box_invalid` khi chuyển máy,
dừng worker rồi chạy `python -m aegisflow.admin.cli account-reset-box` bằng user worker;
lệnh kết thúc dữ liệu tạm cũ, dọn file Save dở và công bố khóa của máy này trước khi khởi động lại worker.

Backup chạy bằng unit với user worker; kiểm tra bundle bằng worker và journal:

```bash
systemctl start aegisflow-backup.service
journalctl -u aegisflow-backup.service --no-pager
runuser -u aegisflow-worker -- /opt/aegisflow/backend/.venv/bin/python -m aegisflow.admin.cli verify-backup '<bundle-directory>'
```

Bundle không chứa key file và verify phải trả JSON có `"ok":true`. Diễn tập mỗi tháng và trước khi bật merge. Nếu khôi phục bundle cũ sau khi nâng cấp, trước tiên checkout và cài phiên bản khớp với bundle.

`runuser` giữ biến môi trường của shell root, nên mật khẩu không nằm trong tham số
lệnh, nơi mọi tài khoản trên máy đọc được.

Khối diễn tập tạo database phụ, restore và resume đều chạy CLI bằng worker.
Compose cần biến host vì `compose.yaml` nội suy `YUCREW_DB_PASSWORD_FILE`;
`docker compose config` kiểm tra trước dạng lệnh đó. Kết thúc thì xóa database
phụ và thư mục diễn tập:

```bash
(
set -e
export YUCREW_DB_PASSWORD_FILE=/etc/aegisflow/db-password
docker compose -f /opt/aegisflow/deploy/compose.yaml config >/dev/null
docker compose -f /opt/aegisflow/deploy/compose.yaml exec -T db createdb -U aegisflow aegisflow_restore_rehearsal
install -d -o aegisflow-worker -g aegisflow -m 0700 /var/lib/aegisflow/restore-rehearsal
db_password="$(< /etc/aegisflow/db-password)"
export YUCREW_RESTORE_DATABASE_URL="postgresql+psycopg://aegisflow:${db_password}@127.0.0.1:5435/aegisflow_restore_rehearsal"
runuser -u aegisflow-worker -- /opt/aegisflow/backend/.venv/bin/python -m aegisflow.admin.cli restore '<bundle-directory>' --data-dir /var/lib/aegisflow/restore-rehearsal
(
export YUCREW_DATABASE_URL="$YUCREW_RESTORE_DATABASE_URL" YUCREW_DATA_DIR=/var/lib/aegisflow/restore-rehearsal YUCREW_KEY_FILE=/etc/aegisflow/key
runuser -u aegisflow-worker -- /opt/aegisflow/backend/.venv/bin/python -m aegisflow.admin.cli service-resume
)
url_file=/var/lib/aegisflow/restore-rehearsal/restore-url
install -o aegisflow-worker -g aegisflow -m 0600 /dev/null "$url_file"
printf '%s\n' "$YUCREW_RESTORE_DATABASE_URL" > "$url_file"
export YUCREW_DATABASE_URL="postgresql+psycopg://aegisflow:${db_password}@127.0.0.1:5435/aegisflow" YUCREW_DATA_DIR=/var/lib/aegisflow/artifacts
runuser -u aegisflow-worker -- /opt/aegisflow/backend/.venv/bin/python -m aegisflow.admin.cli restore-rehearsed --database-url-file "$url_file"
unset db_password YUCREW_RESTORE_DATABASE_URL YUCREW_DATABASE_URL
docker compose -f /opt/aegisflow/deploy/compose.yaml exec -T db dropdb -U aegisflow aegisflow_restore_rehearsal
rm -rf /var/lib/aegisflow/restore-rehearsal
)
```

Lệnh `restore-rehearsed` trong khối trên chạy khi database phụ còn đó. Nó so máy
chủ, tên database và phiên bản migration, rồi ghi `backup.rehearsed` vào database
đang chạy. Chưa có bản ghi này thì chức năng merge vẫn tắt. File URL phải thuộc
worker và chỉ worker đọc được.

Restore thật: đổi tên database và thư mục cũ để giữ khả năng quay lại, tạo
database và thư mục rỗng, restore, sửa quyền artifact, resume rồi khởi động
dịch vụ:

```bash
(
set -e
systemctl stop aegisflow-backup.timer aegisflow-retention.timer aegisflow-proxy.service aegisflow-worker.service aegisflow-web.service aegisflow-api.service
stamp="$(date -u +%Y%m%dT%H%M%SZ)"
export YUCREW_DB_PASSWORD_FILE=/etc/aegisflow/db-password
docker compose -f /opt/aegisflow/deploy/compose.yaml exec -T db psql -U aegisflow -d postgres -c "ALTER DATABASE aegisflow RENAME TO aegisflow_old_${stamp}"
mv /var/lib/aegisflow/artifacts /var/lib/aegisflow/artifacts_old_${stamp}
install -d -o aegisflow-worker -g aegisflow -m 0700 /var/lib/aegisflow/artifacts
docker compose -f /opt/aegisflow/deploy/compose.yaml exec -T db createdb -U aegisflow aegisflow
db_password="$(< /etc/aegisflow/db-password)"
export YUCREW_RESTORE_DATABASE_URL="postgresql+psycopg://aegisflow:${db_password}@127.0.0.1:5435/aegisflow"
runuser -u aegisflow-worker -- /opt/aegisflow/backend/.venv/bin/python -m aegisflow.admin.cli restore '<bundle-directory>' --data-dir /var/lib/aegisflow/artifacts
find /var/lib/aegisflow/artifacts -type d -exec chown aegisflow-worker:aegisflow {} + -exec chmod 2750 {} +
find /var/lib/aegisflow/artifacts -type f -exec chown aegisflow-worker:aegisflow {} + -exec chmod 0440 {} +
export YUCREW_DATABASE_URL="$YUCREW_RESTORE_DATABASE_URL" YUCREW_DATA_DIR=/var/lib/aegisflow/artifacts YUCREW_KEY_FILE=/etc/aegisflow/key
runuser -u aegisflow-worker -- /opt/aegisflow/backend/.venv/bin/python -m aegisflow.admin.cli service-resume
unset db_password YUCREW_RESTORE_DATABASE_URL YUCREW_DATABASE_URL
systemctl start aegisflow-api.service aegisflow-web.service aegisflow-worker.service aegisflow-proxy.service aegisflow-backup.timer aegisflow-retention.timer
systemctl --no-pager --full status aegisflow-api.service aegisflow-web.service aegisflow-worker.service aegisflow-proxy.service
)
```

Nếu restore bị gián đoạn, giữ dịch vụ dừng, drop database mới, làm rỗng thư mục đích rồi chạy lại từ bước tạo database và restore; không đổi tên hoặc ghi đè bản cũ lần nữa. Database giữ chế độ chỉ đọc đến khi restore hoàn tất.

Kiểm tra thủ công quyền API: lệnh sau phải thất bại.

```bash
runuser -u aegisflow-api -- touch /var/lib/aegisflow/artifacts/x
```

`restore` tạo directory và blob mới với mode `0700` và `0600`; các lệnh trên
đổi directory thành `2750`, group `aegisflow`, và file thành `0440` để API đọc
được artifact. Không xóa bản cũ cho đến khi kiểm tra xong.

Retention chạy tự động lúc 04:15; chạy thủ công bằng:

```bash
systemctl start aegisflow-retention.service
systemctl status --no-pager aegisflow-retention.service
```

## 8. Cập nhật, dừng và gỡ cài đặt

Nâng cấp thư viện stack từ 0019: xem [hướng dẫn nâng cấp thư viện](library-upgrade.md).

### Nâng cấp từ K03 lên K04

Dừng worker trước, đợi tối đa 30 giây để lượt đang chạy dừng, rồi chạy backup
và xác nhận backup thành công. Cài mã mới và dependencies theo các bước cập nhật
bên dưới, chạy migration Alembic `upgrade head` trước khi khởi động lại các dịch vụ.
Hàm `migrate` trong khối dưới thực hiện `alembic upgrade head` trên kết nối đã cấu hình.
Khi worker im lặng quá lâu, console báo worker không phản hồi và các bước mới
sẽ chờ; cảnh báo tự biến mất khi heartbeat trở lại. K04 vẫn chạy stage mô phỏng,
không chạy agent CLI hay Git thật.

Backup trước khi cập nhật. Khối archive chạy trong clone nguồn, không dùng
remote; luôn chạy migration sau khi cài dependencies:

```bash
(
set -e -o pipefail
SRC=/path/to/aegisflow
# Kiểm nguồn trước: các dòng dưới xóa mã đang cài.
git -c safe.directory="$SRC" -C "$SRC" cat-file -e HEAD:deploy/compose.yaml
systemctl stop aegisflow-worker.service
systemctl start aegisflow-backup.service
journalctl -u aegisflow-backup.service --no-pager
systemctl stop aegisflow-backup.timer aegisflow-retention.timer aegisflow-proxy.service aegisflow-worker.service aegisflow-web.service aegisflow-api.service
find /opt/aegisflow -mindepth 1 -maxdepth 1 ! -name .python ! -name .uv-cache ! -name backend -exec rm -rf -- {} +
find /opt/aegisflow/backend -mindepth 1 -maxdepth 1 ! -name .venv -exec rm -rf -- {} +
git -c safe.directory="$SRC" -C "$SRC" archive HEAD | tar -x -C /opt/aegisflow
cd /opt/aegisflow
UV_PYTHON_INSTALL_DIR=/opt/aegisflow/.python UV_CACHE_DIR=/opt/aegisflow/.uv-cache uv sync --project backend --locked
npm --prefix web ci
npm --prefix web run build
install -o root -g root -m 0644 /opt/aegisflow/deploy/systemd/*.service /etc/systemd/system/
install -o root -g root -m 0644 /opt/aegisflow/deploy/systemd/*.timer /etc/systemd/system/
systemctl daemon-reload
systemctl start aegisflow-db.service
systemctl is-active --quiet aegisflow-db.service
set -a
. /etc/aegisflow/api.env
set +a
/opt/aegisflow/backend/.venv/bin/python -c 'import os; from aegisflow.db.engine import make_engine; from aegisflow.db.migrate import migrate; e=make_engine(os.environ["YUCREW_DATABASE_URL"]); c=e.connect(); migrate(c); c.commit(); c.close(); e.dispose()'
systemctl start aegisflow-api.service aegisflow-web.service aegisflow-worker.service aegisflow-proxy.service aegisflow-backup.timer aegisflow-retention.timer
)
```

### Nâng cấp từ K05 lên K06

Làm khối cập nhật ở trên; khối đó đã chạy migration và cài lại unit. Unit mới của
worker cần nhóm `docker`, và proxy dùng thêm cổng `8444`. Muốn dùng CLI thật thì làm
tiếp mục Agent CLI; không làm thì mọi thứ chạy như cũ.

### Nâng cấp từ K07 lên K09

Làm khối cập nhật ở trên; khối đó đã chạy migration. Bản này có một migration mới,
`0006_environment`, thêm loại lỗi "môi trường thiếu công cụ".

Bản này thêm các biến worker `YUCREW_GITHUB`, `YUCREW_GITLEAKS_PATH` và
`YUCREW_SEMGREP_VENV` như trong mục vận hành ở trên. Mặc định vẫn là
`YUCREW_GITHUB=simulated`; nếu không đặt `YUCREW_GITHUB=real`, worker không
gọi GitHub thật. Khi `YUCREW_EXECUTION=claude`, thiếu một trong hai đường dẫn
scanner thì bước bảo mật dừng với lý do `security_blocked`. API không cần các biến mới này.

### Nâng cấp từ K09 lên K10

Làm khối cập nhật ở trên; khối đó đã chạy migration. Bản này có migration mới,
`0007_merge`, để chỉ cho phép một merge chưa đối soát trên mỗi project.

Bản này thêm biến `YUCREW_MERGE`. Mặc định là `off`; chỉ đặt `on` sau khi
`YUCREW_GITHUB=real` và đã có bản ghi `backup.rehearsed`. K10 thêm workflow
bugfix, refactor, xử lý nhánh đích đổi và merge squash sau approval. Merge queue
chưa được hỗ trợ. Bản này chưa từng chạy với GitHub thật.

### Dừng và gỡ

```bash
systemctl stop aegisflow-backup.timer aegisflow-retention.timer aegisflow-proxy.service aegisflow-worker.service aegisflow-web.service aegisflow-api.service aegisflow-db.service
systemctl disable aegisflow-backup.timer aegisflow-retention.timer aegisflow-proxy.service aegisflow-worker.service aegisflow-web.service aegisflow-api.service aegisflow-db.service
rm -f /etc/systemd/system/aegisflow-*.service /etc/systemd/system/aegisflow-*.timer
systemctl daemon-reload
```

Chỉ xóa thư mục dữ liệu, backup, cấu hình hoặc volume Docker sau khi đã xác
nhận backup offline; gỡ unit mặc định không hủy dữ liệu.

### Công cụ trình duyệt và cấu hình UI

Worker đọc năm biến `YUCREW_BROWSER_CHROME`, `YUCREW_BROWSER_NODE`,
`YUCREW_BROWSER_PLAYWRIGHT`, `YUCREW_BROWSER_AXE` và `YUCREW_BROWSER_FONTS`.
Bốn biến đầu là đường dẫn tuyệt đối tới công cụ tương ứng; biến font gồm các
đường dẫn tuyệt đối ngăn bằng dấu `:`. Cấu hình đủ cả năm hoặc bỏ trống cả năm;
chuỗi rỗng được coi là chưa đặt.

Cấu hình UI do chủ sở hữu quản lý nằm ở `config/ui/<id>.yaml`, với `<id>` là
`repository_binding.id`, được API trả về trong trường `repositoryId`. Thay đổi
cấu hình UI làm đổi digest cấu hình chung và yêu cầu duyệt lại plan. Xem thêm
[hướng dẫn Browser QA](browser-qa.md) để biết field, baseline và mã lỗi.
