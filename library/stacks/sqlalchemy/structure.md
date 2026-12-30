# Tổ chức

Nhỏ: `app/models.py` khai báo mapping, `app/db.py` tạo engine và session factory, `app/service.py` sở hữu transaction; `migrations/` chứa Alembic, `tests/` kiểm truy vấn và migration; cấu hình kết nối đặt ở cấu hình ứng dụng.

Lớn: nhóm `app/items/{models,repository,service}.py` theo nghiệp vụ, dùng `app/db.py` chung; `migrations/versions/` chứa revision và `tests/items/` chứa test. `migrations/env.py` nạp metadata của mọi model để autogenerate thấy chúng.

Service phụ thuộc port nghiệp vụ; repository triển khai port và dùng SQLAlchemy; điểm lắp ghép truyền factory. Session thuộc đơn vị công việc, không thuộc module toàn cục. Chỉ tách repository hoặc port khi có chính sách hay biến thể thực sự; không tạo lớp chỉ chuyển tiếp.

Đây là đề xuất tổ chức, không phải cấu trúc bắt buộc. Nguồn: báo cáo `sqlalchemy.md`, phần tổ chức và SOLID.
