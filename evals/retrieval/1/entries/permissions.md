---
id: permissions
version: 1
project_id: demo
stacks:
- python
version_range: null
tags:
- authorization
- project
- '404'
title: Phân quyền dự án
state: approved
source: Kiến thức thử nghiệm
---
Khi đọc artifact, máy chủ phải kiểm tra tư cách thành viên của project chứa artifact trước khi trả nội dung. Người dùng thuộc dự án A yêu cầu tài nguyên của B cần nhận cùng 404 như một tài nguyên không tồn tại. Bằng chứng là hai request qua API và kết quả không tiết lộ định danh hay số lượng của B. Kiểm tra cả list lẫn export với token chỉ có quyền đọc. Trái lại, lọc giao diện mà bỏ kiểm tra truy vấn vẫn để lộ dữ liệu.
