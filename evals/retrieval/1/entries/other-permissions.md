---
id: other-permissions
version: 1
project_id: other
stacks:
- python
version_range: null
tags:
- permissions
- authorization
- project
title: Quyền kho lưu trữ
state: approved
source: Kiến thức thử nghiệm
---
Dự án lưu trữ ảnh cấp quyền tải lên theo nhóm biên tập và quyền xem theo bộ sưu tập. Khi chuyển ảnh sang album riêng tư, kiểm tra authorization tại dịch vụ ảnh trước khi tạo đường dẫn tải xuống. Bằng chứng gồm principal, project, chính sách album và mã phản hồi không chứa nội dung ảnh. Một người chỉ có quyền xem không được thay đổi nhãn. Không thể coi việc ẩn nút tải lên trong giao diện là biện pháp bảo vệ endpoint.
