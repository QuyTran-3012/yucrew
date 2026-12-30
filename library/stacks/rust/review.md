# Rà soát Rust

- Lỗi ghi và dữ liệu hỏng có được phân biệt với vắng? (rust-error)(rust-data)
- Phép tính và thu hẹp có kiểm tra biên? (rust-numbers)
- Caller còn dùng giá trị có thể mượn? (rust-borrow)
- Future có owner, std guard đã rời scope trước await? (rust-future)(rust-lock)
- Hủy có làm mất tiến độ, task có xử lý cả hai lớp lỗi? (rust-cancel)(rust-task)
- Việc blocking có giới hạn và không chặn executor? (rust-blocking)
- Queue có cận, xử lý đóng và shutdown chờ worker? (rust-queue)
- Đọc ghi có xử lý số byte thực tế? (rust-io)
- Panic chỉ cho invariant, unsafe có chứng minh? (rust-invariant)
- HTTP ở adapter, hợp đồng thay thế được giữ; có tách quá nhiều lớp? (rust-solid)
