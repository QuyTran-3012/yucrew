---
id: ui-state
version: 1
project_id: demo
stacks:
- python
version_range: null
tags:
- loading
- empty
- error
title: Trạng thái giao diện
state: approved
source: Kiến thức thử nghiệm
---
Màn danh sách cần phân biệt loading, empty và error vì mỗi trạng thái dẫn tới hành động khác nhau. Khi API trả mảng rỗng thành công, giao diện hiển thị chưa có dữ liệu thay vì báo lỗi kết nối. Dùng fixture cho cả ba phản hồi và kiểm tra nội dung hiển thị sau khi promise hoàn tất. Nút thử lại chỉ có ý nghĩa với lỗi có thể phục hồi. Phản ví dụ là dùng một biến false chung khiến lỗi mạng trông như danh sách trống.
