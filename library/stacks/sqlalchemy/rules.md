# Quy tắc SQLAlchemy

### Transaction
```json library-rule
{"id":"sqlalchemy-transaction","version":"1","scope":"code","level":"required","key":null,"value":null,"principles":["S"],"sources":[{"repository":"stack-research","path":"sqlalchemy.md","url":null,"accessed":null,"anchor":"SA-R01 — Một chủ sở hữu transaction","source_digest":"29920fbb30a1cd28079297da2c1fe0bf78423976c0e5561e12a1155e5b3aaadd","author":null,"license":null,"attribution":null,"scope":"Nghiên cứu nội bộ","parent_digest":null}],"checks":[]}
```
Sai: Repo gọi `s.commit()` mỗi insert.
Đúng: `with factory.begin() as s: repo.save(s, item)`; service sở hữu transaction.
Kiểm: test.
Không áp dụng khi: Commit riêng công khai.

### Flush lỗi
```json library-rule
{"id":"sqlalchemy-flush","version":"1","scope":"code","level":"required","key":null,"value":null,"principles":[],"sources":[{"repository":"stack-research","path":"sqlalchemy.md","url":null,"accessed":null,"anchor":"SA-R02 — Sau flush lỗi phải thoát hoặc rollback","source_digest":"29920fbb30a1cd28079297da2c1fe0bf78423976c0e5561e12a1155e5b3aaadd","author":null,"license":null,"attribution":null,"scope":"Nghiên cứu nội bộ","parent_digest":null}],"checks":[]}
```
Sai: Bắt `IntegrityError` rồi `s.execute(stmt)`.
Đúng: Thoát hoặc `s.rollback()` trước khi dùng tiếp.
Kiểm: test rollback.
Không áp dụng khi: Savepoint đã rollback.

### Session và task
```json library-rule
{"id":"sqlalchemy-session","version":"1","scope":"code","level":"required","key":null,"value":null,"principles":[],"sources":[{"repository":"stack-research","path":"sqlalchemy.md","url":null,"accessed":null,"anchor":"SA-R03 — Session theo đơn vị công việc và task","source_digest":"29920fbb30a1cd28079297da2c1fe0bf78423976c0e5561e12a1155e5b3aaadd","author":null,"license":null,"attribution":null,"scope":"Nghiên cứu nội bộ","parent_digest":null}],"checks":[]}
```
Sai: Dùng chung `AsyncSession`.
Đúng: Mỗi task: `async with factory() as s: ...`.
Kiểm: review; test có thể vẫn xanh.
Không áp dụng khi: Dùng tuần tự.

### Session và Engine
```json library-rule
{"id":"sqlalchemy-lifecycle","version":"1","scope":"code","level":"required","key":null,"value":null,"principles":[],"sources":[{"repository":"stack-research","path":"sqlalchemy.md","url":null,"accessed":null,"anchor":"SA-R04 — Dọn Session, Connection, Engine đúng tầng","source_digest":"29920fbb30a1cd28079297da2c1fe0bf78423976c0e5561e12a1155e5b3aaadd","author":null,"license":null,"attribution":null,"scope":"Nghiên cứu nội bộ","parent_digest":null}],"checks":[]}
```
Sai: `s = factory(); return s.scalar(stmt)` không đóng.
Đúng: `with factory() as s: return s.scalar(stmt)`; shutdown: `engine.dispose()`; async: `await engine.dispose()`.
Kiểm: test pool.
Không áp dụng khi: Caller sở hữu và đóng.

### Tải quan hệ
```json library-rule
{"id":"sqlalchemy-loading","version":"1","scope":"code","level":"advisory","key":null,"value":null,"principles":[],"sources":[{"repository":"stack-research","path":"sqlalchemy.md","url":null,"accessed":null,"anchor":"SA-R05 — Chặn N+1 bằng hợp đồng tải dữ liệu","source_digest":"29920fbb30a1cd28079297da2c1fe0bf78423976c0e5561e12a1155e5b3aaadd","author":null,"license":null,"attribution":null,"scope":"Nghiên cứu nội bộ","parent_digest":null}],"checks":[]}
```
Sai: Duyệt `u.orders` từng user.
Đúng: `select(User).options(selectinload(User.orders), raiseload("*"))`.
Kiểm: test query.
Không áp dụng khi: Không cần quan hệ; flush vẫn phát SQL.

### DTO async
```json library-rule
{"id":"sqlalchemy-async-io","version":"1","scope":"code","level":"required","key":null,"value":null,"principles":[],"sources":[{"repository":"stack-research","path":"sqlalchemy.md","url":null,"accessed":null,"anchor":"SA-R06 — Không để implicit IO vượt biên async/DTO","source_digest":"29920fbb30a1cd28079297da2c1fe0bf78423976c0e5561e12a1155e5b3aaadd","author":null,"license":null,"attribution":null,"scope":"Nghiên cứu nội bộ","parent_digest":null},{"repository":"stack-research","path":"sqlalchemy.md","url":null,"accessed":null,"anchor":"SA-R07 — Chọn expire_on_commit có chủ ý","source_digest":"29920fbb30a1cd28079297da2c1fe0bf78423976c0e5561e12a1155e5b3aaadd","author":null,"license":null,"attribution":null,"scope":"Nghiên cứu nội bộ","parent_digest":null}],"checks":[]}
```
Sai: Serializer đọc `user.orders` chưa tải.
Đúng: Eager load; tạo `UserDTO(orders=list(user.orders))` trước close; xét expire.
Kiểm: test DTO.
Không áp dụng khi: ORM dùng trong session và task.

### Khóa trùng
```json library-rule
{"id":"sqlalchemy-unique","version":"1","scope":"code","level":"required","key":null,"value":null,"principles":[],"sources":[{"repository":"stack-research","path":"sqlalchemy.md","url":null,"accessed":null,"anchor":"SA-R08 — Database quyết định trùng khóa","source_digest":"29920fbb30a1cd28079297da2c1fe0bf78423976c0e5561e12a1155e5b3aaadd","author":null,"license":null,"attribution":null,"scope":"Nghiên cứu nội bộ","parent_digest":null}],"checks":[]}
```
Sai: `if not exists: s.add(user)` bảo đảm duy nhất.
Đúng: Unique: `with s.begin_nested(): s.add(user); s.flush()`; chỉ dịch 23505 đúng constraint.
Kiểm: test trùng.
Không áp dụng khi: ON CONFLICT theo yêu cầu.

### Khóa và retry
```json library-rule
{"id":"sqlalchemy-retry","version":"1","scope":"code","level":"required","key":null,"value":null,"principles":[],"sources":[{"repository":"stack-research","path":"sqlalchemy.md","url":null,"accessed":null,"anchor":"SA-R09 — Khóa hàng và retry toàn transaction","source_digest":"29920fbb30a1cd28079297da2c1fe0bf78423976c0e5561e12a1155e5b3aaadd","author":null,"license":null,"attribution":null,"scope":"Nghiên cứu nội bộ","parent_digest":null}],"checks":[]}
```
Sai: Retry `s.execute(update_stmt)` sau abort.
Đúng: Dùng `select(Item).with_for_update()`; 40001 retry toàn callback với session mới, có giới hạn.
Kiểm: test xung đột.
Không áp dụng khi: 40P01 theo chính sách; không mặc định retry 23505.

### Đầu vào SQL
```json library-rule
{"id":"sqlalchemy-sql-input","version":"1","scope":"code","level":"required","key":null,"value":null,"principles":[],"sources":[{"repository":"stack-research","path":"sqlalchemy.md","url":null,"accessed":null,"anchor":"SA-R10 — Bind giá trị, allowlist identifier","source_digest":"29920fbb30a1cd28079297da2c1fe0bf78423976c0e5561e12a1155e5b3aaadd","author":null,"license":null,"attribution":null,"scope":"Nghiên cứu nội bộ","parent_digest":null}],"checks":["sqlalchemy-check-built-sql"]}
```
Sai: `text(f"SELECT * FROM users WHERE name = {name}")`; `literal_column(sort)`.
Đúng: `s.execute(text("SELECT * FROM users WHERE name = :n"), {"n": name})`; sort từ map cột cho phép.
Kiểm: Ruff 0.17.8 S608 cho SQL ghép; test sort lạ.
Không áp dụng khi: SQL tĩnh được kiểm soát.

### Cột bắt buộc
```json library-rule
{"id":"sqlalchemy-required-column","version":"1","scope":"code","level":"required","key":null,"value":null,"principles":[],"sources":[{"repository":"stack-research","path":"sqlalchemy.md","url":null,"accessed":null,"anchor":"SA-R11 — Migration NOT NULL phải giữ dữ liệu cũ","source_digest":"29920fbb30a1cd28079297da2c1fe0bf78423976c0e5561e12a1155e5b3aaadd","author":null,"license":null,"attribution":null,"scope":"Nghiên cứu nội bộ","parent_digest":null}],"checks":[]}
```
Sai: `op.add_column("users", sa.Column("region", sa.Text(), nullable=False))` khi có hàng.
Đúng: Thêm nullable, backfill, chặn writer tạo NULL rồi `op.alter_column("users", "region", nullable=False)`.
Kiểm: test upgrade.
Không áp dụng khi: Server default đúng nghĩa, khóa chấp nhận được.

### Migration
```json library-rule
{"id":"sqlalchemy-autogenerate","version":"1","scope":"code","level":"required","key":null,"value":null,"principles":[],"sources":[{"repository":"stack-research","path":"sqlalchemy.md","url":null,"accessed":null,"anchor":"SA-R12 — Autogenerate là bản nháp phải review","source_digest":"29920fbb30a1cd28079297da2c1fe0bf78423976c0e5561e12a1155e5b3aaadd","author":null,"license":null,"attribution":null,"scope":"Nghiên cứu nội bộ","parent_digest":null}],"checks":[]}
```
Sai: Drop/add khi rename.
Đúng: Review diff; `op.alter_column("users", "region", new_column_name="area")`.
Kiểm: test giữ giá trị.
Không áp dụng khi: Chủ ý hủy dữ liệu đã duyệt.

### Index concurrent
```json library-rule
{"id":"sqlalchemy-concurrent-index","version":"1","scope":"code","level":"required","key":null,"value":null,"principles":[],"sources":[{"repository":"stack-research","path":"sqlalchemy.md","url":null,"accessed":null,"anchor":"SA-R13 — CONCURRENTLY có ranh giới commit riêng","source_digest":"29920fbb30a1cd28079297da2c1fe0bf78423976c0e5561e12a1155e5b3aaadd","author":null,"license":null,"attribution":null,"scope":"Nghiên cứu nội bộ","parent_digest":null}],"checks":[]}
```
Sai: `CREATE INDEX CONCURRENTLY` trong transaction thường.
Đúng: Revision riêng: `with op.get_context().autocommit_block(): op.create_index("ix_name", "users", ["name"], postgresql_concurrently=True)`.
Kiểm: test index hợp lệ.
Không áp dụng khi: Index thường chấp nhận khóa ghi.

### Pool
```json library-rule
{"id":"sqlalchemy-pool","version":"1","scope":"code","level":"required","key":null,"value":null,"principles":[],"sources":[{"repository":"stack-research","path":"sqlalchemy.md","url":null,"accessed":null,"anchor":"SA-R15 — Ngân sách kết nối theo toàn deployment","source_digest":"29920fbb30a1cd28079297da2c1fe0bf78423976c0e5561e12a1155e5b3aaadd","author":null,"license":null,"attribution":null,"scope":"Nghiên cứu nội bộ","parent_digest":null}],"checks":[]}
```
Sai: Mỗi worker tăng `pool_size`.
Đúng: `create_engine(url, pool_size=5, max_overflow=0)`; cộng pool mọi process.
Kiểm: review tổng pool.
Không áp dụng khi: NullPool hoặc proxy pool.

### Persistence
```json library-rule
{"id":"sqlalchemy-solid","version":"1","scope":"code","level":"advisory","key":null,"value":null,"principles":["O","L","I","D"],"sources":[{"repository":"stack-research","path":"sqlalchemy.md","url":null,"accessed":null,"anchor":"SOLID","source_digest":"29920fbb30a1cd28079297da2c1fe0bf78423976c0e5561e12a1155e5b3aaadd","author":null,"license":null,"attribution":null,"scope":"Nghiên cứu nội bộ","parent_digest":null}],"checks":[]}
```
Sai: Tự tạo `Session(engine)`; fake bỏ qua lỗi trùng.
Đúng: `Service(store)` nhận port; adapter và fake giữ cùng lỗi, kết quả.
Kiểm: test adapter.
Không áp dụng khi: Chưa có biến thể: gọi trực tiếp.
