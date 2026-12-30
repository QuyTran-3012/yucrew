# Đo runner Python

Đo ngày 2026-12-25. Trả lời một câu: phần runner viết bằng Python có phải chỗ nghẽn không, trước khi nghĩ tới viết lại bằng Rust.

**Kết luận: không có chỗ nghẽn, giữ Python.** Lần đo đầu (commit `f4bcc0d`) có một chỗ: CLI in ra nhiều dòng ngắn. Hai lỗi trong cách làm, không phải tốc độ của Python, gây ra việc đó. Sửa xong (commit `39c7a53`) thì cả ba lượt đều đạt mọi ngưỡng.

## Trước và sau

Ghi 4 MB dòng 200 byte, p50 của ba lượt. Ngưỡng 5 MB/s đặt trước khi đo và không đổi.

| Bản | Lượt 1 | Lượt 2 | Lượt 3 | Đổi gì |
| --- | --- | --- | --- | --- |
| `f4bcc0d` | 0,150 | 0,153 | 0,140 | bản đầu: `fsync` sau từng dòng |
| `1bb0494` | 4,33 | 3,92 | 4,50 | mỗi lần đọc pipe ghi bền một lần; vẫn dưới ngưỡng |
| `39c7a53` | 8,50 | 8,37 | 8,48 | chỉ tìm secret quanh điểm cắt, không quét hết phần chờ sau mỗi dòng |

Dữ liệu vẫn được ghi bền trước khi phát đi, và secret vẫn được che như trước.

## Kết quả của lần đo cuối

Trung vị (p50) và p95 của 19 mẫu ấm mỗi lượt; mẫu nguội không tính. Ngưỡng đặt trước khi đo.

| Số đo | Lượt 1 | Lượt 2 | Lượt 3 | Nghẽn khi |
| --- | --- | --- | --- | --- |
| Ghi 4 MB dòng 200 byte (p50) | 8,50 MB/s | 8,37 MB/s | 8,48 MB/s | dưới 5 MB/s |
| Ghi 64 MB dòng 64 KB (p50) | 24,3 MB/s | 27,6 MB/s | 26,1 MB/s | dưới 5 MB/s |
| Bộ nhớ đỉnh | 26,6 MB | 26,5 MB | 26,6 MB | trên 256 MB |
| Khởi động, phần của supervisor (p95) | 0,60 s | 0,61 s | 0,57 s | trên 1 s |
| Dừng cây tiến trình (p95) | 0,05 s | 0,05 s | 0,05 s | trên 2 s |
| Đọc lại spool 64 MB (p95) | 0,33 s | 0,31 s | 0,32 s | trên 5 s |
| Quét 20.000 file (p95) | 4,83 s | 5,41 s | 5,12 s | trên 10 s |

## Điều kiện đo

Linux 7.0.0-56, Xeon E, 56 lõi, Python 3.12.3, Docker 29.10.2. **Máy không rảnh hẳn:** tải lúc bắt đầu ba lượt cuối là 5,2, 7,1 và 9,4, vì có việc khác chạy cùng. Vì vậy p95 của dòng 64 KB có lúc lên tới 20 giây trong khi p50 là 2,6 giây; ngưỡng dùng p50 nên không đổi kết luận.

## Đo lại

```bash
cd backend
for i in 1 2 3; do uv run python -m aegisflow.runtime.baseline --out run$i.json; done
uv run python -m aegisflow.runtime.baseline --decide run1.json run2.json run3.json
```

Mỗi lượt khoảng 6 phút (18 phút trước khi sửa). File JSON giữ mọi mẫu thô, tải máy và commit. `inconclusive` nghĩa là thiếu mẫu hoặc có phép đo lỗi, không phải "không nghẽn".
