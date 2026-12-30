Theo quy ước project nếu có; cây là quy ước thư viện.

- Đặt migration ở `database/migrations/001-create-record.sql`: số tăng theo thứ tự chạy, tên kebab-case, một mục đích/file. Không sửa file đã áp dụng; tạo migration mới.
- Tách `database/migrations/002-index-record.no-tx.sql` cho `CREATE INDEX CONCURRENTLY`; runner phải chạy ngoài transaction block. [Server yêu cầu](https://www.postgresql.org/docs/17/sql-createindex.html); `no-tx` là quy ước; cấu hình runner tương ứng.
- SQL có input/output rõ đặt ở `database/queries/page-record.sql`; query ngắn dùng một nơi có thể nằm trong adapter.
- DDL role và GRANT không mật khẩu ở `database/roles/000-bootstrap.sql`; đặt policy của bảng trong migration riêng, ví dụ `003-record-policy.sql`.
- Test constraint và quyền ở `database/tests/constraints.sql` và `database/tests/roles.sql`; hai phiên ở `database/tests/concurrency/`.
- Pool, codec và SQL ở `src/database/`; service gọi hợp đồng adapter, adapter gọi SQL, SQL tham chiếu schema. Không để SQL gọi ngược service. Với node-postgres, transaction phải dùng cùng client: [tài liệu](https://node-postgres.com/features/transactions).
- Tách thư mục theo module khi khác chủ sở hữu hoặc lịch deploy; mỗi module giữ migrations, queries và tests của mình. Nếu không, giữ chung; test liên module đặt ở `database/tests/`.
