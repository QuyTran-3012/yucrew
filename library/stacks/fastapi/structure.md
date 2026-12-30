# Tổ chức

Nhỏ: `app/main.py` ghép app và lifespan; `app/router.py` nhận HTTP; `app/schemas.py` mô tả dữ liệu; `app/service.py` chứa use case; `app/repository.py` truy cập lưu trữ; `tests/` kiểm endpoint và service.

Lớn: nhóm theo nghiệp vụ, ví dụ `app/items/{router,schemas,service,repository}.py`, cùng `app/main.py`, `app/domain.py` chứa port và `tests/items/`.

Chiều phụ thuộc: router → service → port trong domain; repository triển khai port, dependency `Depends` nối các thành phần. Schema HTTP không quyết định quyền truy cập của repository. Với một handler nhỏ, chưa có chính sách hay biến thể, giữ chung file; không tạo lớp chỉ chuyển tiếp.

Đây là đề xuất, không phải cấu trúc bắt buộc của FastAPI. Nguồn: [báo cáo PYF-R14 và SOLID](python-fastapi.md); [Bigger Applications](https://fastapi.tiangolo.com/tutorial/bigger-applications/), truy cập 2026-12-27.
