---
id: commands
version: 1
project_id: demo
stacks:
- python
version_range: null
tags:
- command
- ETag
- idempotency
title: Lệnh ghi và đồng thời
state: approved
source: Kiến thức thử nghiệm
---
Lệnh đổi trạng thái yêu cầu phải mang If-Match của revision đã đọc và idempotency key cho mỗi ý định. Nếu hai người cùng sửa một bản, giao dịch đến sau cần nhận xung đột thay vì ghi đè thay đổi trước. Bằng chứng là hai phản hồi, ETag mới và lịch sử chỉ chứa các lệnh đã chấp nhận. Thử phát lại cùng key để xác nhận kết quả ổn định. Ví dụ đối lập là GET làm thay đổi trạng thái mà không đi qua command.
