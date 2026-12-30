### Phạm vi ghi
```json library-rule
{"id":"drizzle-scope","version":"1","scope":"code","level":"required","key":null,"value":null,"principles":[],"sources":[{"repository":"stack-research","path":"drizzle.md","url":null,"accessed":null,"anchor":"DRZ-01","source_digest":"d7dc8dd4b7528dedb2c5f41a96fc322d4a0d017ac0c2e9988ce91c9da33cde82","author":null,"license":null,"attribution":null,"scope":"Nghiên cứu nội bộ","parent_digest":null}],"checks":["drizzle-check-write-scope"]}
```
Sai: `db.delete(users)`; `where(undefined)` bỏ lọc.
Đúng: Từ chối thiếu id; `db.delete(users).where(eq(users.id, id))`; update cũng vậy.
Kiểm: test hai hàng.
Không áp dụng khi: Xóa toàn bảng được duyệt, kiểm riêng.

### Ghi trong transaction
```json library-rule
{"id":"drizzle-transaction","version":"1","scope":"code","level":"required","key":null,"value":null,"principles":["D"],"sources":[{"repository":"stack-research","path":"drizzle.md","url":null,"accessed":null,"anchor":"DRZ-02","source_digest":"d7dc8dd4b7528dedb2c5f41a96fc322d4a0d017ac0c2e9988ce91c9da33cde82","author":null,"license":null,"attribution":null,"scope":"Nghiên cứu nội bộ","parent_digest":null}],"checks":[]}
```
Sai: `db.transaction(async tx => db.insert(events).values(v))`.
Đúng: `db.transaction(async tx => { await tx.insert(events).values(v) })`; repo nhận tx, không gọi mạng trong callback.
Kiểm: test rollback; review.
Không áp dụng khi: Ghi độc lập không cần rollback chung.

### Đợi transaction
```json library-rule
{"id":"drizzle-await","version":"1","scope":"code","level":"required","key":null,"value":null,"principles":[],"sources":[{"repository":"stack-research","path":"drizzle.md","url":null,"accessed":null,"anchor":"DRZ-03","source_digest":"d7dc8dd4b7528dedb2c5f41a96fc322d4a0d017ac0c2e9988ce91c9da33cde82","author":null,"license":null,"attribution":null,"scope":"Nghiên cứu nội bộ","parent_digest":null}],"checks":[]}
```
Sai: `ids.forEach(async id => tx.delete(items).where(eq(items.id,id)))`.
Đúng: `for (const id of ids) await tx.delete(items).where(eq(items.id,id))`.
Kiểm: test rollback và review.
Không áp dụng khi: Callback không ghi dữ liệu.

### Tham số SQL
```json library-rule
{"id":"drizzle-sql","version":"1","scope":"code","level":"required","key":null,"value":null,"principles":[],"sources":[{"repository":"stack-research","path":"drizzle.md","url":null,"accessed":null,"anchor":"DRZ-04","source_digest":"d7dc8dd4b7528dedb2c5f41a96fc322d4a0d017ac0c2e9988ce91c9da33cde82","author":null,"license":null,"attribution":null,"scope":"Nghiên cứu nội bộ","parent_digest":null}],"checks":[]}
```
Sai: `sql.raw(input)`.
Đúng: ``sql`select id from items where name = ${name}` ``; raw chỉ dùng identifier trong allow-list.
Kiểm: test params và review.
Không áp dụng khi: SQL literal do lập trình viên cố định.

### Xung đột và thử lại
```json library-rule
{"id":"drizzle-conflict","version":"1","scope":"code","level":"required","key":null,"value":null,"principles":[],"sources":[{"repository":"stack-research","path":"drizzle.md","url":null,"accessed":null,"anchor":"DRZ-06","source_digest":"d7dc8dd4b7528dedb2c5f41a96fc322d4a0d017ac0c2e9988ce91c9da33cde82","author":null,"license":null,"attribution":null,"scope":"Nghiên cứu nội bộ","parent_digest":null}],"checks":[]}
```
Sai: `if (err.code === "23505")`; lỗi bị bọc nên `code` rỗng.
Đúng: Unique constraint quyết định; đọc SQLSTATE từ `err.cause`, nhận `23505`; chỉ retry `40001`, `40P01` có giới hạn.
Kiểm: test cạnh tranh và review.
Không áp dụng khi: Không có ghi cạnh tranh; không retry lỗi unique.

### Dữ liệu migration
```json library-rule
{"id":"drizzle-migration","version":"1","scope":"code","level":"required","key":null,"value":null,"principles":[],"sources":[{"repository":"stack-research","path":"drizzle.md","url":null,"accessed":null,"anchor":"DRZ-07","source_digest":"d7dc8dd4b7528dedb2c5f41a96fc322d4a0d017ac0c2e9988ce91c9da33cde82","author":null,"license":null,"attribution":null,"scope":"Nghiên cứu nội bộ","parent_digest":null}],"checks":[]}
```
Sai: `ALTER TABLE items ADD COLUMN name text NOT NULL`.
Đúng: Thêm nullable, backfill, rồi `ALTER TABLE items ALTER COLUMN name SET NOT NULL`.
Kiểm: test migration trên hàng cũ.
Không áp dụng khi: Test chứng minh bảng rỗng.

### Lịch sử Kit
```json library-rule
{"id":"drizzle-history","version":"1","scope":"code","level":"required","key":null,"value":null,"principles":[],"sources":[{"repository":"stack-research","path":"drizzle.md","url":null,"accessed":null,"anchor":"DRZ-09","source_digest":"d7dc8dd4b7528dedb2c5f41a96fc322d4a0d017ac0c2e9988ce91c9da33cde82","author":null,"license":null,"attribution":null,"scope":"Nghiên cứu nội bộ","parent_digest":null}],"checks":[]}
```
Sai: Đổi tên cột rồi chấp nhận drop/add; sửa migration đã áp dụng.
Đúng: Review SQL rename; giữ journal theo thứ tự tăng; thêm migration mới. Không `push` lên dữ liệu cần giữ.
Kiểm: test replay và review journal.
Không áp dụng khi: DB thử nghiệm dữ liệu bỏ được.

### Số statement
```json library-rule
{"id":"drizzle-queries","version":"1","scope":"code","level":"advisory","key":null,"value":null,"principles":[],"sources":[{"repository":"stack-research","path":"drizzle.md","url":null,"accessed":null,"anchor":"DRZ-10","source_digest":"d7dc8dd4b7528dedb2c5f41a96fc322d4a0d017ac0c2e9988ce91c9da33cde82","author":null,"license":null,"attribution":null,"scope":"Nghiên cứu nội bộ","parent_digest":null}],"checks":[]}
```
Sai: `for (const id of ids) await db.select().from(items).where(eq(items.id,id))`.
Đúng: `db.select().from(items).where(inArray(items.id, ids))`; đếm statement.
Kiểm: test số statement.
Không áp dụng khi: Mỗi truy vấn phụ thuộc kết quả trước.

### Sở hữu pool
```json library-rule
{"id":"drizzle-pool","version":"1","scope":"code","level":"required","key":null,"value":null,"principles":["S"],"sources":[{"repository":"stack-research","path":"drizzle.md","url":null,"accessed":null,"anchor":"DRZ-11","source_digest":"d7dc8dd4b7528dedb2c5f41a96fc322d4a0d017ac0c2e9988ce91c9da33cde82","author":null,"license":null,"attribution":null,"scope":"Nghiên cứu nội bộ","parent_digest":null}],"checks":[]}
```
Sai: `const c = await pool.connect(); await c.query(q)`.
Đúng: `const c = await pool.connect(); try { await c.query(q) } finally { c.release() }`; một chủ đóng pool bằng `await pool.end()`.
Kiểm: test lỗi và release.
Không áp dụng khi: `pool.query` tự quản client.

### Khóa ngoại
```json library-rule
{"id":"drizzle-relations","version":"1","scope":"code","level":"required","key":null,"value":null,"principles":[],"sources":[{"repository":"stack-research","path":"drizzle.md","url":null,"accessed":null,"anchor":"DRZ-12","source_digest":"d7dc8dd4b7528dedb2c5f41a96fc322d4a0d017ac0c2e9988ce91c9da33cde82","author":null,"license":null,"attribution":null,"scope":"Nghiên cứu nội bộ","parent_digest":null}],"checks":[]}
```
Sai: Chỉ khai `relations(...)` rồi tin DB chặn mồ côi.
Đúng: `ownerId: integer().references(() => owners.id)` và khai relations cho query.
Kiểm: test insert mồ côi.
Không áp dụng khi: Không cần ràng buộc tham chiếu và có chủ khác.

### Kiểu số và thời gian
```json library-rule
{"id":"drizzle-types","version":"1","scope":"code","level":"required","key":null,"value":null,"principles":[],"sources":[{"repository":"stack-research","path":"drizzle.md","url":null,"accessed":null,"anchor":"DRZ-13","source_digest":"d7dc8dd4b7528dedb2c5f41a96fc322d4a0d017ac0c2e9988ce91c9da33cde82","author":null,"license":null,"attribution":null,"scope":"Nghiên cứu nội bộ","parent_digest":null}],"checks":[]}
```
Sai: `Number(bigId)` hoặc coi `sql<number>` tự đổi kết quả.
Đúng: `bigint("id", {mode:"bigint"})`; numeric mặc định string; `timestamp("at", {withTimezone:true, mode:"date"})` cho thời điểm.
Kiểm: test biên và múi giờ.
Không áp dụng khi: Contract giới hạn number an toàn và kiểm miền.

### Ranh giới repository
```json library-rule
{"id":"drizzle-solid","version":"1","scope":"code","level":"advisory","key":null,"value":null,"principles":["S","O","L","I","D"],"sources":[{"repository":"stack-research","path":"drizzle.md","url":null,"accessed":null,"anchor":"SOLID","source_digest":"d7dc8dd4b7528dedb2c5f41a96fc322d4a0d017ac0c2e9988ce91c9da33cde82","author":null,"license":null,"attribution":null,"scope":"Nghiên cứu nội bộ","parent_digest":null}],"checks":[]}
```
Sai: Service dựng pool và gửi HTTP trong transaction.
Đúng: `service(repo)` dùng port nhỏ; repo nhận tx; fake giữ cùng contract.
Kiểm: test contract và review.
Không áp dụng khi: Use case nhỏ chưa cần port; không tách lớp chỉ chuyển tiếp.
