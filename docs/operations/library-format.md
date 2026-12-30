# Định dạng thư viện

Các dữ liệu dưới đây đều là **ví dụ tự tạo**, không phải bằng chứng chạy hay phê duyệt. `stack.yaml` dùng cú pháp JSON hợp lệ. Metadata rule là đối tượng JSON trong Markdown; thân rule cần ví dụ sai/đúng, cách kiểm và ngoại lệ. Không override an toàn.

## File nào chứa gì

| File | Nội dung |
| --- | --- |
| `foundation/rules.md`, `stacks/<id>/rules.md` | Mỗi rule là một tiêu đề `###`, ngay sau đó là một khối mở bằng ```` ```json library-rule ````, rồi phần thân có đủ `Sai:`, `Đúng:`, `Kiểm:`, `Không áp dụng khi:` |
| `stacks/<id>/stack.yaml` | Một đối tượng stack, `id` trùng tên thư mục |
| `stacks/<id>/checks.json` | Một mảng check |
| `stacks/<id>/cases/<nn>.json` | Một case |
| `stacks/<id>/templates/<name>.json` | Một mẫu file |
| `stacks/<id>/review.md`, `syntax.md`, `structure.md` | Văn bản |

Đường dẫn trong một stack tính từ `stacks/<id>/`. Riêng `source.path` chỉ là nhãn trong repo `source.repository`, không được mở.

## Nguồn

Ví dụ hợp lệ (`source`):

```json
{"repository":"example-notes","path":"sources/note.md","url":null,"accessed":null,"anchor":null,"source_digest":"aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa","author":"Ví dụ","license":"Nội bộ","attribution":"Tự viết","scope":"Nội bộ","parent_digest":null}
```

Ví dụ không hợp lệ (`source`):

```json
{"repository":"example-notes","path":"sources/note.md","url":"https://example.com/a","accessed":null,"anchor":null,"source_digest":"aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa","author":"Ví dụ","license":"Nội bộ","attribution":"Tự viết","scope":"Nội bộ","parent_digest":null}
```

Sai vì chỉ được có một trong hai: `path` hoặc `url`. Nguồn web còn phải có `accessed`.

## Verification

Ví dụ hợp lệ (`verification`):

```json
{"harness_digest":null,"check_digest":null,"config_digest":null,"tool_digest":null,"image_digest":null,"framework_version":null,"argv":null,"cwd":null,"expected":null,"before_result":null,"after_result":null,"exception_result":null,"date":null,"receipt_digest":null}
```

Ví dụ không hợp lệ (`verification`):

```json
{"harness_digest":null,"check_digest":null,"config_digest":null,"tool_digest":null,"image_digest":null,"framework_version":null,"argv":null,"cwd":null,"expected":null,"before_result":null,"after_result":null,"exception_result":null,"date":"27/12/2026","receipt_digest":null}
```

Sai vì ngày phải theo dạng `YYYY-MM-DD`.

## Metadata rule

Ví dụ hợp lệ (`rule`):

```json
{"id":"rule-one","version":"1","scope":"code","level":"advisory","key":null,"value":null,"principles":["S"],"sources":[{"repository":"example-notes","path":"sources/note.md","url":null,"accessed":null,"anchor":null,"source_digest":"aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa","author":"Ví dụ","license":"Nội bộ","attribution":"Tự viết","scope":"Nội bộ","parent_digest":null}],"checks":["check-one"]}
```

Ví dụ không hợp lệ (`rule`):

```json
{"id":"rule-one","version":"1","scope":"code","level":"advisory","key":null,"value":null,"principles":["SOLID"],"sources":[{"repository":"example-notes","path":"sources/note.md","url":null,"accessed":null,"anchor":null,"source_digest":"aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa","author":"Ví dụ","license":"Nội bộ","attribution":"Tự viết","scope":"Nội bộ","parent_digest":null}],"checks":["check-one"]}
```

Sai vì nguyên tắc phải nêu đúng chữ: S, O, L, I, D, DRY, KISS hoặc YAGNI.

## Case

Ví dụ hợp lệ (`case`):

```json
{"id":"case-one","content_version":"1","stacks":["stack-one"],"versions":null,"version_independent":true,"kind":"example","principles":["S"],"title":"Giá trị thiếu","symptom":"Thiếu dữ liệu","cause":"Nhầm giá trị","fix":"Dùng null","before":{"example.js":"const value = 0;"},"after":{"example.js":"const value = null;"},"prevention":"Kiểm tra giá trị thiếu","primary_gate":"test","check_ids":["check-one"],"test_template":"test-template.test.mjs","origin":"illustrated","project_id":null,"sources":[{"repository":"example-notes","path":"sources/note.md","url":null,"accessed":null,"anchor":null,"source_digest":"aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa","author":"Ví dụ","license":"Nội bộ","attribution":"Tự viết","scope":"Nội bộ","parent_digest":null}],"rights":"Tự viết cho nội bộ","state":"draft","verification":null}
```

Ví dụ không hợp lệ (`case`):

```json
{"id":"case-one","content_version":"1","stacks":["stack-one"],"versions":null,"version_independent":true,"kind":"example","principles":["S"],"title":"Giá trị thiếu","symptom":"Thiếu dữ liệu","cause":"Nhầm giá trị","fix":"Dùng null","before":{"example.js":"const value = 0;"},"after":{"example.js":"const value = null;"},"prevention":"Kiểm tra giá trị thiếu","primary_gate":"test","check_ids":["check-one"],"test_template":"test-template.test.mjs","origin":"illustrated","project_id":null,"sources":[{"repository":"example-notes","path":"sources/note.md","url":null,"accessed":null,"anchor":null,"source_digest":"aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa","author":"Ví dụ","license":"Nội bộ","attribution":"Tự viết","scope":"Nội bộ","parent_digest":null}],"rights":"Tự viết cho nội bộ","state":"verified","verification":null}
```

Sai vì `verified` mà `verification` là `null`, chưa có receipt.

## Check

Ví dụ hợp lệ (`check`):

```json
{"id":"check-one","rule_ids":["rule-one"],"case_ids":["case-one"],"tool":"node","tool_version":null,"tool_digest":null,"image_digest":null,"config_digest":null,"argv":["node","--test"],"cwd":"samples","timeout_s":30,"memory_mb":128,"scope":"code","baseline_allowed":false,"mode":"advisory","positive":[],"negative":[],"exceptions":[],"receipt":null}
```

Ví dụ không hợp lệ (`check`):

```json
{"id":"check-one","rule_ids":["rule-one"],"case_ids":["case-one"],"tool":"node","tool_version":null,"tool_digest":null,"image_digest":null,"config_digest":null,"argv":["node","--test"],"cwd":"samples","timeout_s":30,"memory_mb":128,"scope":"code","baseline_allowed":false,"mode":"blocking","positive":[],"negative":[],"exceptions":[],"receipt":null}
```

Sai vì check chặn phải có mẫu dương, âm, ngoại lệ và receipt.

## Mẫu file

Ví dụ hợp lệ (`file_template`):

```json
{"id":"template-one","content_version":"1","kind":"test","path_pattern":"tests/example.test.mjs","content":"export const example = null;","placeholders":[],"rule_ids":["rule-one"],"test":"test-template.test.mjs","versions":null,"sources":[{"repository":"example-notes","path":"sources/note.md","url":null,"accessed":null,"anchor":null,"source_digest":"aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa","author":"Ví dụ","license":"Nội bộ","attribution":"Tự viết","scope":"Nội bộ","parent_digest":null}],"rights":"Tự viết cho nội bộ","state":"draft","verification":null}
```

Ví dụ không hợp lệ (`file_template`):

```json
{"id":"template-one","content_version":"1","kind":"test","path_pattern":"tests/example.test.mjs","content":"export const example = null;","placeholders":["Tên"],"rule_ids":["rule-one"],"test":"test-template.test.mjs","versions":null,"sources":[{"repository":"example-notes","path":"sources/note.md","url":null,"accessed":null,"anchor":null,"source_digest":"aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa","author":"Ví dụ","license":"Nội bộ","attribution":"Tự viết","scope":"Nội bộ","parent_digest":null}],"rights":"Tự viết cho nội bộ","state":"draft","verification":null}
```

Sai vì tên chỗ thay chỉ gồm chữ thường, số, gạch dưới, và phải được dùng trong `content` hoặc `path_pattern`.

### File phụ của mẫu test

Mẫu test trong `test_templates` có thể có thư mục phụ cùng tên bỏ đuôi: `test_template.spec.ts` đi với `test_template.app/`. Runner chép cây này vào gốc của mẫu, agent không nhận nó. Mẫu không tự chạy bằng `node --test` (spec của Jest, Playwright) đặt `main.test.mjs` trong thư mục đó: file này gọi công cụ thật và chứng minh spec vừa xanh vừa có thể đỏ.

### Mẫu Next.js chạy cả app

Case hoặc mẫu của `nextjs` có file dưới `app/` thì runner chạy `next build`, `next start` trên 127.0.0.1 rồi mới chạy test. Địa chỉ nằm trong `process.env.AEGIS_BASE_URL`. Check tĩnh trên file `app/` không dựng app.

- Fixture chỉ dành cho test nằm trong `templates/<loại>.app/`; runner chép cây này vào app, đưa các byte vào digest mẫu, và không gửi fixture cho agent. Thư mục phải thuộc mẫu có test `templates/<loại>.test.mjs`; file trùng đường dẫn mẫu hoặc test bị từ chối.
- Cấu hình Next do runner tạo. Mẫu chỉ được đưa `next.options.json` với các khóa `cacheComponents`, `partialPrefetching`, `basePath`, `output`, `distDir`; mang `next.config.*`, `tsconfig.json` hay `package.json` thì bị từ chối.
- `library-expected: <tên test>` cần build xong và server trả lời. `library-expected: next-build/<mã>` cần build hỏng với đúng một mã lỗi của Next (`nextjs.org/docs/messages/<mã>`); `prerender-error` đi kèm mọi lỗi prerender nên không tính. Build hỏng vì lý do khác là `build_failed`, server không trả lời trong 20 giây là `server_failed`; cả hai không bao giờ được nhận.
- Test nạp `playwright-core` hoặc `@playwright/test` thì có Chromium, chạy với `args: ['--no-sandbox']` và không có mạng ngoài. Bản Chromium được ghi trong biên lai.
- Giới hạn: 2 CPU, 2 GiB, ít nhất 120 giây.

## Stack manifest

Ví dụ hợp lệ (`stack`):

```json
{"id":"stack-one","content_version":"1","detector_ids":["detector-one"],"requires":[],"detect_packages":["example"],"scopes":["code"],"supports":{"example":"1.0.0"},"rule_paths":["rules.md"],"review_path":"review.md","checks_path":"checks.json","test_templates":["test-template.test.mjs"],"cases":["case-one"],"source_digests":{"sources/note.md":"aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa"},"sample_profile":"example"}
```

Ví dụ không hợp lệ (`stack`):

```json
{"id":"stack-one","content_version":"1","detector_ids":["detector-one"],"requires":["stack-one"],"detect_packages":["example"],"scopes":["code"],"supports":{"example":"1.0.0"},"rule_paths":["rules.md"],"review_path":"review.md","checks_path":"checks.json","test_templates":["test-template.test.mjs"],"cases":["case-one"],"source_digests":{"sources/note.md":"aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa"},"sample_profile":"example"}
```

Sai vì stack tự phụ thuộc chính nó, tạo thành vòng.

## Release

Ví dụ hợp lệ (`release`):

```json
{"state":"draft","version":"1","digest":"aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa","receipt":null}
```

Ví dụ không hợp lệ (`release`):

```json
{"state":"draft","version":"1","digest":"AAAAaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa","receipt":null}
```

Sai vì digest là 64 ký tự hex thường.

## Duyệt và digest

Nội dung bắt đầu ở `draft`. Chỉ chuyển `verified` khi đã chạy kiểm chứng tương ứng và receipt khớp; check blocking cần đủ mẫu dương, âm, ngoại lệ và receipt. Quyền chưa rõ (`rights: null`) giữ ở draft. Sau khi xét chứng cứ và đúng revision/digest, người có quyền mới duyệt `approved`; khai báo approved không tự kích hoạt bản phục vụ.

Digest dùng SHA-256: từ các file nguồn UTF-8 với dòng LF, loại metadata release chứa digest, file receipt, thư mục receipt/ hoặc receipts/, cache/ hoặc .cache/, output/ hoặc outputs/ ở mọi cấp; từ chối symlink. Sắp đường dẫn POSIX tương đối theo byte UTF-8. Với mỗi file nối đường dẫn, byte NUL, SHA-256 hex thường của byte file, rồi LF; SHA-256 chuỗi bản ghi nối tiếp là digest. Thay một byte nguồn làm đổi hash tương ứng.

`null` biểu thị chưa biết; không dùng chuỗi rỗng hoặc 0 thay thế. Ba trường `syntax_path`, `structure_path`, `file_templates` có thể vắng. `supports` kết hợp mọi điều kiện bằng AND.

## Chứng minh mẫu

Chạy `UV_CACHE_DIR=.uv-cache uv run --project backend python tools/library/sample_runner.py prove [stack] [id] --library library`; dùng `--force` để chạy lại và `--jobs` để giới hạn số mẫu đồng thời. Công cụ ghi receipt theo digest trong `receipts/`, sau đó ghi digest và thông tin tool, image, cấu hình vào mục nguồn; case và mẫu file đạt được chuyển sang `verified`. Proof cũ hết hiệu lực khi nội dung mục, mẫu, runner, tool, image hoặc cấu hình thay đổi. Receipt nằm ngoài digest nội dung thư viện, nhưng digest được ghi vào mục nằm trong digest đó. Đưa receipt vào repository cùng thay đổi mà nó chứng minh. Mẫu test đứng riêng không có chỗ lưu bằng chứng trong định dạng, nên lệnh chạy lại nó mỗi lần khi chọn cả stack và trả mã lỗi nếu nó hỏng.

Mẫu React, Next.js và TypeScript dùng `web/node_modules` của repository. Mẫu NestJS, Vue và mẫu chạy trình duyệt cần thêm
một thư mục ngoài repository gồm `npm/node_modules` và `browsers/chromium_headless_shell-1248`: đặt đường dẫn vào
`YUCREW_SAMPLE_TOOLS`, hoặc nối tới `.library-tools` ở gốc repository (git bỏ qua). Công cụ không tự tải gói nào.

Bằng chứng còn dùng được khi runner, tool, image và cấu hình không đổi; `prove` bỏ qua mục đó. Test
`test_every_proof_in_the_repository_is_still_current` đỏ khi một trong ba phần sau đổi mà chưa chạy lại `prove`.

Ngân sách token đếm chữ của các mục. Prompt thật cộng thêm khung của mỗi khối (dưới 100 token) và danh sách mẫu file
(dưới 400 token), nên một bước dùng gần hết 10.000 token có thể gửi khoảng 11.400.

## Check trên mã project

ESLint (parser TypeScript của Library, gồm TSX) và `node --check` (chỉ `.js`, `.mjs`, `.cjs`)
chạy trên toàn bộ file phù hợp trong thư mục đã xác nhận, ở cả base và head. `tsc`, `vue-tsc`, `psql`
và `node --test` chỉ chứng minh mẫu: báo `sample_only`; suite riêng của project
chịu trách nhiệm kiểm kiểu, framework và database. Hai công cụ đang chạy không có
oracle đồ thị import, nên không chứng minh lỗi vòng import hoặc alias xuyên file.

Đặt `YUCREW_LIBRARY_TOOLS` thành đường dẫn tuyệt đối tới thư mục cài đặt chứa
`node_modules`. Chuẩn bị riêng từ cache offline đã kiểm, theo profile ghim trong
`backend/aegisflow/library/configuration.py`; không cài gói từ project được chấm.
Khi chuẩn bị cài đặt, tạo `<install>/node_modules` rỗng rồi gọi
`copy_tools(Path("<cache>/node_modules"), Path("<install>/node_modules"), PROFILES[profile])`
cho các profile cần dùng; hàm chỉ sao từ cache, không gọi npm hoặc lifecycle.
Đặt biến trên thành `<install>`; cache thiếu gói phải được chủ dự án bổ sung riêng.
Ruff cần một cây riêng cho mỗi profile Python, ở `<install>/python/<profile>`, vì mỗi
profile có mã băm riêng. Tạo ngoại tuyến từ thư mục gốc repo (thay `<install>` bằng
đường dẫn tuyệt đối; thư mục đích phải chưa có):

```bash
UV_CACHE_DIR=.uv-cache PYTHONPATH=tools/library uv run --project backend python -c '
import sys
from pathlib import Path
from python_tools import copy_tools
from aegisflow.library.configuration import PROFILES, tree_digest
for name in ("python", "fastapi"):
    copy_tools(Path("backend/.venv/lib/python3.12/site-packages"), Path(sys.argv[1]) / "python" / name, PROFILES[name], tree_digest)
' "<install>"
```

Ruff kiểm `.py` và `.pyi` trong scope với cấu hình Library, bỏ qua `noqa` và
cấu hình project. Các argv Ruff khác chỉ chạy mẫu. Không cần cây Node cho Ruff.
Runner sao closure dependency theo cùng thuật toán `copy_tools` của mẫu, rồi so
SHA-256 cây tool, cấu hình dùng chung và image với check đã ghim. Thiếu cây/image
báo `tool_missing`; digest/config đổi báo `tool_changed`; không tự tải hay sửa pin.
Cấu hình ESLint theo ID check có một nguồn trong `RULES`; receipt mẫu bao gồm nó.
Không dùng argv/cwd của mẫu để chạy mã project; product dùng harness cố định, cwd
`/workspace`, input chỉ là file nguồn. Không đọc config/plugin/package của project.

Baseline so rule, path (rename theo byte file), digest dòng và hai dòng lân cận,
và số lần xuất hiện. Theo L14, finding cũ chỉ được miễn khi check cho phép baseline, kể cả
khi file chưa bị chạm; check an toàn bắt buộc không được miễn. Báo cáo giữ tối đa 200 finding/check và đếm phần còn lại;
không giữ message có thể trích code. Vượt giới hạn file/byte đóng bằng
`report_invalid`, không chấm một phần. Dừng dùng `timeout` và luôn dọn tài nguyên
mang nhãn của lần chạy.

Mẫu Python dùng profile `python` (pytest 9.2.0, Ruff 0.17.8) hoặc `fastapi`
(thêm FastAPI 0.168.4, Pydantic 2.14.4, httpx 0.29.0, anyio 4.16.0).
Runner chép gói và dependency từ `backend/.venv/lib/python3.12/site-packages`;
`--tools` thay thư mục này, không cài gói khi chạy. Launcher trong RECORD được bỏ qua;
binary Ruff lấy từ `bin/ruff` của cùng môi trường, kiểm phiên bản rồi chép riêng.
Plugin anyio 4.16.0 là dependency của harness cho cả hai profile. Check dùng
`["ruff", "check"]`, cấu hình và bảng mã luật riêng của Library; test dùng pytest,
tắt tự nạp plugin, chỉ nạp `anyio.pytest_plugin`. Không đưa cấu hình pytest/Ruff,
`conftest.py`, `sitecustomize.py`, `usercustomize.py` hoặc file `.pth` vào cây mẫu.
Dòng `# library-expected: test_sample.py::test_named` chỉ được chứng minh khi đúng
ca đó lỗi assertion; lỗi import, collection và timeout không được chấp nhận.
Python chạy trong image, giới hạn và cơ chế nonce hiện có; sửa runner làm biên lai
cũ hết hiệu lực, cần chạy lại chứng minh khi ghép phát hành.

## Mẫu có database

`DATABASE_PROFILES` ánh xạ profile sang loại server: `sqlalchemy`, `prisma`,
`typeorm`, `drizzle` dùng PostgreSQL; `mysql`, `mongodb`, `redis` dùng server tương ứng.
Ruff, tsc và ESLint không khởi động server. Profile SQLAlchemy ghim
SQLAlchemy 2.1.10, Alembic 1.20.1, psycopg và psycopg-binary 3.3.11,
greenlet 3.5.6, anyio 4.16.0 cùng pytest/Ruff của Python. Gói phải có sẵn
trong cây site-packages ngoại tuyến; runner không cài thêm.

Hộp mẫu và PostgreSQL 17 đều dùng `--network none`. Volume có nhãn riêng chỉ
chứa Unix socket, thư mục mode 1777, gắn vào hộp tại `/run/library-db`.
Tiến trình mẫu nhận `DATABASE_URL=postgresql://sample@localhost/aegisflow_test?host=/run/library-db`.
Python tự đổi scheme thành `postgresql+psycopg://` khi dùng SQLAlchemy.
Chỉ tài khoản `sample` được kết nối từ hộp; `postgres` yêu cầu xác thực peer.
`sample` không có SUPERUSER, CREATEDB hoặc CREATEROLE.

Mỗi mẫu, kể cả giữa before/after, được DROP DATABASE WITH (FORCE), xóa thiết lập
role rồi tạo lại `aegisflow_test` với owner `sample`. Một server dùng tuần tự,
không chia sẻ giữa hai lượt runner. Server dùng 512 MB, tối đa 30 kết nối,
`fsync=off`, chờ khởi động tối đa 30 giây ngoài thời gian mẫu. Không lưu log server.
Server chết hoặc mất kết nối luôn làm mẫu thất bại, kể cả mẫu chờ assertion đỏ.

`setup.sql` và `setup/<n>.sql` chạy theo thứ tự tên trước test, với quyền `sample`
và `ON_ERROR_STOP`. Lỗi trả `setup_failed`; dấu gạch chéo ngược bị từ chối.
Cho phép `alembic.ini`, `migrations/env.py`, `migrations/versions/*.py`; test chỉ
được ghi dưới `tmp_path`. Mã mẫu vẫn là dữ liệu không tin cậy.

Receipt của mẫu database gộp digest image hộp và image PostgreSQL vào
`image_digest`, kèm phiên bản server. Cấu hình xác thực, URL và giới hạn server
được ghim trong `config_digest`. Profile không database giữ cách tính digest cũ.
Lỗi thao tác Docker có tên thao tác khi import cây, tra image hoặc cleanup;
không đính kèm stdout/stderr của mẫu.

### Mẫu MySQL, MongoDB và Redis

Cấu hình bất biến ở `tools/library/servers.py` ghim tag image, user, tmpfs,
argv, URL, lệnh chờ sẵn sàng và cách bỏ trạng thái. Image phải có sẵn;
không gọi `docker pull`. Receipt ghim ID image cùng toàn bộ cấu hình server.
Cây gói chỉ đọc là `$YUCREW_SAMPLE_TOOLS/servers/node_modules`:
MySQL dùng mysql2 3.27.0; MongoDB dùng mongodb 7.10.1 và mongoose 9.13.7;
Redis dùng redis 6.4.0, cùng bộ TypeScript chuẩn. Mẫu chạy bằng Node 22,
thư mục nguồn chỉ đọc; Node tự loại kiểu TypeScript.

Cả server và hộp đều không có mạng, root filesystem chỉ đọc, bỏ mọi capability,
bật no-new-privileges và giới hạn 256 tiến trình. Chỉ volume socket có nhãn được
chia sẻ chỉ đọc với hộp tại `/run/library-db`; volume bí mật không gắn vào hộp.
Hộp không được thêm, xóa file hay thay socket để giữ trạng thái giữa các mẫu.
Deadline khởi động 30 giây độc lập với thời gian mẫu. Không ghi log server.

- MySQL 8.4 dùng user `mysql`, 1.024 MB, tmpfs `/var/lib/mysql`,
  `/var/run/mysqld`, `/tmp`; tắt TCP và MySQL X, buffer pool 64 MB,
  tối đa 30 kết nối. Chỉ sẵn sàng khi PID 1 là `mysqld` và root truy vấn được.
  Mật khẩu root ngẫu nhiên nằm trong volume bí mật chỉ đọc, không nằm trong argv
  hay môi trường hộp. `sample@localhost` có mật khẩu rỗng, chỉ được ALL trên
  `aegisflow_test.*`. Trước mỗi lượt, hủy kết nối sample, bỏ database và user,
  tạo lại database utf8mb4 và user. `SET PERSIST`, FILE và database khác bị từ chối.
  URL: `mysql://sample@localhost/aegisflow_test?socketPath=/run/library-db/mysqld.sock`.
  `setup.sql` chạy bằng mysql client với quyền sample, dừng ở lỗi đầu tiên.
  Client dùng binary mode trong batch và tắt local infile để chặn lệnh hệ thống
  dạng dài lẫn tải file từ phía client; dấu gạch chéo ngược cũng bị từ chối.
- MongoDB 8 dùng user `mongodb`, 768 MB, tmpfs `/data/db`, `/data/configdb`,
  `/tmp`; replica set `rs0` một thành viên `127.0.0.1:27017`, đợi primary.
  Không có xác thực nên mỗi lượt có server mới, kể cả giữa before và after;
  dữ liệu trong database khác cũng mất. URL:
  `mongodb://%2Frun%2Flibrary-db%2Fmongodb-27017.sock/aegisflow_test?directConnection=true`.
- Redis 8 bookworm dùng user `redis`, 128 MB, tmpfs `/data`, chỉ Unix socket,
  không lưu RDB/AOF, maxmemory 64 MB và noeviction. Mỗi lượt có server mới,
  loại bỏ cả CONFIG và script. URL: `unix:///run/library-db/redis.sock`.

Cả ba dùng biến `DATABASE_URL`. MongoDB và Redis từ chối `setup.sql` với
`sample_config`. Sau mỗi lượt, runner kiểm tra độc lập trạng thái chạy, OOM và
khả năng ghi server trước khi xét kết quả test. Server chết, không sẵn sàng
hoặc hết tài nguyên trả `database_failed`/`database_not_ready`, kể cả mẫu mong
đợi assertion thất bại; không đưa stdout/stderr server vào receipt.

### Mẫu TypeORM và Drizzle

Mẫu Node của hai profile chạy như mẫu Node thường, thư mục chỉ đọc, database lấy từ `DATABASE_URL`. TypeORM đi qua bộ nạp có decorator và `emitDecoratorMetadata`; Drizzle để Node 22 tự bỏ kiểu nên import phải ghi đuôi `.ts`. Bảng đến từ `setup.sql` hoặc từ migration mà test tự chạy bằng API của ORM.

### Mẫu Prisma

Profile `prisma` dùng Prisma và adapter PostgreSQL 7.10.1, pg 8.23.1 và TypeScript 5.9.3 từ cây công cụ ngoại tuyến. Mẫu Node có `prisma/schema.prisma` được chép vào thư mục ghi được; runner tạo cấu hình cố định và chạy `prisma generate` trước test. Lỗi generate trả `generate_failed`, kể cả khi chờ test thất bại. Mẫu không có schema và các kiểm tra tĩnh chạy theo cách thông thường.

Runner không tự chạy migration. Có thể dùng `setup.sql` hoặc gọi `node_modules/prisma/build/index.js migrate deploy` trong test. Import file TypeScript bằng đuôi `.ts`; Node 22 tự bỏ kiểu. Mẫu có 60 giây và 512 MB; không ghi vào `node_modules` hoặc báo cáo riêng.

## Mẫu Playwright và Jest

Mẫu dùng `node:test` để chạy CLI của Playwright hoặc Jest và kiểm tra kết quả. File spec đặt cạnh mẫu, dùng `*.spec.ts` hoặc với Jest thêm `*.spec.mjs`. Playwright dùng Chromium ngoại tuyến; Jest ESM cần `NODE_OPTIONS=--experimental-vm-modules`.

Tùy chọn `playwright.options.json` chỉ nhận `workers` (1–2), `retries` (0–2), `fullyParallel`; `jest.options.json` chỉ nhận `maxWorkers` (1–2), `restoreMocks`, `resetMocks`. Các tùy chọn boolean phải là boolean. Không cung cấp file cấu hình riêng.

### Mẫu Rust

Profile `rust` dùng image `rust:1.100.1-slim-bookworm` đã có sẵn và bộ crate ngoại tuyến trong `$YUCREW_SAMPLE_TOOLS/rust`. Không tải image hoặc cài công cụ khi chạy. Thư mục `vendor` được gắn chỉ đọc; receipt ghi digest của image, vendor và lock.

File của ca và mẫu dùng `src/**/*.rs`, `tests/*.rs`; thiếu `src/lib.rs` thì runner tạo file khai báo `pub mod` cho từng module trong `src/`, và test gọi crate bằng tên `sample`. Test của thư viện (`cases/01.test.rs`, `templates/error.test.rs`, `test_template.rs`) được đặt vào `tests/`; mẫu của check `rustc` (`samples/*.rs`) thành `src/lib.rs`. Mẫu test đứng riêng lấy phần cần kiểm từ `test_template.app/src/lib.rs`. Runner tạo `Cargo.toml`, `Cargo.lock` và `.cargo/config.toml`; mẫu không được cung cấp các tệp này, `build.rs`, thư mục `.cargo` hoặc `rust-toolchain*`.

`cargo-test` biên dịch với `--offline --frozen --no-run` trước khi chạy tệp test trên một luồng. Lỗi biên dịch không chứng minh assertion thất bại. Assertion phải đỏ với chữ `assertion … failed`, nên `assert!(điều kiện, "lời nhắn")` không được nhận vì Rust chỉ in lời nhắn; dùng `assert_eq!` hoặc bỏ lời nhắn. `rustc` dùng `cargo check` ngoại tuyến và so mã chẩn đoán của tệp mẫu; `null` yêu cầu không có chẩn đoán. Biên dịch có giới hạn 180 giây, thời gian chạy test có giới hạn riêng. Hộp không có mạng và dùng hệ thống tệp gốc chỉ đọc.

Test Rust chạy cùng tiến trình với libtest và có thể thay panic hook hoặc giả đầu ra. Vì vậy kết quả không chứng minh được nguyên nhân khi chính test cố ý gian lận; cần duyệt mã test trước khi dùng receipt.
