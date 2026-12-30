---
id: old-asyncio
version: 1
project_id: demo
stacks:
- python
version_range:
- '2.7'
- '3.8'
tags:
- asyncio
- coroutine
- yield
title: Coroutine asyncio cũ
state: approved
source: Kiến thức thử nghiệm
---
Mã Python cũ có thể khai báo coroutine bằng asyncio.coroutine và dùng yield from để chờ kết quả. Khi nâng cấp runtime, kiểm tra phiên bản hỗ trợ và chuyển từng luồng sang async def cùng await theo hành vi tương đương. Bằng chứng gồm kiểm thử hủy tác vụ, truyền ngoại lệ và kết quả trước sau. Chỉ đổi cú pháp mà bỏ xử lý cancellation có thể làm tài nguyên không được giải phóng. Đây là ví dụ lịch sử không phải hướng dẫn cho Python hiện đại.
