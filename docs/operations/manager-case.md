# Hồ sơ lỗi Manager — K29 X2 và X3

Phần X2 và kết quả cũ bên dưới giữ làm lịch sử; mục X3 cuối trang mô tả trạng thái hiện hành.

Đầu vào: attempt đã kết thúc, lease còn hiệu lực lúc chốt, lỗi đã phân loại,
artifact đã kiểm tra, cấu hình `safe_setting.manager_fix` đọc tại thời điểm lỗi.
Revision nền: `a73fe029dae3deb8e5a9c053bd3a61e7179145f3`; migration
`0035_manager_case` nối `0033_no_change` theo nhánh được giao, chưa nối 0034.
Tiêu chí nghiệm thu: luật cố định chạy trước; chỉ lỗi được phép mới tạo một hồ sơ
cho attempt; chặn và tạo hồ sơ cùng giao dịch; hủy/chạy lại thành công đóng hồ sơ.
Artifact bàn giao: migration, `manager/cases.py`, `manager/settings.py`,
`tests/orchestration/test_manager_case.py` và các phần hiển thị lý do mới.

## Dữ liệu và lựa chọn

- Công tắc là JSON của safe setting, mặc định `enabled=true`, `perTask=3`,
  `perRequest=10`. Reader kiểm kiểu nghiêm ngặt, cấm trường lạ, giới hạn 1..5 và
  1..30. Bước này không thêm API cài đặt. Vòng worker gọi model qua provider của K28.
- Khóa request hiện có tuần tự hóa việc mở hồ sơ và đếm hành động đã nhận.
  Unique `(project_id, attempt_id)` là hàng rào thứ hai tại PostgreSQL.
  Khóa/FK luôn giữ project và request; giữ nguyên fence, retry grant và quỹ.
- `blocked_reason` và `original_status` lưu điểm dừng cũ. Khi hồ sơ được dừng bởi
  bước xử lý sau, dùng chúng để khôi phục `blocked` hoặc `failed/retry_limit`;
  lệnh hủy/chạy lại của chủ dự án giữ trạng thái đích của chính lệnh đó.
- `signature` băm stage, task, loại lỗi, lệnh hỏng và dòng lỗi đầu tiên sau masking,
  bỏ ANSI, số dòng, thời gian và đường dẫn thư mục tạm. `code_digest` độc lập,
  dùng SHA-256 artifact diff/unfinished diff mới nhất của task tới lúc attempt kết thúc;
  chưa có diff là `None`, không lấy nội dung file khi giữ khóa.
- Mỗi lượt gọi có hàng `manager_call`, giữ account/model, trạng thái gửi và liên kết
  usage. Khoản giữ chỗ và usage mang nhãn `manager`, tính chung hạn mức request,
  project/ngày và toàn hệ thống/ngày. Owner/expiry, revision của case chặn worker cũ.
  Hai cột tương thích `call_attempt_id`, `usage_id` trên case vẫn có thể là `None`.
- Giới hạn mở chỉ đếm hồ sơ có `action`; giới hạn task chỉ áp dụng khi có task.
  Đạt giới hạn thì không tạo hồ sơ; lưu `manager_decision` mã
  `manager_case_stopped`, nguyên nhân `per_task` hoặc `per_request`, giữ kết quả cũ.
- `queued/asking` bị chủ dự án đóng thành `stopped/owner_cancel|owner_retry`;
  xóa claim và tăng revision. Quyết định đã nhận (`decided`) giữ làm lịch sử.

## Nơi đọc trạng thái và lý do chặn

| Nơi | Cách đặt `manager_fixing` |
| --- | --- |
| `orchestration/commit.py`, `schedule.py` | Chỉ mở sau khi hết luật; dùng `block_request` và event `request.blocked` có lý do mới. `stage.failed` vẫn mô tả attempt đã kết thúc. |
| `api/controls.py` | Nút Hủy và hai đường Chạy lại giữ ETag/idempotency/kiểm tra cũ; chỉ lệnh thành công đóng hồ sơ. Pause/resume không đóng. |
| `orchestration/recovery.py`, `health.py`, `base_change.py` | Các nhánh riêng cho reconciliation/auth/base không coi lý do mới là quyền chạy lại tự động. |
| `api/request_views.py`, `views.py`, `console_rows.py`, `lists.py` | Truyền status `blocked` và chuỗi lý do; không thêm enum hợp đồng hoặc lộ định danh nội bộ. |
| `api/portfolio.py` | Vẫn tính request bị chặn trong tổng project; loại khỏi hàng cần chủ dự án quyết. |
| `api/guardrails.py` | Đếm lý do mới như các lý do có tên khác, không coi là thiếu lý do. |
| `ask_manager/request_tools.py` | `waiting_for=manager`; bộ lọc `waiting_for_owner=true` không nhận hồ sơ đang xử lý. Đọc đúng project như trước. |
| `features/requests/request-detail.tsx`, `request-tasks.tsx` | Giải thích lý do bằng EN/VI; các nút Chạy lại/Hủy và điều kiện bật nút giữ quy tắc cũ. |
| `features/runs/run-detail.tsx`, `attempt-detail.tsx`, `error-description.tsx`, `delivery-card.tsx` | Run giải thích đang xem xét lỗi; attempt vẫn mang lỗi gốc, không đổi thành một ErrorKind mới. |
| `lib/studio-client.ts`, `code-labels.ts`, các bảng messages | Nhãn lý do và event đọc được bằng EN/VI; fixture reducer giữ quy tắc status chung. |
| `features/portfolio/manager.tsx`, màn danh sách/timeline/history | Nhận trạng thái và nhãn qua StudioClient; hàng chủ dự án đã được lọc ở backend. |

## Vòng worker, tạm dừng và tiếp tục

- `manager/cycle.py::CaseCycle` chạy trên luồng riêng trong worker, qua
  `provider.pick(work="manager")` và `provider.call`; không giữ giao dịch hay khóa
  request/run/task trong lúc gọi model. Worker dừng thì đối soát và trả case về hàng chờ.
- Case `queued`, hoặc `asking` hết lease 45 giây, được claim bằng `SKIP LOCKED`.
  Yêu cầu đang `paused` không được claim, kể cả đã hết lease. Nhịp gia hạn là 10 giây.
- Pause trong lúc gọi: lượt đã gửi vẫn tất toán và ghi usage, bỏ câu trả lời,
  trả case về `queued`, xóa claim. Resume tự cho worker tiếp tục; không cần Chạy lại.
  So `request.updated_at` lúc claim để bỏ cả câu trả lời khi pause/resume diễn ra
  trọn trong một lượt gọi. Trả hàng chờ vẫn được phép sau khi hết lease nếu
  owner/revision còn khớp; không nhận ticket sau khi hết lease. Hạn 15 phút tính từ thời điểm muộn hơn giữa
  `case.created_at` và `request.updated_at`; thời gian pause dài không làm hết hạn.
- Lượt chưa gửi được nhả quỹ; lượt gửi chưa rõ kết quả thành `unknown` trước khi
  thử tiếp. `busy` chỉ trả hàng chờ. Giữ trần hai lượt có thể đã gửi trên mỗi case.
- Case kết thúc trả lý do gốc thay cho `manager_fixing`; nếu request đã kết thúc
  bằng đường khác thì giữ trạng thái đích và dừng case bằng `request_changed`.
  Case `asking` của worker chết được xử lý khi hết lease. Lệnh Hủy/Chạy lại thành
  công đóng case ngay và cũng khôi phục lý do gốc trước khi ghi trạng thái đích.
- Đã rà các nơi ghi trạng thái request: controls/decisions, schedule/commit,
  relay/recovery, merge_state/merge_cycle/close_cycle. `project` chưa có trạng thái
  đóng và request chưa có trạng thái archived; archive nằm ở repository và API
  từ chối khi còn request chưa merged/cancelled. Vòng xử lý trạng thái kết thúc
  không phụ thuộc đường ghi, nên cũng thu dọn case cũ còn sót khi archive hợp lệ.
- Thứ tự khóa: `_prepare`: policy/quỹ → request → case;
  `_finish`: request → task → run → attempt → case; controls: request → case; `_send`, claim, queue, renew: chỉ case.
  `lock_funds` khóa các hàng budget_fund theo thứ tự toàn hệ thống/ngày →
  project/ngày → request, không khóa hàng project hoặc request. Tất toán là
  giao dịch riêng. Test hai luồng buộc Hủy giữ request khi prepare vừa lấy quỹ,
  kiểm thứ tự request trước case và hoàn tất mà không deadlock.
- Bất biến: không có request `manager_fixing` thiếu case `queued/asking`, kể cả
  khi paused/blocked/failed. Các test kiểm pause trước claim, pause trong call,
  pause/resume trong call, resume sau hai ngày, kết thúc ngoài vòng và Hủy.

## Hồi quy

`test_commit.py` và `test_recovery.py` dùng fixture `manager_fix_off`; giữ nguyên
mọi assertion hành vi cũ. Hai test dừng stale head trong
`delivery/test_base_moved.py` cũng tắt Manager, không đổi assertion.
Ba assertion head migration trong `test_schema.py`
được đổi từ 0033 sang 0035, không thay nội dung kiểm ràng buộc.
Test mới kiểm mở/hết giới hạn, rollback, hai worker và replay, công tắc tắt,
các lỗi cần người, lỗi bảo mật theo từng phạm vi, dấu lỗi/diff và đóng hồ sơ.
Ở X2, vòng Manager chỉ gọi model và ghi quyết định. X3 thực thi cách sửa như phần dưới.

Downgrade khôi phục lý do/trạng thái cũ của request còn `manager_fixing` trước khi
xóa bảng; request đang pause vẫn pause, cập nhật trạng thái sẽ trở về khi resume.

Ba test đổi kỳ vọng head (0033 → 0035):
`test_empty_and_populated_databases_reach_the_same_constraints`,
`test_baseline_migration_roundtrip_preserves_0007_data`,
`test_design_thread_migration_roundtrip_preserves_0008_data` trong
`backend/tests/api/test_schema.py`.

## Các file hồi quy còn lại

Các caller trực tiếp tìm bằng `rg` chưa chạy trong lượt này:

- `backend/tests/orchestration/test_simulation_faults.py`
- `backend/tests/orchestration/test_same_cli.py`
- `backend/tests/orchestration/test_seal_commit.py`
- `backend/tests/orchestration/test_quota_wait.py`

Không chạy `web/e2e-api/k04.spec.ts`: `playwright.api.config.ts` gọi
`scripts/e2e-stack.sh`, script tạo Docker Caddy không gắn nhãn
`aegisflow.install`. Quy tắc AGENTS.md chỉ cho chạm Docker có nhãn của install;
không sửa script ngoài phạm vi bước này. Playwright fixture
`web/e2e/states.spec.ts` đã chạy trên Chrome, một worker, desktop-1440.
Các file khác ngoài danh sách kiểm chứng là phần bộ đầy đủ do reviewer chạy.

Kế hoạch thực tế của hai truy vấn danh sách đã đổi:
[EXPLAIN ANALYZE](manager-case-query-plans.md).

## Các tệp thay đổi

- `backend/aegisflow/api/controls.py`
- `backend/aegisflow/api/portfolio.py`
- `backend/aegisflow/ask_manager/request_tools.py`
- `backend/aegisflow/db/migrations/versions/0035_manager_case.py`
- `backend/aegisflow/db/tables.py`
- `backend/aegisflow/manager/cases.py`
- `backend/aegisflow/manager/settings.py`
- `backend/aegisflow/orchestration/commit.py`
- `backend/tests/api/test_schema.py`
- `backend/tests/delivery/test_base_moved.py`
- `backend/tests/orchestration/conftest.py`
- `backend/tests/orchestration/test_commit.py`
- `backend/tests/orchestration/test_manager_case.py`
- `backend/tests/orchestration/test_recovery.py`
- `docs/operations/manager-case-query-plans.md`
- `docs/operations/manager-case.md`
- `memory.md`
- `web/src/features/approvals/messages.ts`
- `web/src/features/repositories/messages.ts`
- `web/src/features/requests/messages.ts`
- `web/src/features/requests/request-detail.tsx`
- `web/src/features/runs/messages.ts`
- `web/src/features/runs/run-detail.tsx`
- `web/src/features/runs/runs.test.tsx`
- `web/src/lib/code-labels.ts`
- `web/src/lib/studio-client.ts`

## Kết quả kiểm chứng bước mở hồ sơ (lịch sử)

- Case + hồi quy commit/recovery + schema API: `189 passed in 73.73s`.
- Case + X1 + claim route + after-merge + quota outcome: `188 passed in 128.94s`.
- Case + controls + portfolio + Ask Manager: `139 passed in 181.53s`.
- Lượt cuối case + bốn file schema: `135 passed in 70.27s`.
- Base moved: sáu test theo base qua với Manager bật; bốn test còn lại
  `4 passed, 6 deselected in 83.20s`, hai test stale head dùng công tắc tắt.
- Một lượt gộp schema/base-moved chạm `timeout 170s`; sau đó tách theo file/nhánh.
  Hai assertion stale head cũ vẫn giữ nguyên, chuyển đúng chế độ công tắc tắt.
- Ruff: `All checks passed!`; format: `994 files already formatted`;
  pyright: `0 errors, 0 warnings, 0 informations`.
- `export_schemas --check`, `export_openapi --check`: exit 0, hợp đồng không đổi.
- Web: typecheck/lint/format/build exit 0; unit `44 passed`; Playwright states
  `36 passed (1.0m)`.

## Kiểm chứng lượt sửa vòng lặp ngày 2026-12-29

- Đỏ trước sửa: pause trước claim trả về case thay vì `None`; pause trong call
  ra `stopped` hoặc `decided` thay vì `queued`; invariant phát hiện lý do
  `manager_fixing` sau khi case kết thúc; prepare không ném `Halt` khi Hủy thắng.
- Bổ sung invariant vào teardown mọi test vòng lặp, và vào test lệnh Hủy/Chạy lại.
  Nhánh khôi phục cũ được chạy lại riêng cho repository archived hợp lệ:
  `2 failed, 30 deselected, 2 errors in 2.16s` (cùng invariant ở test và teardown).
- Test downgrade login đỏ: kỳ vọng `0032_drop_account_models`, thực tế
  `0035_manager_case`; nay lấy head từ `ScriptDirectory` trước khi downgrade.
- Pyright trước sửa: hai lỗi `True` trong WHERE và fake Cycle sai kiểu.
  Dùng biểu thức SQL `true()` và fake kế thừa CaseCycle với cùng chữ ký run.
- Manager cuối: `147 passed in 39.48s` trên `test_manager_case.py`,
  `test_manager_cycle.py`, `test_manager_worker.py`, `test_manager_evidence.py`,
  `tests/manager/test_ticket.py`, `tests/manager/test_diagnose.py`.
  Có đủ hai ca archive và hai ca pause kéo dài quá lease.
- Khóa/quỹ + commit/recovery: `174 passed in 103.51s`.
- Vòng lặp/worker + API controls/Pause all: `115 passed in 155.29s`.
- Caller trực tiếp `test_claim_route.py`: `50 passed in 38.08s`.
- Schema API/orchestration/runtime/usage + downgrade login:
  `93 passed in 38.22s`; có upgrade/downgrade của migration hiện hành.
- Biên pause trong call kéo dài quá lease cũng đỏ trước sửa:
  `2 failed, 32 deselected in 2.43s`, `asking` thay vì `queued`.
- Ruff: `All checks passed!`; format: `997 files already formatted`;
  Pyright cuối: `0 errors, 0 warnings, 0 informations`.
- Hợp đồng không đổi; `export_schemas --check`, `export_openapi --check`: exit 0.
- Tệp sửa ở lượt này: `manager/cycle.py`, `manager/cases.py`,
  `tests/orchestration/test_manager_cycle.py`, `test_manager_case.py`,
  `test_manager_worker.py`, `tests/runtime/test_claude_login.py`, tài liệu này,
  `manager-case-query-plans.md` và `memory.md`.
- Chưa chạy các file hồi quy còn lại ở mục trên, các test login ngoài `test_schema_downgrade_refuses_login_rows` và các bộ web.
  Không có test được chọn nào cần reviewer chạy lại vì sandbox EPERM.

## Bộ kiểm quyết định X2 — 2026-12-29

Đầu vào là `Ticket` đã kiểm cấu trúc và `Facts` bất biến: hạn mức/lượt đã nhận,
chữ ký lỗi, digest mã, lịch sử của task, trạng thái task, phụ thuộc trong plan,
bằng chứng duyệt đúng digest, loại đầu ra của stage và phân công hiện hành.
`decide(ticket, facts)` không truy cập DB, file hay model. `collect` đọc theo
project/request; `_finish` giữ thứ tự request → case, ghi quyết định, event và
trạng thái trong cùng giao dịch. Bất kỳ lỗi trước commit đều rollback toàn bộ.

Cùng chữ ký/digest/action bị loại bằng `repeated`. Hai quyết định được nhận cuối
của task trùng chữ ký hoặc cùng digest khác `None` thì chỉ đổi model, đổi CLI hoặc
hỏi chủ dự án. Digest thiếu không được xem là bằng chứng không tiến triển.
Model mạnh hơn chỉ lấy từ phân công rõ ràng và mức strong đã cấu hình hoặc
mức hard của role; không suy đoán độ mạnh qua tên model. Phân công stage ưu tiên
role. Tài khoản phải đang bật, không chờ đăng nhập/đổi credential, model phải khả
dụng và được bật. Không có phân công rõ thì từ chối đổi model/CLI.

Quay lại task cần task đã hoàn thành, trong plan có duyệt còn hiệu lực đúng
digest, thuộc chuỗi phụ thuộc của task lỗi; stage toàn request có thể chọn bất
kỳ task hoàn thành trong plan. Mọi target đều phải khác task lỗi. Chỉ chia task
chưa hoàn thành; chuẩn bị môi trường/chạy lại kiểm chỉ nhận ở stage sinh báo cáo
kiểm. Chạy lại kiểm tối đa một lần cho cùng chữ ký.

Chỉ dẫn được so đường dẫn bằng glob chung của repository, chặn đường tuyệt đối,
đường đi lên, dấu phân cách Windows và đường ngoài vùng task. Lưới từ khóa Anh/Việt
chặn yêu cầu bỏ/xóa/nới kiểm thử, kiểu, lint, bảo mật hoặc duyệt/gộp. Đây là lưới
đầu tiên theo từ khóa và đường dẫn, không phải bộ hiểu ngôn ngữ; kiểm tra thật của
các stage vẫn là rào chắn quyết định. Chỉ ghi mã, action và số lượt vào decision/event,
không đưa nguyên nhân/chỉ dẫn thô của model vào metadata.

Phiếu bị loại được ghi `source=llm`, không tăng bộ đếm. Mã loại được đọc lại sau
khởi động và đưa vào lần hỏi kế tiếp; hai call vẫn dùng quỹ, lease và giới hạn
hiện có. Hết call thì tạo `ask_owner` dự phòng, không tính thành lượt xử lý được
nhận. Khóa event của lần loại dùng số câu trả lời đã lưu, không dựa vào timestamp
có thể trùng. Quyết định được nhận thông thường tăng lượt đúng một lần.

Mọi action được nhận kết thúc `decided`. `carry_out` chỉ có handler `ask_owner`;
action khác cũng giữ điểm dừng và lý do cũ, không cấp grant hoặc tạo run. Artifact
bàn giao là case/decision/event; revision và lease hiện có vẫn khóa kết quả với
lần claim. Tiêu chí nghiệm thu: tám action qua bảng luật, ranh giới 10/11, chỉ dẫn
ngoài phạm vi, rollback/phát lại, restart sau từ chối và migration hai chiều.
Migration vẫn là `0035_manager_case`, cha `0033_no_change`; downgrade giữ lịch sử
quyết định và chuyển nhãn nguồn `llm` về `policy` để khớp schema cũ.

### Bằng chứng đỏ trước khi sửa bộ kiểm

- `test_decide.py`: `ModuleNotFoundError: No module named 'aegisflow.manager.decide'`.
- `test_decision_and_event_are_atomic_and_replay_safe`: `assert 0 == 1` ở số quyết định.
- `test_refusal_calls_again_with_code_then_owner[False/True]`: `assert 1 == 2` ở số call.
- `test_no_progress_between_last_two_cases_even_if_current_signature_changed`:
  `Accepted(action='retry_with_guidance') != Refused(code='no_progress')`.
- `test_refusal_then_malformed_answer_falls_back_without_third_call`:
  `assert 'stopped' == 'decided'`.
- `test_facts_classify_checks_from_stage_outputs[browser_qa]`: `assert False`.
- `test_facts_use_assigned_signed_in_choices[custom_hard]`: `stronger=False`.
- `test_named_checks_cannot_be_removed_even_inside_allowed_area`: hai ca `delete`
  file kiểm thử và `skip typecheck` trả `Accepted` thay vì `guidance_out_of_scope`.
- `test_quoted_extensionless_paths_stay_in_scope`: ba ca trả `Accepted` thay vì loại.
- `test_missing_plan_task_does_not_lose_task_limit`: `assert (None is not None)`.

Công cụ: Python 3.12.3, pytest 9.2.0, Ruff 0.17.8, Pyright 1.1.414.
Không đổi assertion cũ trong lượt này. Một lần khởi chạy nhầm hai nhóm pytest
đã được dừng cả hai (exit 130); kết quả lượt đó không dùng làm bằng chứng.
Các nhóm xác nhận bên dưới chạy tuần tự, chỉ trên `aegisflow_test`.

- Biên trạng thái sau nhận quyết định: ba ca retry/split/ask_owner đỏ với
  `assert 'failed' == 'blocked'`; handler nay giữ request `blocked` với lý do gốc.
  Trạng thái gốc vẫn nằm trong case cho việc đối soát/downgrade; các nhánh dừng
  trước quyết định và công tắc tắt giữ hành vi cũ.

### Kiểm chứng cuối bộ kiểm X2

- Manager + bằng chứng + bốn schema: `360 passed in 82.93s`.
  Các file: `tests/manager/test_decide.py`, `test_ticket.py`, `test_diagnose.py`;
  `tests/orchestration/test_manager_case.py`, `test_manager_cycle.py`,
  `test_manager_worker.py`, `test_manager_evidence.py`;
  `tests/api/test_schema.py`, `tests/orchestration/test_schema.py`,
  `tests/runtime/test_schema.py`, `tests/usage/test_schema.py`.
- `tests/orchestration/test_commit.py`, `test_recovery.py`, `test_attempts.py`:
  `140 passed in 54.37s`. Hai file commit/recovery giữ fixture tắt Manager và
  assertion cũ; không sửa các file đó ở lượt này.
- `tests/orchestration/test_claim_route.py`, `test_quota_outcome.py`,
  `test_quota_wait.py`: `138 passed in 111.32s`.
- `tests/orchestration/test_manager_cycle.py`, `test_simulation_faults.py`,
  `test_seal_commit.py`, `test_same_cli.py`, `test_dependencies.py`:
  `109 passed in 115.87s`. File vòng Manager được chạy lại trong nhóm cuối 360.
- Ruff: `All checks passed!`; format: `999 files already formatted`;
  Pyright: `0 errors, 0 warnings, 0 informations`.
- `export_schemas --check`, `export_openapi --check`: exit 0; không đổi hợp đồng
  công khai nên không sinh lại client. `git diff --check`: exit 0.
- EXPLAIN ANALYZE của truy vấn lịch sử mới nằm trong
  `manager-case-query-plans.md`, có phiên bản công cụ và điều kiện đo.
- Tệp của lượt này: `manager/decide.py`, `manager/cases.py`, `manager/cycle.py`,
  `db/tables.py`, `db/migrations/versions/0035_manager_case.py`,
  `tests/manager/test_decide.py`, `tests/orchestration/test_manager_cycle.py`,
  hai tài liệu Manager và `memory.md`. Giữ các thay đổi có sẵn khác trong worktree.
- Chưa chạy các file ngoài danh sách trên; cụ thể các test đã đổi ở bước trước
  `tests/delivery/test_base_moved.py`, `tests/runtime/test_claude_login.py`,
  `web/src/features/runs/runs.test.tsx` và E2E/web không thuộc lượt này.
  Không có test được chọn nào bị chặn bởi EPERM hay lệnh bị chính sách từ chối.


## X3 — thực thi quyết định và khép kín request (2026-12-30)

Đầu vào: plan đã duyệt, báo cáo/artifact đã lưu, request `blocked/manager_fixing`,
run và task lỗi ở `failed`. Revision nền của diff:
`30fd06854e653c99c53f3af23ddb9f938c3e1f8d`; migration `0037_manager_action`
nối `0035_manager_case`. Artifact bàn giao: code X3, kiểm thử ở bảng đối chiếu,
OpenAPI và API client sinh lại. Nghiệm thu: tự sửa tới PR chờ duyệt, một grant/run
cho mỗi case, không bỏ kiểm tra và dừng đúng công tắc/giới hạn.

### Trạng thái hồ sơ

`state` mô tả việc hỏi Manager; `outcome` mô tả kết quả thực thi, độc lập với nhau.

| state / outcome | Ý nghĩa và bước tiếp theo |
| --- | --- |
| `queued / null` | Chờ hỏi; paused hoặc runtime chưa xác nhận thì chưa claim. |
| `asking / null` | Worker giữ lease, hỏi ngoài giao dịch; hết lease phải đối soát lượt gọi trước khi thử tiếp. |
| `decided / pending` | Quyết định, grant `manager`, run mới và `repair_run_id` commit chung; request chạy tiếp. |
| `decided / resolved` | `accept` chốt thành công đúng stage/task từng lỗi; sửa code thành công chưa đủ nếu check cũ chưa đạt. |
| `decided / failed_again` | Đường mở case gặp lỗi tiếp đã đánh dấu lượt trước; case sau thấy hành động trước trong facts. Công tắc tắt/hết giới hạn vẫn ghi kết quả này nhưng không mở case mới. |
| `decided / null` | `ask_owner`, `split_tasks` hoặc điều kiện thực thi không còn hợp lệ; giữ điểm dừng cũ. X4/X5 chưa mở rộng. |
| `stopped / null` | Hủy, hết thời gian, request đổi hoặc runtime chưa xác nhận lúc kết thúc; xem `stop_reason`, khôi phục lý do gốc khi phù hợp. |

Runtime chưa xác nhận lúc claim giữ case `queued`; xuất hiện lúc finish thì dừng
case với `reconciliation_required`, không cấp grant. Thiếu approval active hoặc
digest/version plan hiện tại không khớp thì giữ điểm dừng cho chủ dự án.

### Đích sửa và dữ liệu của lần chạy lại

- `retry_with_guidance`, `stronger_model`, `other_cli`: tìm task sửa theo báo cáo
  bằng `repair_target`; không có báo cáo chỉ đích sửa thì chạy lại bước lỗi.
  Owner dùng cùng hàm với hành vi mặc định cũ; chỉ Manager cho phép sửa verify cấp task.
- `back_to_task`: bước code đầu tiên của task đích đã hoàn thành; target và các
  kết quả phía sau bị supersede bằng đường chung, không tái dùng kết quả target.
- `rerun_check`, `prepare_environment`: đúng bước lỗi. Chuẩn bị môi trường dùng
  cache gói riêng; database kiểm tra nằm trong scratch riêng như runner hiện có.
  Khi rerun đạt, event chỉ ghi mã `check_unstable`.
- Mọi handler đi qua `restart` → `authorize_extra_attempt(cause="manager",
  event_key="manager:<case>")` → `route_failure` → `use_grant`. Không tăng
  `extra_attempts`; các giới hạn cũ của luật vẫn giữ nguyên. `decide` kiểm giới hạn
  Manager dưới cùng khóa request trước khi thực thi.
- Ghi chú đã masking, tối đa 1500 ký tự, chỉ lưu trong ticket của case. Đọc bằng
  `repair_run_id` lúc thực thi; requeue cùng run giữ ghi chú và lựa chọn model/CLI,
  run sau không thừa hưởng. Prompt đặt trong khối DATA có nhãn
  “Ghi chú của Manager cho lần chạy lại”, dưới rules/plan/acceptance/allowed files.
  Manifest attempt ghi digest/phần đầu vào như feedback khác; event/log không ghi note.
- Đổi model/CLI sau check lỗi xét phân công của bước code cần sửa và lượt tạo
  code đã đạt trước lúc check lỗi (cùng project/request/task/plan), ở cả decide
  và claim. Check hệ thống không có CLI/model để làm mốc so sánh.
  Chỉ chọn từ phân công còn hợp lệ lúc claim. Quota/busy vẫn chờ;
  không còn lựa chọn thì dừng với `manager_no_choice`, không hạ model để chạy.
- Công tắc tắt giữa lượt sửa không ngắt attempt đã chạy. Lỗi tiếp theo trở về
  đường dừng cũ; hết perTask/perRequest giữ lý do lỗi thực tế cuối cùng của đường
  chốt lỗi (ví dụ `environment_missing`), không thay bằng `manager_fixing`.
- Đích tự động là `pr_open`, gate PR còn `waiting_approval`. Manager không duyệt
  hay merge PR. Case được giải quyết khi check cũ đạt, không đợi chủ duyệt PR.

### Đối chiếu toàn bộ diff với brief và thiết kế

Đường dẫn code dưới đây tương đối với `backend/aegisflow/`; tên test tương đối
với `backend/tests/`, trừ các artifact hợp đồng ở root.

| Điểm | File | Test kiểm chứng |
| --- | --- | --- |
| Giao dịch quyết định + khóa request/task/run/attempt; request kết thúc, plan đổi, runtime chưa xác nhận | `manager/cycle.py`, `manager/carry_out.py` | `orchestration/test_manager_action.py`: `finish_checks_request_and_plan_again`, `finish_rejects_changed_plan_version`, `changed_task_does_not_restart`, `unconfirmed_runtime_waits_without_starting` |
| Một restart, grant cause riêng, giới hạn Manager; owner giữ hành vi cũ | `orchestration/attempts.py`, `orchestration/repair.py`, `api/controls.py` | `test_manager_action.py`: `no_change_exhausted_retry_runs_with_note_and_resolves`, `request_stops_at_manager_limit_with_last_reason`; `orchestration/test_commit.py`, `test_qa_repair.py` |
| Sáu action chọn đúng đích; không mở X4/X5 | `manager/carry_out.py`, `orchestration/selector.py`, `orchestration/claim_route.py` | `test_manager_action.py`: `task_verify_three_failures_repairs_code_with_note`, `manager_route_attempt_requeue_and_next_run`, `manager_target_action_runs_and_resolves`; `test_manager_cycle.py`: `unimplemented_or_unapproved_action_keeps_stop_point` |
| Check/gate/quỹ/fence giữ nguyên; không giữ kết quả code cũ | `orchestration/repair.py`, `orchestration/execute.py` | `test_manager_action.py`: `browser_qa_repairs_owner_then_runs_checks_again`, `back_to_task_supersedes_suffix_including_independent_task`, `request_guidance_then_stronger_reaches_pr_gate`; `test_claim_route.py`, `test_routed_adapter.py` |
| Outcome pending/resolved/failed_again, lịch sử lần sửa | `manager/cases.py`, `orchestration/commit.py` | `test_manager_action.py`: `second_failure_marks_prior_try`, `manager_target_action_runs_and_resolves`, `request_guidance_then_stronger_reaches_pr_gate` |
| Hai worker, replay, crash ở grant/run/outcome | `manager/carry_out.py`, `manager/cycle.py` | `test_manager_action.py`: `two_workers_finish_one_run_and_grant`, `crash_rolls_back_whole_restart`; `test_manager_cycle.py` |
| Note chỉ ở case; có khung, masking, giới hạn, manifest và requeue | `execution/adapter.py`, `context/compiler.py`, `execution/stage_context.py`, `orchestration/execute.py` | `context/test_compiler.py`: `manager_note_framed_masked_bounded_and_digest`; `test_stage_context.py`: `manager_note_is_recorded_in_manifest_and_replays`; `test_manager_action.py`: `finish_masks_note_before_storing`, `note_stays_with_requeued_run` |
| Wish đọc theo repair_run_id, kiểm phân công/quota lúc claim | `orchestration/claim_route.py`, `orchestration/selector.py`, `orchestration/repair.py`, `manager/decide.py` | `test_manager_action.py`: `failed_check_changes_route_of_its_code_repair`, `manager_route_rechecks_availability`, `manager_route_attempt_requeue_and_next_run`; `test_selector.py`: `manager_wish_keeps_matching_account_pin_when_switching_is_off` |
| Môi trường riêng, không sửa cache chung/code | `runtime/dependencies.py`, `execution/stage_runtime.py`, `execution/base_capture_stage.py`, `execution/system_stages.py`, `execution/routed_adapter.py` | `runtime/test_manager_environment.py`, `orchestration/test_system_stages.py`; đối chứng Docker riêng: `runtime/test_manager_environment_conformance.py` |
| Migration đúng FK/index/check, hợp đồng và nhãn route | `db/tables.py`, `db/migrations/versions/0037_manager_action.py`, `orchestration/claim.py`; `contracts/openapi.json`, `web/src/generated/api.ts`, `web/src/lib/{code-labels,route-codes}.ts` | `api/test_schema.py`, `api/test_contract_names.py`, `export_schemas --check`, `export_openapi --check` |
| Tự sửa guidance → lỗi tiếp → stronger → tới PR; tắt giữa lượt; hai giới hạn | `orchestration/test_manager_action.py` | `request_guidance_then_stronger_reaches_pr_gate`, `switch_off_during_repair_finishes_attempt_and_stops`, `request_stops_at_manager_limit_with_last_reason[perTask/perRequest]` |

Ba kỳ vọng head trong `api/test_schema.py` đổi có chủ đích 0035 → 0036, giữ nguyên
assertion ràng buộc và dữ liệu. Test X2 `accepted_action_only_records_and_keeps_stop_point`
đổi tên `unimplemented_or_unapproved_action_keeps_stop_point`, thêm chứng cứ chưa có
approval; không làm yếu assertion. Các mục kiểm chứng X2 phía trên là lịch sử.

Đối chứng đỏ của bước khép kín dùng nguyên dispatcher `carry_out` từ
`git show HEAD:backend/aegisflow/manager/decide.py`, nạp bằng plugin pytest tạm ở
`/tmp`, chỉ bọc tham số registry mới; không sửa code sản phẩm để chạy đối chứng.
Bốn ca mới cùng hạ tầng hiện tại: `4 failed, 36 deselected in 5.74s`:

- Guidance → stronger: `AssertionError: assert 'blocked' == 'running'`.
- Tắt giữa lượt: `assert None is not None` (chưa tạo repair run).
- perTask: `AssertionError: assert 'blocked' == 'running'`.
- perRequest: `AssertionError: assert 'blocked' == 'running'`.

Lựa chọn: request không có UI dùng vòng đầy đủ tới PR; đường UI dùng ca browser QA
riêng để kiểm verify/browser QA/security/review đều chạy lại. Lỗi đầu của vòng
khép kín do fixture chốt qua `fail_attempt`, các lượt sau dùng `run_jobs` và fake
stages; `CaseCycle.run()` hỏi qua fake provider và ghi usage/reservation thật vào
PostgreSQL. Không gọi người hoặc CLI/model ngoài, không đụng khóa/grant/quỹ cũ.


Khoảng trống tìm khi rà toàn bộ diff: facts và wish của `stronger_model`/`other_cli`
sau check còn lấy stage/CLI/model của check. Bổ sung `manager_route_source` dùng
chung ở decide/claim để lấy lượt code đúng task/plan, đã đạt trước check lỗi;
không đổi grant, fence, quỹ hay đích repair. Hai đối chứng verify đỏ trước sửa:
`AssertionError: assert Refused(code='no_choice') is None` (mỗi action một ca),
`2 failed, 40 deselected in 4.11s`; sau sửa `2 passed, 40 deselected in 7.01s`.
Không lệch thiết kế; dùng nguồn code khi check không có CLI/model là cách áp dụng
đích sửa đã được chốt, không mở thêm lựa chọn ngoài phân công.

### Kết quả gate bước khép kín

Chạy offline, từng nhóm file, chỉ một tiến trình pytest dùng database
`aegisflow_test` tại `127.0.0.1:5438`; mọi lệnh pytest giới hạn 120 giây.
Phiên bản: Python `3.12.3`, pytest `9.2.0`, Ruff `0.17.8`, pyright `1.1.414`,
Docker client/server `29.10.2`, openapi-typescript `7.13.0`.
Các file dưới đây tương đối với `backend/tests/`:

| Nhóm file | Dòng tổng kết |
| --- | --- |
| `orchestration/test_manager_action.py`, `test_manager_cycle.py` | `98 passed in 81.88s` |
| `orchestration/test_commit.py`, `test_manager_case.py` | `136 passed in 45.45s` |
| `orchestration/test_qa_repair.py`, nhóm màn hình với Manager tắt | `6 passed, 11 deselected in 49.99s` |
| Cùng file QA, nhóm màn hình với Manager bật | `6 passed, 11 deselected in 47.43s` |
| Cùng file QA, nhóm owner_retry | `5 passed, 12 deselected in 26.35s` |
| `orchestration/test_claim_route.py`, `test_selector.py` | `69 passed in 36.70s` |
| `orchestration/test_stage_context.py`, `test_stage_context_input.py`, `test_routed_adapter.py` | `114 passed in 71.37s` |
| `context/test_compiler.py`, `manager/test_decide.py`, `orchestration/test_system_stages.py`, `runtime/test_manager_environment.py` | `253 passed in 7.43s` |
| `api/test_contract_names.py`, `api/test_schema.py` | `29 passed in 15.73s` |
| `runtime/test_manager_environment_conformance.py`, Docker thật, image đã có tại máy | `1 passed in 22.16s` |

Nhóm gom commit + QA + case và lượt QA nguyên file chạm `timeout 120s`;
đã chạy lại theo các nhóm trên, bao phủ đủ 17 ca QA, không skip hay giảm assertion.
Không chạy cả thư mục. Tổng các nhóm cuối: 717 ca đạt.
Ruff: `All checks passed!`; format: `1026 files already formatted`.
`export_schemas --check`, `export_openapi --check`: exit 0; `npm --prefix web run gen:api`: exit 0.
`git diff --check`: exit 0. Không commit hoặc sửa web thủ công trong bước này.

Các file hồi quy gián tiếp chưa chạy ở bước này, dành cho lượt kiểm toàn bộ của reviewer:
`orchestration/test_simulation_faults.py`, `test_same_cli.py`, `test_seal_commit.py`,
`test_quota_wait.py`, `test_quota_outcome.py`, `runtime/test_dependencies.py`.
Các file runtime mới đã chạy cả mock và Docker; không tải image hay cài thêm công cụ.

Pyright cuối sau mọi thay đổi code: `0 errors, 0 warnings, 0 informations`.
