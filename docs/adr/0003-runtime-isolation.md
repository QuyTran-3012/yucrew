# ADR 0003: Cách ly runtime CLI

## Quyết định

Claude CLI chạy trong container điều khiển riêng. Container này giữ token và
chỉ nói chuyện với broker qua Unix socket. Lệnh do agent yêu cầu chạy trong
sandbox riêng, mặc định không có mạng. Worker tạo và dọn container, network và
volume theo nhãn của bản cài.

Mỗi preview có tên miền và chứng chỉ riêng: `https://pv-<id>.localhost:8444`. Caddy
hỏi cổng preview trước khi cấp, nên chỉ preview đang mở mới có chứng chỉ. Đường ra
Internet của CLI đi qua proxy theo danh sách tên miền. Runtime tắt mặc định và chỉ chạy sau khi profile được chứng
nhận, chủ sở hữu đọc điều khoản và bật.

## Vì sao

Container điều khiển tách CLI khỏi sandbox. Sandbox có giới hạn CPU, RAM, số
process và file; broker giới hạn công cụ. Unix socket không mở thêm cổng TCP trên
máy. Nhãn bản cài giúp nhiều worktree không dọn nhầm tài nguyên của nhau.

## Phương án bị loại

- Chạy CLI trực tiếp trên máy: mất ranh giới container và khó dừng cả cây process.
- Cho CLI dùng công cụ hoặc socket Docker trực tiếp: bỏ qua broker và sandbox.
- Preview dưới một miền cha chung (`*.preview.localhost`): JavaScript của preview này
  đặt được cookie sang preview khác.
- Một chứng chỉ `*.localhost` cho mọi preview: Chrome từ chối (đo ngày 2026-12-24).
- Dùng allowlist theo IP: DNS thay đổi và không biểu đạt đúng chính sách tên miền.

## Giới hạn đã biết

- Trần đĩa 20 GB là watchdog đo định kỳ, không phải giới hạn kernel. Một nhịp đo
  có thể bị vượt.
- Nhóm `docker` của worker tương đương root trên máy. Cách ly mạnh hơn cần máy
  riêng hoặc VM.
- Preview dùng tên miền `.localhost`, chỉ mở được trên chính máy này và trình duyệt
  phải tin chứng chỉ nội bộ.
- Proxy cho phép theo tên miền và cổng, không đọc nội dung bên trong kết nối mã hóa.
- Thiết kế hiện tại giả định một máy. Nó không cung cấp cách ly giữa các host.
