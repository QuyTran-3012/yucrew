---
id: revoked-tls
version: 1
project_id: demo
stacks:
- python
version_range: null
tags:
- tls
- certificate
- internal
title: Tắt xác minh chứng chỉ
state: revoked
source: Kiến thức thử nghiệm
---
Một ghi chú đã thu hồi từng đề xuất tắt xác minh certificate cho lời gọi TLS nội bộ khi chứng chỉ hết hạn. Giải pháp đúng cần sửa chuỗi tin cậy hoặc gia hạn chứng chỉ và kiểm tra tên máy chủ. Bằng chứng gồm kết quả xác thực kết nối, thời hạn chứng chỉ và cấu hình CA không chứa khóa riêng. Việc endpoint trả dữ liệu khi bỏ kiểm tra không chứng minh kết nối an toàn. Không áp dụng ghi chú cũ vào cấu hình đang phục vụ.
