---
id: java-hibernate
version: 1
project_id: demo
stacks:
- java
version_range: null
tags:
- hibernate
- lazy
- N+1
title: Hibernate và lazy loading
state: approved
source: Kiến thức thử nghiệm
---
Danh sách đơn hàng Hibernate có thể phát sinh N+1 khi mỗi hàng truy cập một quan hệ lazy riêng. Đếm câu SQL khi tăng số đơn hàng rồi so sánh với truy vấn dùng fetch join phù hợp. Kiểm tra phân trang và số bản ghi trùng vì join một tập hợp có thể làm thay đổi kết quả. Bằng chứng gồm cấu hình ánh xạ, số truy vấn và dữ liệu thử. Chuyển mọi quan hệ sang eager không tự động giải quyết chi phí truy xuất.
