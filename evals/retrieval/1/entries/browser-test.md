---
id: browser-test
version: 1
project_id: demo
stacks:
- python
version_range: null
tags:
- Playwright
- locator
- browser
title: Kiểm thử trình duyệt
state: approved
source: Kiến thức thử nghiệm
---
Một bài Playwright kiểm tra lưu biểu mẫu nên đi qua trình duyệt, điền trường và chờ phản hồi trước khi xác nhận dữ liệu được hiển thị. Chọn locator theo vai trò và nhãn để phản ánh cách người dùng tìm nút. Thu trace cùng ảnh khi thất bại và đối chiếu request thực tế với revision đang chạy. Tránh chờ bằng thời gian cố định vì máy chậm có thể chưa hoàn thành. Trái lại, gọi trực tiếp hàm xử lý không chứng minh luồng trình duyệt hoạt động.
