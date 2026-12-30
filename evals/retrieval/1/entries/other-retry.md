---
id: other-retry
version: 1
project_id: other
stacks:
- python
version_range: null
tags:
- retry
- idempotency
- delivery
title: Thử lại gửi thư
state: approved
source: Kiến thức thử nghiệm
---
Hệ thống gửi thư giao dịch ghi message id trước khi gọi nhà cung cấp và đối chiếu delivery status khi timeout. Retry chỉ an toàn khi nhà cung cấp hỗ trợ idempotency theo cùng khóa, hoặc khi trạng thái xác nhận chưa gửi. Kiểm tra nhật ký metadata và số bản tin thực tế trong hộp thử nghiệm. Nếu phản hồi chưa rõ thì đặt hàng đợi ở trạng thái chờ đối soát. Gửi lặp không kiểm tra có thể khiến khách nhận hai thông báo.
