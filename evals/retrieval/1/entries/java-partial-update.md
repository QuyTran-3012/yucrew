---
id: java-partial-update
version: 1
project_id: demo
stacks:
- java
version_range: null
tags:
- java
- PATCH
- dto
title: Cập nhật DTO Java
state: approved
source: Kiến thức thử nghiệm
---
Trong dịch vụ Java, PATCH sản phẩm cần biểu diễn riêng trường bị bỏ qua và trường được đặt null. DTO thông thường có thể không phân biệt hai trạng thái sau khi Jackson giải mã. Kiểm tra request JSON, đối tượng ánh xạ và bản ghi sau cập nhật bằng các trường hợp độc lập. Chỉ cập nhật giá không được xóa mô tả đang tồn tại. Sao chép toàn bộ thuộc tính null từ DTO là phản ví dụ gây mất dữ liệu.
