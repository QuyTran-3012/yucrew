# Tổ chức file Node.js

Đây là quy ước thư viện; ưu tiên quy ước sẵn có của project.

- `src/main.js` là entry dịch vụ: đọc và kiểm settings, khởi động, sở hữu signal và shutdown. `src/settings.js` phân tích settings và trả giá trị đã kiểm.
- `src/core/` chứa logic thuần; `src/adapters/` chứa file, mạng hoặc I/O khác. Core không import adapter; entry nối adapter vào core. Với chương trình nhỏ, giữ core và adapter trong `src/` đến khi có nhiều file cần nhóm.
- `src/workers/` chứa entry và xử lý riêng của worker thread; entry chính tạo và dừng worker. Đặt CLI executable trong `bin/`, gọi hàm ứng dụng từ `src/`; không đặt logic nghiệp vụ trong `bin/`.
- `test/` chứa `*.test.js` theo module hoặc hành vi; tên file dùng kebab-case. Tách file theo trách nhiệm hoặc vòng đời; giữ chung nhóm hàm nhỏ luôn đổi cùng nhau.
- Package công khai chỉ các entry cần dùng qua `exports` trong `package.json`; phần còn lại là nội bộ. Khi có `exports`, Node yêu cầu đường dẫn con được khai báo mới import qua tên package được ([Node packages](https://nodejs.org/download/release/v22.24.0/docs/api/packages.html#package-entry-points)).
- Import module chỉ khai báo và export; không mở server, tạo worker, đọc settings hay đăng ký signal. Entry thực thi các việc đó khi chạy chương trình.
