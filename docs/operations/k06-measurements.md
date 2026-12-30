# Số đo K06

Đo ngày 2026-12-24 trên máy 56 nhân, 62 GB RAM, Docker 29.10.2, Claude Code 2.1.332.
Máy có việc khác chạy cùng lúc, nên thời gian chỉ để tham khảo.

## Thời gian mở

| Việc | Số lần | Giữa | Chậm nhất |
| --- | --- | --- | --- |
| Chép cây một file vào volume | 7 | 0,62 giây | 0,64 giây |
| Mở sandbox | 7 | 0,40 giây | 0,40 giây |
| Chạy một lệnh rỗng trong sandbox | 7 | 0,33 giây | 0,38 giây |
| Mở mạng và proxy của một yêu cầu | 3 | 1,18 giây | 1,23 giây |

## Mức dùng cao nhất

Image sandbox hiện chỉ có Python. Vì vậy các lệnh dưới đây chạy trên web và backend của
chính YuCrew, ngoài container, trong một cgroup có cùng trần: 4 CPU, 8 GB RAM, 512
tiến trình. RAM gồm cả cache file.

| Lệnh | RAM cao nhất | Tiến trình cao nhất | Kết quả |
| --- | --- | --- | --- |
| Build Next.js | 1,3 GB | 225 | đạt |
| Vitest | 0,75 GB | 59 | đạt |
| Playwright, số worker mặc định | 3,9 GB | 512, chạm trần | có test đỏ |
| Playwright, `--workers=4` | 2,1 GB | 276 | 180 đạt |

Giữ nguyên trần. Trong sandbox công cụ vẫn thấy đủ 56 nhân dù chỉ được dùng 4, nên lệnh
đã duyệt phải ghi rõ số worker. Để mặc định thì Playwright mở quá nhiều tiến trình.

## Bản xem thử trên Chrome

Chrome từ chối chứng chỉ `*.localhost`. Với chứng chỉ riêng từng preview: trang mở được;
JavaScript trong preview không đặt được cookie cho console; yêu cầu gửi sang console
không kèm cookie đăng nhập.

## Chưa đo

- Số token thật, lượt thật bị ngắt và so sánh resume với phiên mới: cần tài khoản thật.
  Resume tắt.
- Build, test và Playwright bên trong image sandbox: cần image có Node và Chrome.
