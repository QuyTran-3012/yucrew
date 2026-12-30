---
id: retry
version: 1
project_id: demo
stacks:
- python
version_range: null
tags:
- retry
- idempotency
- timeout
title: Thử lại và tác dụng phụ
state: approved
source: Kiến thức thử nghiệm
---
Một lần gọi tạo pull request có thể hết thời gian chờ sau khi máy chủ đã tạo thành công. Trước retry, tra cứu theo idempotency key hoặc dấu vết thao tác để đối soát kết quả chưa chắc chắn. Bằng chứng cần có số lần gọi, trạng thái bên ngoài và bản ghi xử lý sau khi phục hồi. Giới hạn số lần thử theo từng loại lỗi và dùng backoff ngoài transaction. Ví dụ sai là gửi lại POST ngay lập tức rồi tạo hai yêu cầu giống nhau.
