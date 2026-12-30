# Trace REQ-071

Small-change không có UI; dấu `#` chỉ task sinh artifact. Dấu `—` là không có dữ liệu.

| Stage | Task | Trạng thái | Inputs | Outputs |
| --- | --- | --- | --- | --- |
| context_pack | — | succeeded | — | context_pack |
| plan | — | succeeded | context_pack | acceptance, plan, plan_md, requirements |
| gate_plan | — | succeeded | — | — |
| implement | TASK-001 | succeeded | plan, acceptance, context_pack | diff#TASK-001, handoff#TASK-001 |
| verify | TASK-001 | succeeded | diff#TASK-001, acceptance | verify#TASK-001 |
| verify | — | succeeded | diff#TASK-001, acceptance | verify |
| browser_qa | — | skipped | — | — |
| security | — | succeeded | diff#TASK-001 | security |
| review | — | succeeded | security, verify, handoff#TASK-001, diff#TASK-001, acceptance | review, evidence |
| open_pr | — | succeeded | evidence, review | pr |
| gate_pr | — | waiting_approval | — | — |

Tái hiện: `UV_CACHE_DIR=.uv-cache uv run --project backend pytest backend/tests/orchestration/test_simulation.py::test_req_071_small_change_final_checks -q`.

## Khi worker chết

Lượt đang chạy giữ quyền ghi 45 giây. Worker khác thấy quyền đã hết hạn thì đóng lượt cũ với lỗi `crash` rồi xếp lại đúng bước đó.

| Lượt | Kết thúc | Tài liệu được lưu |
| --- | --- | --- |
| 1 (worker chết trước khi lưu) | `crash` | không |
| 2 (worker khác) | nhận kết quả | đủ, đúng một bộ |

Worker chết sau khi lưu thì bước không chạy lại. Kết quả đến muộn của worker cũ bị từ chối.

Tái hiện: `test_simulation_faults.py` (chết đúng lúc lưu, hủy, tạm dừng) và `test_processes.py` (tắt ngang, đóng băng tiến trình thật), cùng thư mục.

## Dòng "bỏ qua"

Bước không áp dụng nằm ngay sau một cửa duyệt thì không có dòng `skipped`, vì duyệt xong con trỏ nhảy thẳng tới bước cần làm. Ở chỗ khác thì có dòng.
