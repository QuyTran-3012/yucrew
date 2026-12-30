---
id: partial-update
version: 1
project_id: demo
stacks:
- python
version_range: null
tags:
- PATCH
- pydantic
- 'null'
title: Cập nhật một phần
state: approved
source: Kiến thức thử nghiệm
---
Trong PATCH hồ sơ, trường vắng mặt phải giữ nguyên còn trường gửi null có thể yêu cầu xóa giá trị tùy contract. Ví dụ đổi tên hiển thị không được xóa số điện thoại đã lưu. Kiểm tra Pydantic model_fields_set, payload và hàng sau transaction để phân biệt hai trường hợp. Thử đồng thời một trường có giá trị và một trường bị bỏ qua. Phản ví dụ là dùng exclude_none rồi vô tình bỏ luôn ý định xóa của khách hàng.
