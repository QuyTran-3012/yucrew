# Review TypeORM

- Tránh synchronize, thử từng DDL trên dữ liệu cũ? (typeorm-schema) (typeorm-migration)
- Mọi ghi trong transaction dùng manager của transaction? (typeorm-transaction)
- Runner được release khi lỗi, pool đóng khi dừng? (typeorm-runner) (typeorm-pool)
- Từ chối khóa thiếu trước query? (typeorm-key)
- Patch chỉ ghi cột muốn đổi và kiểm kết quả? (typeorm-patch)
- Ghi cạnh tranh kiểm version và unique constraint xử lý xung đột? (typeorm-version) (typeorm-unique)
- Đã đếm SELECT, tránh mảng rỗng, xét cascade? (typeorm-queries) (typeorm-relations)
- Giá trị SQL có parameter, định danh có allow-list? (typeorm-sql)
- Bigint, numeric và thời điểm có giữ chính xác qua round trip? (typeorm-precision)
- Cổng giữ conflict, có lớp chuyển tiếp do tách quá xa? (typeorm-solid)
