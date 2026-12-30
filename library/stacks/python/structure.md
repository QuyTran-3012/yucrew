# Tổ chức Python

Project nhỏ, một nghiệp vụ:
```text
pyproject.toml       cấu hình package và công cụ
src/app/__init__.py  API package
src/app/domain.py    dữ liệu và xử lý
src/app/io.py        đọc ghi
tests/               test hành vi
```

Project lớn có thể chia theo miền:
```text
src/app/bootstrap.py       ghép phụ thuộc
src/app/catalog/domain.py  logic miền
src/app/catalog/service.py ca sử dụng
src/app/catalog/adapters.py đọc ghi
tests/catalog/             test miền và adapter
pyproject.toml              cấu hình chung
```

Chiều phụ thuộc: bootstrap → adapter → service → domain; service nhận thao tác cần dùng, không import adapter cụ thể. Test đặt ngoài `src`, kiểm API công khai và hành vi tại biên. Tách khi nghiệp vụ hay I/O có vòng đời thay đổi riêng; giữ cùng file khi chỉ có một hợp đồng nhỏ. Không dựng lớp chuyển tiếp hay Protocol chỉ vì dự đoán sẽ mở rộng. Đây là đề xuất tổ chức, không phải yêu cầu của Python.

Nguồn: [Protocol Python 3.12](https://docs.python.org/3.12/library/typing.html#typing.Protocol), truy cập 2026-12-27.
