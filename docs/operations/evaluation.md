# Đánh giá và phát hành

Tài liệu cho chủ dự án: nhập kết quả ca kiểm và biên nhận, sửa bộ ca, đổi version đang dùng.
Màn **Đánh giá** (`/evaluations`) chỉ đọc, trừ hai lệnh **Kích hoạt** và **Quay lại** của chủ;
người quản lý chỉ xem. Số liệu hiện có: [báo cáo M4](m4-report.md).

## Đọc trước khi kích hoạt

**Khi đã chọn một version, mọi lượt mới chờ cho đến khi có worker nạp đúng version đó chạy.**
Lượt đang chạy giữ version cũ. Không có lệnh bỏ chọn: chỉ kích hoạt version khác hoặc quay lại
version đã từng dùng.

Version là digest của quyền, skill, script, prompt, registry, cấu hình UI, mã
`backend/aegisflow/context/` và tên model. Vì vậy **một lần cập nhật YuCrew bình thường cũng
có thể làm đổi version**, và khi đó lượt mới dừng ở trạng thái xếp hàng cho tới khi bạn kích
hoạt bản mới (màn hình hiện cảnh báo phiên bản đang dùng khác bản đang cài).

API và worker phải có cùng `YUCREW_SKILL_ROOTS`, `YUCREW_CLAUDE_MODEL_*` và
`YUCREW_CODEX_MODEL_*`. Lệch một biến thì version API cho kích hoạt không phải version
worker nạp, và mọi lượt mới sẽ chờ.

**Giới hạn với cách cài trong [first-run.md](first-run.md):** API đọc commit đang chạy bằng Git
trong thư mục mã. Bản chép bằng `git archive` không có `.git`, còn cây có file đã sửa thì coi là
chưa biết commit. Cả hai trường hợp đều báo `current:commit` và **không kích hoạt được**. Muốn
kích hoạt, API phải chạy từ một bản checkout sạch mà tài khoản API đọc được bằng Git. Khi chưa
chọn version nào, worker dùng bản đã cài và không lượt nào phải chờ.

### Cập nhật YuCrew khi đã chọn version

1. Ghi lại commit đang chạy và version đang dùng (tab **Phiên bản**).
2. Trên commit mới, chạy test và chuẩn bị biên nhận (mục [Biên nhận](#biên-nhận)) trước khi dừng
   dịch vụ, để biết bản mới có đủ bằng chứng.
3. Cập nhật theo [first-run.md, mục 8](first-run.md) (backup, chép mã, cài, migration, khởi động).
4. In version vừa cài và so với version đang dùng:
   `python -m aegisflow.evaluation.subject` (cùng biến môi trường với API).
5. Giống nhau: không phải làm gì. Khác nhau: nhập kết quả ca và biên nhận của commit mới, rồi
   kích hoạt bản mới.
6. Chưa đủ bằng chứng mà cần chạy tiếp: cài lại commit cũ. **Quay lại** chỉ chuyển con trỏ, không
   cài lại mã; lượt chỉ chạy khi worker thật sự nạp version được chọn.

## Chạy lệnh nhập

Chạy từ thư mục mã. `YUCREW_DATABASE_URL` và `YUCREW_DATA_DIR` là bắt buộc; trên bản cài,
nạp `/etc/aegisflow/api.env` như lệnh `owner-init`:

```bash
set -a; . /etc/aegisflow/api.env; set +a
PY=backend/.venv/bin/python
$PY -m aegisflow.evaluation.subject                  # version đang cài và các phần của nó
$PY -m aegisflow.evaluation.import_command --contract   # chạy mọi ca hợp đồng và lưu
$PY -m aegisflow.evaluation.import_command --results results.json
$PY -m aegisflow.evaluation.import_command --facts facts.json
$PY -m aegisflow.evaluation.import_command --office export.ndjson --cohort cohort.json
```

Các cờ dùng chung một lần được; `--root <thư mục chứa evals/>` đổi bộ ca; `--office` và
`--cohort` đi cùng nhau. Lệnh ghi tất cả hoặc không ghi gì, in `added=N unchanged=M`. Mã thoát
`0` là xong, `2` là đầu vào bị từ chối. Nhập lại cùng file không thêm hàng.

### File kết quả đã chấm (`--results`)

`{"runs": [...]}`, mỗi phần tử gồm:

| Trường | Nội dung |
| --- | --- |
| `case_id`, `case_version`, `case_digest` | digest lấy từ `evals/index.yaml` |
| `subject` | trường `subject` mà lệnh `evaluation.subject` in ra |
| `evidence_kind` | `contract`, `simulated` hoặc `live` |
| `workflow`, `rubric_version` | ví dụ `feature`, `run-100/1` |
| `run` | `head`, `attempt`, `case_version`, `assertions`, `tokens`, `checks_digest`, `case_set`, `blocking_facts` |
| `evidence` | danh sách `id`, `head`, `attempt`, `case_version` |
| `plan` | `stages`: mỗi stage có `assertions` (`id`, `criterion`, `required`) và `not_applicable` |
| `when` | thời điểm có múi giờ, không ở tương lai |
| `origin` | tùy chọn: `project_id`, `request_id`, `attempt_id` của attempt có thật |

Điểm không khai sẵn mà tính lại. Evidence của head, attempt hoặc version ca khác làm kết luận
thành `blocked` (`stale_head`) dù điểm bao nhiêu. Thiếu token là `null`, không phải 0. Ví dụ đầy
đủ: hàm `scored` trong `backend/tests/evaluation/support.py`.

## Thêm hoặc đổi một ca

Không sửa phiên bản đã phát hành. Chép sang phiên bản mới rồi đăng ký (chạy từ gốc repo):

```bash
cp -r evals/cases/<id>/1 evals/cases/<id>/2      # sửa case.yaml: version: "2", và fixture
cp evals/oracles/<id>/1.yaml evals/oracles/<id>/2.yaml
python -m aegisflow.evaluation.cases --release <id> 2
python -m aegisflow.evaluation.cases --check
```

`--check` in `missing_version`, `unreleased_version`, `unlisted_file`, `changed_version`,
`invalid_version` hoặc `orphan_oracle` kèm `id/version`. Ca `holdout`: API và màn hình chỉ cho
ID, version, loại bằng chứng và kết luận; không đưa đáp án vào prompt hay log.

## Biên nhận

Biên nhận là báo cáo JUnit của một lần chạy thật, kèm commit, CLI, image và nền tảng. Chạy từ
cây **sạch** của commit cần phát hành. Tên test trong `evals/release/matrix.yaml` chỉ khớp khi
pytest chạy với `--rootdir=.`:

```bash
uv run --project backend pytest --rootdir=. <file test> --junitxml=receipts/pytest.xml
(cd web && npx vitest run --reporter=junit --outputFile=../receipts/vitest.xml)
(cd web && PLAYWRIGHT_JUNIT_OUTPUT_NAME=../receipts/playwright.xml \
  npx playwright test --config playwright.api.config.ts --reporter=junit)
```

Bộ pytest cần database test và một số test cần Docker (xem `AGENTS.md`). Sau đó viết
`receipts/facts.json` (đường dẫn `junit` tính từ thư mục của file, không dùng `..`, không là
symlink):

```json
{
  "current": {"profile": "linux", "commit": "<sha đầy đủ>", "image_digest": "<image sandbox>",
              "clis": {"claude": "2.1.332"}},
  "receipts": [{"junit": "pytest.xml", "suite": "pytest", "profile": "linux",
                "commit": "<sha đầy đủ>", "cli": "claude", "cli_version": "2.1.332",
                "image_digest": "<image sandbox>", "os": "linux", "evidence": "simulated",
                "when": "2026-01-01T00:00:00+00:00"}],
  "dependencies": {"K10": true},
  "capabilities": {"preview": {"approved": true, "by": "owner", "when": "2026-01-01T00:00:00+00:00"}}
}
```

`dependencies` và `capabilities` chỉ nhận tên có trong bảng phát hành; bạn tự khai, mục thiếu là
"chưa đo". Xem thử không cần database (mã `0` được phát hành, `1` còn thiếu, `2` file sai):

```bash
python -m aegisflow.evaluation.release --matrix evals/release/matrix.yaml --facts receipts/facts.json
python -m aegisflow.evaluation.import_command --facts receipts/facts.json
```

Biên nhận chỉ tính khi trùng nền tảng, commit, phiên bản CLI đang bật và image của profile đã
chứng nhận (đổi một thứ là hết hiệu lực). Test có tên trong bảng mà bị bỏ qua, không chạy hoặc
không đạt thì mã đó chưa đạt. Lần chạy mới nhất thắng.

## Kích hoạt và quay lại

Tab **Phiên bản**, chỉ chủ: **Kích hoạt** bản đang cài, nhập lý do. Cần: mọi phụ thuộc, 13 mã
bằng chứng và capability đạt; không kết quả mới nhất nào của version bị `blocked`. **Quay lại**
(ở dòng lịch sử) đưa con trỏ về version đã từng dùng, không đòi biên nhận mới và không sửa biên
nhận cũ. API tương ứng: `POST /api/v1/evaluations/version/activate` và `/rollback` với
`subjectVersion`, `reason`, `revision`, kèm `If-Match` và `Idempotency-Key`.

## Nhập lịch sử AI Office

YuCrew không tạo bản xuất và không sửa AI Office. Bạn cần:

- `export.ndjson` (tối đa 50 MiB): dòng đầu `{"kind":"source","name":...,"cached_in_input":...,
  "checks_digest":...}`, sau đó là các dòng `request` và `run`.
- `cohort.json`: `cases` (`id`, `workflow`, `base`, `acceptance_digest`, `scope`, `environment`,
  `checks_digest`), `outcomes` và `runs` của hai hệ `aegisflow` và `ai-office`.

Cặp lệch base, tiêu chí, phạm vi, môi trường hoặc bộ kiểm bị loại kèm lý do. Thiếu token thì kết
luận là "chưa kết luận". Ví dụ định dạng: `office_files` trong
`backend/tests/evaluation/test_import_command.py`.

## Mã từ chối

### Lệnh nhập (in ra stderr, mã 2)

| Mã | Nghĩa |
| --- | --- |
| `file_too_large` | File JSON quá 16 MiB |
| `unknown_case`, `case_changed` | Không có ca đó; digest khác ca đã phát hành hoặc đã lưu |
| `case_version_mismatch`, `attempt_mismatch` | Version hoặc attempt trong `run` không khớp phần ngoài |
| `unknown_workflow`, `unknown_stage`, `unknown_rubric` | Tên không có trong registry hay rubric |
| `time_in_future` | `when` ở tương lai |
| `unknown_attempt`, `subject_mismatch` | `origin` không tồn tại; attempt chạy version khác |
| `unknown_name` | Tên phụ thuộc hoặc capability không có trong bảng |
| `bad_line`, `bad_source`, `duplicate_request`, `duplicate_equivalence`, `duplicate_run`, `unknown_kind`, `unknown_request`, `too_large` | Bản xuất AI Office không hợp lệ |
| `invalid_index` | Bộ ca hỏng; chạy `cases --check` |
| `invalid_input` | Lỗi khác (JSON sai, thiếu trường, thiếu biến môi trường, file JUnit sai, không nối được database) |

### Kích hoạt, quay lại, đọc (API và màn hình)

| Mã | Nghĩa |
| --- | --- |
| `version_not_loadable` | Version yêu cầu không phải bản đang cài |
| `version_never_active` | Chưa từng được dùng nên không quay lại được |
| `already_active` | Đang dùng rồi |
| `current:commit`, `current:image`, `current:cli` | Chưa biết commit (cây sửa dở, không có `.git`), image hoặc CLI đang bật |
| `dependency:<tên>`, `capability:<tên>` | Chưa khai hoặc khai chưa đạt |
| `evidence:<mã>` | Mã P0/P1 chưa đạt; mở tab **Phát hành** để thấy test nào |
| `evaluation:<ca>/<version>:<loại>` | Kết quả mới nhất của ca bị `blocked` |
| `stale` (412), `precondition_required` (428) | Người khác vừa đổi; thiếu `If-Match` |
| `idempotency_conflict` (409) | Khóa lệnh đã dùng cho nội dung khác |
| `cases_unavailable`, `matrix_unavailable` (503) | Không đọc được bộ ca hoặc bảng phát hành |

Lý do của từng test ở tab Phát hành: `missing` (chưa có biên nhận), `other_profile`,
`other_commit`, `other_cli`, `other_image`, `skipped`, `failed`, `conflicting` (hai biên nhận cùng
thời điểm mâu thuẫn), `weaker_evidence`, `profile_not_applicable`.

Worker nạp sai version không nhận lượt (`version_not_loaded`); lượt vẫn ở trạng thái xếp hàng và
được phát lại cho tới khi có worker đúng version.
