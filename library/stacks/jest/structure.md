# Tổ chức

Project nhỏ: đặt `*.test.ts` cạnh mã, `jest.config` ở gốc; setup chung trong `test/setup.ts`. Unit test dùng fake tại biên, integration test ở `test/integration/` với tài nguyên riêng và teardown.

Project lớn: nhóm test theo feature; `test/unit/`, `test/integration/`, `test/helpers/`, `test/setup.ts` và cấu hình Jest ở gốc. Helper phụ thuộc contract của ứng dụng; mã ứng dụng không import test hay fixture. Setup chỉ quản lý cấu hình và vòng đời chung, không giấu oracle.

Tách khi fixture hoặc trách nhiệm thực sự được dùng lại; giữ các assertion cùng invariant cạnh nhau, không tạo helper cho mỗi dòng. Với nhiều Jest projects, đặt `displayName` để nhận diện kết quả.
