# Tạo project mới từ template

Trang **New project** (`/projects/new`) dựng project từ một template trong repo: xem
trước, đồng ý, tạo repository trên GitHub với một commit seed, nối vào YuCrew rồi mở
request đầu tiên. Mã của project chỉ vào GitHub qua pull request nháp, sau khi bạn duyệt
plan. Toàn bộ đường này mới được kiểm với GitHub giả; chưa chạy với GitHub thật.

## Làm gì và không bao giờ làm gì

- Xem trước cho thấy cây file, sơ đồ phụ thuộc, quyền, lệnh, mạng và plan; không ghi gì,
  không gọi ra ngoài. So được hai lựa chọn (ví dụ P1 với P2).
- Sau khi bạn đồng ý, worker tạo đúng một repository trống và đúng một commit seed
  (`README.md` chứa tên repo). Chủ sở hữu, tên, phạm vi hiển thị, nhánh và lựa chọn
  template đã đồng ý không sửa được nữa.
- YuCrew không tự xóa repository, không đổi cài đặt hay phạm vi hiển thị, không nhận
  một repository trùng tên mà nó không chứng minh được là do mình tạo, không tự merge.
- Mã sinh ra lấy nguyên từ template, không có model nào viết. Model chỉ rà soát. Không
  có script nào của template được chạy khi dựng cây.

## Công tắc

| Biến | Đặt ở đâu | Mặc định | Ý nghĩa |
| --- | --- | --- | --- |
| `YUCREW_BOOTSTRAP` | Giá trị mặc định lúc cài; đổi trong Cài đặt | `off` | `off`: vẫn xem trước được, không nhận đồng ý, worker không gọi GitHub |
| `YUCREW_DEPENDENCIES` | Giá trị mặc định lúc cài; đổi trong Cài đặt | `off` | `on`: sandbox kiểm tra được cài gói npm theo lockfile; template cần vitest nên phải bật |
| `YUCREW_GITHUB` | Giá trị mặc định lúc cài; đổi trong Cài đặt | `simulated` | Phải là `real`: việc tạo repo, clone và PR chỉ chạy ở chế độ này |
| `YUCREW_EXECUTION` | Giá trị mặc định lúc cài; đổi trong Cài đặt | `simulated` | Phải là `claude` để sinh mã, kiểm tra, quét và rà soát chạy thật |

Trước đó cần xong phần Claude, gitleaks, Semgrep và Docker trong
[first-run.md](first-run.md). Đổi các chế độ trên trang Cài đặt; API dùng giá trị mới
ngay, worker khởi động lại sau khi các stage đang chạy kết thúc. Tắt `YUCREW_BOOTSTRAP`
giữa chừng làm worker ngừng gọi GitHub; ý định giữ nguyên và chạy
tiếp khi bật lại.

## Token

Các lệnh dùng hàm `admin` trong [first-run.md](first-run.md). Token được hỏi ẩn, hai lần;
chỉ nhận token bắt đầu bằng `github_pat_` hoặc `ghs_`. Không đưa token vào dòng lệnh.

**Token tạo repository** (một cho cả máy):

```bash
admin github-bootstrap-token-set
```

Cần tạo được repository và có quyền **Administration: write**; bước tạo seed còn ghi một
file, nên cần **Contents: write**. Với fine-grained token, phạm vi phải gồm cả repository
chưa tồn tại. Đây là quyền rộng hơn nhiều so với token của từng project. Không có lệnh
gỡ token này: tạo xong thì thu hồi nó trên GitHub và xóa file
`/var/lib/aegisflow/artifacts/github/bootstrap/token`.

**Token của project** (đặt ở bước 4): chỉ repository đó, **Contents** đọc/ghi và
**Pull requests** đọc/ghi. Nhập token này trên trang ở bước 4; token tạo kho vẫn
chỉ nhận ở terminal trong phạm vi này.

## Các bước

1. **Xem trước** trên trang New project: chọn profile, điền tên project, tên gói, tích
   hợp (P2) hoặc domain (P3).
2. **Đồng ý:** nhập chủ sở hữu, tên repo, phạm vi, nhánh, bấm **Check**, đánh dấu xác nhận
   rồi **Create repository**. Nhánh phải trùng nhánh mặc định mà GitHub đặt cho repo mới
   của tài khoản đó (thường là `main`).
3. Worker tạo repository rồi seed. Đợi trạng thái **Done**, bấm **Create the project**.
   Trang chuyển sang bước nối repository.
4. Ngay bước **Connection** trên trang, nhập tên hồ sơ (ví dụ `default`) và token GitHub
   vào ô mật khẩu. Bấm liên kết tạo token, chỉ chọn repository vừa tạo; đặt **Contents**
   và **Pull requests** thành **Read and write**. Giữ ba quyền mặc định rồi bấm
   **Kiểm tra và lưu**. Đợi thông báo kiểm xong; ở chế độ mô phỏng trang ghi rõ không
   gọi GitHub. Token không hiện lại, trường được xóa cả khi lỗi. Thay hoặc xóa token
   ở trang chi tiết repository; xóa cần xác nhận và bị chặn khi đang push.

   Cách thứ hai ở terminal:

   ```bash
   admin profile-grant --project '<project-id>' --ref default --read --push --open-pr
   admin github-token-set --project '<project-id>' --ref default
   ```

5. Trên trang, bấm **Check again**, chọn profile, **Connect the repository**. Worker kiểm
   quyền; xong thì bấm **Clone the repository**.
6. **Open the first request**. Nút chỉ chạy khi nhánh chính còn đúng là commit seed.
7. Mở request, đọc plan (ghi template, version, profile, digest bản đã đồng ý và từng
   file), rồi duyệt. Worker sinh mã theo từng task, chạy vitest, quét, rà soát và mở pull
   request nháp. Xem và merge là việc của bạn.

## Khi bị từ chối

| Mã | Nghĩa | Làm gì |
| --- | --- | --- |
| `bootstrap_off` | Chức năng tạo repo đang tắt | Bật Bootstrap trong Cài đặt |
| `consent_changed` | Nội dung khác bản vừa kiểm | Xem trước và **Check** lại |
| `target_taken` | Đã có ý định còn sống cho đúng owner/tên | Theo dõi ý định đó hoặc đổi tên |
| `template_not_found`, `template_withdrawn` | Version không còn dùng được | Chọn version đang được mời |
| `invalid_option`, `profile_invalid`, `domains_required` | Lựa chọn không hợp lệ; P3 cần ít nhất một domain | Sửa biểu mẫu |
| `bootstrap_not_done` | Repo chưa tạo xong | Đợi **Done** |
| `already_linked` | Ý định đã có project | Tải lại trang |
| `not_bootstrapped` | Project không tạo từ đường này | Dùng cách nối repository thường |
| `profile_unavailable`, `read_required` | Thiếu profile hoặc quyền đọc | Nhập token và chọn quyền ở bước 4 (hoặc dùng `profile-grant`) |
| `repository_not_ready` | Chưa kiểm quyền hoặc clone xong | Làm xong bước 5 |
| `base_moved` | Nhánh chính không còn là seed | Xem giới hạn bên dưới |
| `already_started` | Request đầu tiên đã mở | Vào request đó |

Request có thể dừng ở trạng thái chặn với các mã sau:

| Mã | Làm gì |
| --- | --- |
| `dependencies_disabled` | Bật Dependencies trong Cài đặt, rồi bấm **Retry** ở task bị lỗi |
| `lockfile_missing`, `lockfile_unsupported`, `dependencies_failed`, `dependencies_too_large` | Cây không cài được gói; xem lockfile, kết nối tới registry và dung lượng, rồi **Retry** |
| `template_changed` | Template đã đổi hoặc bị thu hồi sau khi bạn đồng ý; không sinh gì. Trả lại đúng version cũ |
| `base_moved` | Có commit khác trên nhánh chính |
| `test_fail`, `security_blocked`, `review_changes` | Sinh lại sẽ ra đúng mã cũ: đây là lỗi của template, sửa ở version mới |

## Khi dừng giữa chừng

Worker ghi ý định trước mỗi lần gọi GitHub. Mất phản hồi hay worker chết thì nó chỉ đọc
để đối soát, không gửi tạo lần hai. Bị giới hạn tốc độ thì tự đợi rồi thử lại.
`credential_missing` không phải dừng hẳn: lưu token là worker chạy tiếp.

Các mã sau đưa ý định về **Stopped**, không chạy lại được:

| Mã | Kiểm tra |
| --- | --- |
| `create_lost`, `seed_lost` | Ba lần đối soát không thấy repo hoặc seed |
| `name_conflict`, `seed_conflict` | Tên đã có repo khác, hoặc nhánh đã có nội dung khác |
| `repository_changed`, `branch_mismatch` | Repo đổi danh tính/phạm vi, hoặc nhánh mặc định khác |
| `auth_failed`, `target_refused` | Token sai, thiếu quyền, hoặc chủ sở hữu không hợp lệ |
| `consent_changed` | Bản ghi đã đồng ý không còn khớp seed |

Mở GitHub xem còn lại gì. Ý định mới được dùng lại owner/tên đó, nhưng repository do lần
trước để lại sẽ bị coi là `name_conflict`: tự bạn xóa nó trên GitHub, hoặc chọn tên khác.

## Thêm hoặc thu hồi version template

- **Thêm:** tạo thư mục `config/templates/next-web/<version>/` gồm `template.yaml`
  (`status: approved`) và `files/`. Không sửa version đã phát hành: thêm khóa digest của
  version mới vào `backend/tests/bootstrap/test_next_web.py` rồi chạy
  `backend/tests/bootstrap`. Khởi động lại API.
- **Thu hồi:** đổi `status: withdrawn`, giữ nguyên thư mục. Không xem trước hay tạo mới
  bằng version đó được; project cũ không đổi và vẫn nâng version được. Project đã tạo
  repo nhưng chưa sinh xong mã từ version đó sẽ bị chặn `template_changed`.

## Nâng version của một project (so ba phía)

Chưa có nút hay lệnh quản trị cho việc này. Có thể xem trước kế hoạch nâng bằng hàm trong
`aegisflow.bootstrap.upgrade`, trên một bản clone của project; chạy từ gốc repo YuCrew:

```bash
UV_CACHE_DIR=.uv-cache uv run --project backend python - '<thư mục clone>' '<commit sha>' '1.0.1' <<'PY'
import sys
from pathlib import Path

from aegisflow.bootstrap.templates import load_templates
from aegisflow.bootstrap.upgrade import SourceTreeAdapter, plan_upgrade
from aegisflow.context.source_tree import SourceTree

clone, sha, version = sys.argv[1:]
source = SourceTreeAdapter(SourceTree(Path(clone), sha))
for file in plan_upgrade(load_templates(Path.cwd()), source, to_version=version).files:
    if file.action != "unchanged":
        print(file.action, file.path)
PY
```

Mỗi file so bản template cũ, bản mới và bản trong project: chưa sửa thì `update`, `add`
hoặc `remove`; bạn đã sửa mà template không đổi thì `keep`; đã giống bản mới thì `same`;
cả hai cùng đổi thì `conflict` và không bao giờ bị ghi đè. Project được nhận ra nhờ
`.aegisflow/template.json`. Áp thay đổi hiện phải làm tay, qua một request bình thường.

## Giới hạn

- Workflow này không kiểm giao diện trên trình duyệt. Lint, kiểm kiểu và build cũng không
  chạy trong request đầu tiên.
- Request đầu tiên chỉ mở được một lần cho mỗi project: hủy rồi thì không mở lại được.
- Nhánh chính phải còn đúng là commit seed. Ai đã đẩy thêm commit thì không sinh mã nữa.
- Chỉ có một stack (Next.js + TypeScript).

Verify tự chọn `typecheck` khi có `tsconfig.json`, `lint` khi có `eslint.config.*`, và `build` khi khai báo Next.js; chỉ dùng lệnh tin cậy trong `config/scripts.yaml`, không gọi script của project. Task chạy typecheck và lint; request chạy thêm build, trừ request có UI đã được browser QA build. Thiếu công cụ thì ghi `skipped: tool_not_installed`; lỗi đã có ở base (điểm bắt đầu task đối với task) được ghi `baseline_failed` và không chặn. Các lệnh này không phải suite JUnit; chúng chạy không mạng trên bản sao trong `/build`, với workspace và gói chỉ đọc. Timeout hoặc hết bộ nhớ được báo là lỗi môi trường.
