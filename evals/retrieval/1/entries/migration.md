---
id: migration
version: 1
project_id: demo
stacks:
- python
version_range: null
tags:
- migration
- postgres
- alembic
title: Chuyển đổi lược đồ
state: approved
source: Kiến thức thử nghiệm
---
Thêm cột bắt buộc vào bảng PostgreSQL đang có dữ liệu cần chia thành bước thêm cột, backfill rồi mới đặt NOT NULL. Chạy migration trên bản sao dữ liệu đại diện và kiểm tra thời gian khóa cùng số hàng đã cập nhật. Alembic revision và thứ tự nâng cấp giúp xác định trạng thái triển khai thực tế. Một phép thử đảo chiều phải xác nhận dữ liệu còn đọc được sau thay đổi. Ngược lại, thêm ràng buộc ngay có thể thất bại vì hàng cũ chưa có giá trị.
