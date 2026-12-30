### Bind và đa câu lệnh
```json library-rule
{"id":"mysql-bind","version":"1","scope":"code","level":"required","key":null,"value":null,"principles":[],"sources":[{"repository":"stack-research","path":"mysql.md","url":null,"accessed":null,"anchor":"MYSQL-R01 — Bind giá trị và kiểm kiểu đầu vào","source_digest":"81395969283aa95a33a6d266366506c3907f8d058dc649005c223b86f797712e","author":null,"license":null,"attribution":"Diễn đạt lại","scope":"Nội bộ","parent_digest":null},{"repository":"stack-research","path":"mysql.md","url":null,"accessed":null,"anchor":"MYSQL-R02 — Không bật đa câu lệnh cho pool ứng dụng","source_digest":"81395969283aa95a33a6d266366506c3907f8d058dc649005c223b86f797712e","author":null,"license":null,"attribution":"Diễn đạt lại","scope":"Nội bộ","parent_digest":null}],"checks":["mysql-check-multiple-statements"]}
```
Sai: Nội suy SQL; bật `multipleStatements:true`.
Đúng: Kiểm kiểu `code`; bind `execute("SELECT id FROM account WHERE code=?",[code])`, đặt `multipleStatements:false`; tên cột chọn từ allowlist.
Kiểm: test
Không áp dụng khi: Migration riêng chỉ dùng SQL tin cậy.

### Connection của transaction
```json library-rule
{"id":"mysql-transaction","version":"1","scope":"code","level":"required","key":null,"value":null,"principles":["L"],"sources":[{"repository":"stack-research","path":"mysql.md","url":null,"accessed":null,"anchor":"MYSQL-R03 — Transaction giữ đúng một connection","source_digest":"81395969283aa95a33a6d266366506c3907f8d058dc649005c223b86f797712e","author":null,"license":null,"attribution":"Diễn đạt lại","scope":"Nội bộ","parent_digest":null}],"checks":[]}
```
Sai: `pool.query("BEGIN")` rồi `pool.execute(sql,args)`.
Đúng: Lấy `c=await pool.getConnection()`; dùng `c.beginTransaction()`, `c.execute(sql,args)`, `c.commit()`.
Kiểm: test
Không áp dụng khi: Một câu autocommit.

### Đóng transaction và lease
```json library-rule
{"id":"mysql-cleanup","version":"1","scope":"code","level":"required","key":null,"value":null,"principles":[],"sources":[{"repository":"stack-research","path":"mysql.md","url":null,"accessed":null,"anchor":"MYSQL-R04 — Rollback lỗi, rồi release hoặc destroy","source_digest":"81395969283aa95a33a6d266366506c3907f8d058dc649005c223b86f797712e","author":null,"license":null,"attribution":"Diễn đạt lại","scope":"Nội bộ","parent_digest":null}],"checks":[]}
```
Sai: Lỗi rồi `c.release()` khi transaction mở.
Đúng: Rollback khi lỗi; rollback lỗi thì `c.destroy()`, ngược lại `c.release()`. Đối soát COMMIT bất định.
Kiểm: test
Không áp dụng khi: Không có lease.

### Ghi từ snapshot
```json library-rule
{"id":"mysql-snapshot","version":"1","scope":"code","level":"required","key":null,"value":null,"principles":[],"sources":[{"repository":"stack-research","path":"mysql.md","url":null,"accessed":null,"anchor":"MYSQL-R05 — Không dùng snapshot cũ để ghi đè","source_digest":"81395969283aa95a33a6d266366506c3907f8d058dc649005c223b86f797712e","author":null,"license":null,"attribution":"Diễn đạt lại","scope":"Nội bộ","parent_digest":null}],"checks":[]}
```
Sai: Đọc thường rồi ghi `qty=9` từ snapshot cũ.
Đúng: REPEATABLE READ: `UPDATE stock SET qty=qty-1 WHERE id=? AND qty>=1`, kiểm `affectedRows`; hoặc đọc `FOR UPDATE` trong transaction.
Kiểm: test
Không áp dụng khi: Có version predicate và kiểm xung đột.

### Thứ tự khóa hàng
```json library-rule
{"id":"mysql-locks","version":"1","scope":"code","level":"required","key":null,"value":null,"principles":[],"sources":[{"repository":"stack-research","path":"mysql.md","url":null,"accessed":null,"anchor":"MYSQL-R06 — Khóa hàng tồn tại theo thứ tự ổn định","source_digest":"81395969283aa95a33a6d266366506c3907f8d058dc649005c223b86f797712e","author":null,"license":null,"attribution":"Diễn đạt lại","scope":"Nội bộ","parent_digest":null}],"checks":[]}
```
Sai: Khóa id 1,2 và 2,1.
Đúng: Khóa hàng tồn tại: `SELECT id FROM item WHERE id=? FOR UPDATE` cùng thứ tự; gap hàng thiếu không là mutex.
Kiểm: test
Không áp dụng khi: Chỉ khóa một hàng.

### Retry transaction
```json library-rule
{"id":"mysql-retry","version":"1","scope":"code","level":"required","key":null,"value":null,"principles":[],"sources":[{"repository":"stack-research","path":"mysql.md","url":null,"accessed":null,"anchor":"MYSQL-R07 — Retry toàn transaction khi deadlock","source_digest":"81395969283aa95a33a6d266366506c3907f8d058dc649005c223b86f797712e","author":null,"license":null,"attribution":"Diễn đạt lại","scope":"Nội bộ","parent_digest":null}],"checks":[]}
```
Sai: `1213`: retry câu cuối.
Đúng: `1213`: retry cả transaction có giới hạn; `1205`: rollback cả transaction trước retry. Đối soát COMMIT bất định.
Kiểm: test
Không áp dụng khi: Không retry lỗi validation.

### SQL mode và IGNORE
```json library-rule
{"id":"mysql-sql-mode","version":"1","scope":"code","level":"required","key":null,"value":null,"principles":[],"sources":[{"repository":"stack-research","path":"mysql.md","url":null,"accessed":null,"anchor":"MYSQL-R09 — INSERT IGNORE không phải bỏ qua riêng duplicate","source_digest":"81395969283aa95a33a6d266366506c3907f8d058dc649005c223b86f797712e","author":null,"license":null,"attribution":"Diễn đạt lại","scope":"Nội bộ","parent_digest":null},{"repository":"stack-research","path":"mysql.md","url":null,"accessed":null,"anchor":"MYSQL-R08 — Giữ SQL mode chặt, kiểm trên session thật","source_digest":"81395969283aa95a33a6d266366506c3907f8d058dc649005c223b86f797712e","author":null,"license":null,"attribution":"Diễn đạt lại","scope":"Nội bộ","parent_digest":null}],"checks":[]}
```
Sai: `sql_mode=""` hoặc `INSERT IGNORE` để bỏ trùng.
Đúng: Giữ strict mode, kiểm `SELECT @@SESSION.sql_mode`; `INSERT ... VALUES (?)`, chỉ bắt trùng `1062`: IGNORE còn che lỗi dữ liệu.
Kiểm: test
Không áp dụng khi: Import có đối soát.

### Unicode và connection
```json library-rule
{"id":"mysql-charset","version":"1","scope":"code","level":"required","key":null,"value":null,"principles":[],"sources":[{"repository":"stack-research","path":"mysql.md","url":null,"accessed":null,"anchor":"MYSQL-R10 — utf8mb4 trên schema và kết nối","source_digest":"81395969283aa95a33a6d266366506c3907f8d058dc649005c223b86f797712e","author":null,"license":null,"attribution":"Diễn đạt lại","scope":"Nội bộ","parent_digest":null}],"checks":[]}
```
Sai: Bảng `CHARSET=utf8`: thành `utf8mb3`, không chứa emoji.
Đúng: Bảng `CHARSET=utf8mb4`, mysql2 `charset:"utf8mb4"`; chọn collation.
Kiểm: test
Không áp dụng khi: Cột binary.

### Kiểu so sánh
```json library-rule
{"id":"mysql-comparison","version":"1","scope":"code","level":"required","key":null,"value":null,"principles":[],"sources":[{"repository":"stack-research","path":"mysql.md","url":null,"accessed":null,"anchor":"MYSQL-R11 — So sánh đúng kiểu, không ép cột có index","source_digest":"81395969283aa95a33a6d266366506c3907f8d058dc649005c223b86f797712e","author":null,"license":null,"attribution":"Diễn đạt lại","scope":"Nội bộ","parent_digest":null}],"checks":[]}
```
Sai: `external_code=12` với cột VARCHAR.
Đúng: `WHERE external_code=?` với `["12"]`; ID lớn là chuỗi đã kiểm.
Kiểm: test
Không áp dụng khi: Cột và tham số đều là số.

### Migration DDL
```json library-rule
{"id":"mysql-ddl","version":"1","scope":"code","level":"required","key":null,"value":null,"principles":[],"sources":[{"repository":"stack-research","path":"mysql.md","url":null,"accessed":null,"anchor":"MYSQL-R12 — Không trộn DDL với transaction nghiệp vụ","source_digest":"81395969283aa95a33a6d266366506c3907f8d058dc649005c223b86f797712e","author":null,"license":null,"attribution":"Diễn đạt lại","scope":"Nội bộ","parent_digest":null},{"repository":"stack-research","path":"mysql.md","url":null,"accessed":null,"anchor":"MYSQL-R14 — DDL lớn phải khai báo khả năng chấp nhận","source_digest":"81395969283aa95a33a6d266366506c3907f8d058dc649005c223b86f797712e","author":null,"license":null,"attribution":"Diễn đạt lại","scope":"Nội bộ","parent_digest":null}],"checks":[]}
```
Sai: `BEGIN; UPDATE stock SET qty=0; ALTER TABLE stock ADD note INT; ROLLBACK;`
Đúng: Tách ALTER khỏi DML; thử `ALGORITHM=INSTANT` cho cột, `ALGORITHM=INPLACE, LOCK=NONE` cho index lớn.
Kiểm: review
Không áp dụng khi: CREATE TEMPORARY TABLE không implicit commit, không rollback được.

### Múi giờ
```json library-rule
{"id":"mysql-timezone","version":"1","scope":"code","level":"required","key":null,"value":null,"principles":[],"sources":[{"repository":"stack-research","path":"mysql.md","url":null,"accessed":null,"anchor":"MYSQL-R13 — Hợp đồng múi giờ gồm cả server và client","source_digest":"81395969283aa95a33a6d266366506c3907f8d058dc649005c223b86f797712e","author":null,"license":null,"attribution":"Diễn đạt lại","scope":"Nội bộ","parent_digest":null}],"checks":[]}
```
Sai: Chỉ đặt `timezone:"Z"`.
Đúng: UTC: `timezone:"Z", dateStrings:true`, `SET SESSION time_zone='+00:00'` trên lease; DATETIME không chứa zone.
Kiểm: test
Không áp dụng khi: Giờ lịch địa phương.

### Phân trang và upsert
```json library-rule
{"id":"mysql-paging-upsert","version":"1","scope":"code","level":"required","key":null,"value":null,"principles":[],"sources":[{"repository":"stack-research","path":"mysql.md","url":null,"accessed":null,"anchor":"MYSQL-R16 — Upsert phải có nghĩa trùng khóa rõ ràng","source_digest":"81395969283aa95a33a6d266366506c3907f8d058dc649005c223b86f797712e","author":null,"license":null,"attribution":"Diễn đạt lại","scope":"Nội bộ","parent_digest":null},{"repository":"stack-research","path":"mysql.md","url":null,"accessed":null,"anchor":"MYSQL-R15 — Index theo truy vấn, phân trang có thứ tự toàn phần","source_digest":"81395969283aa95a33a6d266366506c3907f8d058dc649005c223b86f797712e","author":null,"license":null,"attribution":"Diễn đạt lại","scope":"Nội bộ","parent_digest":null}],"checks":[]}
```
Sai: `ORDER BY created_at LIMIT 20`; `REPLACE` cập nhật một phần.
Đúng: Cursor `(created_at,id)`, `ORDER BY created_at,id`; nghĩa trùng rõ: `INSERT INTO counter(id,n) VALUES(1,3) AS new ON DUPLICATE KEY UPDATE n=new.n`.
Kiểm: test
Không áp dụng khi: Không phân trang; REPLACE chấp nhận xóa/chèn.

### Ranh giới adapter MySQL
```json library-rule
{"id":"mysql-solid","version":"1","scope":"code","level":"advisory","key":null,"value":null,"principles":["S","O","L","I","D"],"sources":[{"repository":"stack-research","path":"mysql.md","url":null,"accessed":null,"anchor":"SOLID","source_digest":"81395969283aa95a33a6d266366506c3907f8d058dc649005c223b86f797712e","author":null,"license":null,"attribution":"Diễn đạt lại","scope":"Nội bộ","parent_digest":null}],"checks":[]}
```
Sai: Service tạo pool, export mọi query.
Đúng: Pool quản lifecycle; service nhận `moveStock()`; adapter nhận `conn`, giữ transaction. Mở rộng khi cần.
Kiểm: review
Không áp dụng khi: Chưa có biến thể: gọi query tại adapter.
