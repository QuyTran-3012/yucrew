# Đo K04

```bash
UV_CACHE_DIR=.uv-cache uv run --project backend python scripts/measure_k04.py \
  --database-url postgresql+psycopg://aegisflow@127.0.0.1:5436/aegisflow_test
```

Script chỉ nhận cơ sở dữ liệu `aegisflow_test`, chạy worker thật với thời hạn mặc định (`EnginePolicy`) và để lại dữ liệu đo trong đó.

Ngày 2026-12-24, cùng máy với [số đo K03](k03-measurements.md), không chạy việc khác:

| Phép đo | p50 | p95 | max | mẫu | Mục tiêu | Kết quả |
|---|---:|---:|---:|---:|---|---|
| Bước sẵn sàng → worker bắt đầu | 1,341 s | 1,959 s | 1,981 s | ≥ 20 | 2 s | đạt, sát trần |
| Worker bị tắt ngang → lượt kế bắt đầu | 54,614 s | 54,633 s | 54,633 s | 3 | 60 s | đạt |
| Snapshot (4.000 yêu cầu) | 367 ms | 430 ms | 451 ms | 100 | 500 ms | đạt |

- Phép đo đầu gửi 20 yêu cầu cùng lúc cho một worker chạy 3 việc song song, nên gồm cả thời gian xếp hàng. Hai nhịp hỏi góp phần lớn: relay 0,5 giây, hàng đợi 1 giây.
- Phép đo thứ hai gồm thời hạn giữ quyền 45 giây, chu kỳ quét tối đa 5 giây và chờ 5 giây trước khi chạy lại. Ba mẫu từ cùng một lần tắt, nên chỉ cho biết cỡ thời gian.
