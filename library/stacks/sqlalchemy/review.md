# Rà soát SQLAlchemy

- Ai commit, flush lỗi có rollback? (sqlalchemy-transaction)(sqlalchemy-flush)
- Session riêng mỗi task, tài nguyên được đóng? (sqlalchemy-session)(sqlalchemy-lifecycle)
- Quan hệ có hợp đồng tải và giới hạn query? (sqlalchemy-loading)
- DTO có tránh IO ngầm sau async border và close? (sqlalchemy-async-io)
- Constraint xử lý trùng đúng lỗi? (sqlalchemy-unique)
- Khóa hàng và retry có chạy lại toàn transaction? (sqlalchemy-retry)
- Giá trị bind và tên cột chọn từ danh sách cho phép? (sqlalchemy-sql-input)
- Migration giữ hàng cũ, review rename? (sqlalchemy-required-column)(sqlalchemy-autogenerate)
- Index concurrently có ranh giới riêng, pool tính mọi process? (sqlalchemy-concurrent-index)(sqlalchemy-pool)
- Tách quá nhiều tầng, fake sai hợp đồng? (sqlalchemy-solid)
