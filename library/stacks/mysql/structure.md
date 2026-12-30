Theo quy ước project nếu có; cây dưới đây là gợi ý.

- Project nhỏ: `src/db/pool.ts` quản pool, `src/db/transaction.ts` quản transaction; `src/inventory/queries.ts` chứa SQL và `service.ts` chứa nghiệp vụ. `db/migrations/` giữ DDL; `tests/integration/` kiểm DB và hai connection.
- Project lớn: nhóm `queries.ts`, `service.ts` theo module nghiệp vụ; pool và transaction dùng chung ở `src/db/`, migration có thứ tự ở `db/migrations/`, test tích hợp theo module và liên module ở `tests/integration/`.
- Phụ thuộc đi từ service qua cổng hẹp đến query adapter và mysql2; truyền connection vào mọi query trong transaction. Migration chạy riêng khỏi DML nghiệp vụ.
- Tách module khi có ranh giới nghiệp vụ hoặc biến thể thật; không tạo interface cho từng SELECT chỉ để chuyển tiếp.
