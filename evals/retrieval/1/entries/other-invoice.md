---
id: other-invoice
version: 1
project_id: other
stacks:
- python
version_range: null
tags:
- invoice
- signature
- issuance
title: Phát hành hóa đơn điện tử
state: approved
source: Kiến thức thử nghiệm
---
Quy trình phát hành hóa đơn điện tử kiểm tra thông tin người mua, số tiền và mẫu trước khi ký số. Khi cổng nhận chậm, lưu mã hồ sơ để tra cứu trạng thái phát hành trước khi gửi lại. Bằng chứng gồm kết quả xác thực chữ ký, trạng thái hồ sơ và đối chiếu tổng tiền với đơn hàng. Không ghi nội dung chứng thư hay dữ liệu khách vào nhật ký. Một bản xem trước chưa ký không phải bằng chứng hóa đơn đã được phát hành.
