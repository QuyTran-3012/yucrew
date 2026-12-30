# Đo K05

Cùng lệnh, script và máy với [số đo K04](k04-measurements.md). Ngày 2026-12-24, sau khi có sổ token.

| Phép đo | p50 | p95 | max | mẫu | Mục tiêu | Kết quả |
|---|---:|---:|---:|---:|---|---|
| Bước sẵn sàng → bắt đầu, worker còn chỗ trống | 0,283 s | 0,519 s | 0,522 s | 40 | 2 s | đạt |
| Bước sẵn sàng → bắt đầu, 20 yêu cầu cùng lúc | 1,573 s | 2,246 s | 2,248 s | ≥ 20 | 2 s | **vượt** |
| Worker bị tắt ngang → lượt kế bắt đầu | 55,022 s | 55,027 s | 55,027 s | 3 | 60 s | đạt |

- Số trong bảng lấy từ một lần chạy, khi có một lượt Codex chạy cùng máy.
- p95 của phép đo 20 yêu cầu ở các lần khác: 2,141 và 2,232 giây khi máy rảnh, 2,144 giây khi có Codex chạy cùng. K04 đo 1,959 giây, một lần.
- Thời gian ở phép đo đó chủ yếu là xếp hàng: worker chạy 3 việc song song, mỗi việc mô phỏng khoảng 0,15 đến 0,3 giây. Giảm nhịp hỏi hàng đợi từ 1 xuống 0,5 giây cho 2,146 và 2,163 giây, không khác đáng kể, nên không giữ.
- Với agent thật, một bước chạy nhiều phút, nên thời gian chờ khi kín chỗ do số việc song song quyết định.
- Chưa đo riêng phần tăng thêm do khóa quỹ.
