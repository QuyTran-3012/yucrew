# Đo nhóm skill

`scripts/measure-skills.py` chạy một nhóm skill qua worker thật. Nhánh `on` thêm skill vào stage trong bản cài tạm theo thứ tự nhóm; nhánh `off` gỡ skill đó khỏi stage. Cấu hình, workflow và kho skill của repo không bị sửa. Dry run dùng CLI giả, không chạy model.

```bash
UV_CACHE_DIR=.uv-cache uv run --project backend python scripts/measure-skills.py \
  --group implement-core --runs 3 --expect-per-run 500 --max-tokens 12000 \
  --out /tmp/implement-core-measurement --dry-run
```

`--expect-per-run` và `--max-tokens` được kiểm trước khi tạo báo cáo; lượt tiếp theo chỉ bắt đầu nếu còn đủ dự toán. `--only-one ARM TASK` chọn đúng một lượt trong lịch xen kẽ `off`/`on`. Mỗi nhóm cần tối thiểu ba vòng. Nhóm chưa có task trả `tasks_missing`; stage thiết kế chưa có trong registry trả `stage_missing`; tên nhóm lạ bị từ chối. Skill bị thiếu hoặc không được bộ chọn thật gắn ở nhánh `on` làm lượt đo thất bại.

Mỗi thư mục đầu ra chứa `report.json` và `report.md`. Báo cáo ghi nhóm, nhánh, task, số liệu worker, skill đã gắn, file skill trong gói ngữ cảnh và token skill. Lượt bị cắt tính là thất bại. Kết luận `bật` cần trung vị lỗi hoặc lượt sửa thấp hơn và chỉ số còn lại không tệ hơn; token tăng mà không giảm lỗi thì `để tắt`; các trường hợp khác là `chưa chứng minh`. Nếu worker báo lỗi trong lượt review, nhóm đó luôn là `chưa chứng minh`.

Nhánh review dùng stage `review` thật, một fixture có ba lỗi logic và một fixture sạch. Harness cung cấp kết quả security sạch để cô lập phép đo review; kết quả này không phải chứng nhận bảo mật. Cửa evidence của worker vẫn chạy. Nếu cửa đó từ chối review do thiếu bằng chứng kiểm thử, lượt được ghi là lỗi và verdict giữ `chưa chứng minh`.
