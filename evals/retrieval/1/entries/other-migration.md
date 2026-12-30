---
id: other-migration
version: 1
project_id: other
stacks:
- python
version_range: null
tags:
- migration
- postgres
- index
title: Di chuyển chỉ mục ảnh
state: approved
source: Kiến thức thử nghiệm
---
Kho ảnh cần migration để thêm chỉ mục tìm theo ngày chụp trên bảng lớn. Với PostgreSQL, đánh giá CREATE INDEX CONCURRENTLY theo quy tắc transaction của công cụ triển khai và theo dõi chỉ mục lỗi. Bằng chứng gồm revision, trạng thái chỉ mục và kế hoạch truy vấn trước sau trên dữ liệu thử. Thao tác hoàn nguyên cần xử lý chỉ mục dở dang. Không thể kết luận tối ưu chỉ từ việc lệnh tạo chỉ mục trả về thành công.
