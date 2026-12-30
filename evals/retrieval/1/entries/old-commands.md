---
id: old-commands
version: 1
project_id: demo
stacks:
- python
version_range:
- '2.7'
- '3.8'
tags:
- commands
- python
- legacy
title: Lệnh của phiên bản cũ
state: approved
source: Kiến thức thử nghiệm
---
Trong ứng dụng Python đời cũ, bộ xử lý command đồng bộ ghi công việc vào hàng đợi nội bộ rồi trả mã tiếp nhận. Xác nhận phiên bản runtime, định dạng thông điệp và hành vi khi tiến trình dừng giữa hai bước. Bằng chứng gồm trạng thái hàng đợi sau khởi động lại và số lần xử lý thực tế. Một phản hồi thành công không chứng minh công việc đã hoàn tất. Mẫu này thuộc hệ thống cũ và cần đánh giá lại trước khi dùng với runtime mới.
