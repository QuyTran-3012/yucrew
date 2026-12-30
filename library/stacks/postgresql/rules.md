### Khóa theo tenant
```json library-rule
{"id":"postgresql-tenant-fk","version":"1","scope":"code","level":"required","key":null,"value":null,"principles":[],"sources":[{"repository":"owner-notes","path":"lessons/05-database-search/01-postgresql-modeling.md","url":null,"accessed":null,"anchor":null,"source_digest":"232c19df55fd144e3c7db25aa82e39ae4546295345e772d243623d7533808bf9","author":"Chủ sở hữu","license":"Sử dụng nội bộ","attribution":"Diễn đạt lại từ tài liệu nguồn","scope":"Sử dụng nội bộ","parent_digest":null}],"checks":["postgresql-check-tenant-fk"]}
```
Sai: FK(doc_id) để gắn tài liệu khác tenant.
Đúng: FK(tenant_id, doc_id) tới UNIQUE(tenant_id, id).
Kiểm: psql
Không áp dụng khi: Bảng con không lưu tenant_id.

### Giá trị bắt buộc
```json library-rule
{"id":"postgresql-null-check","version":"1","scope":"code","level":"required","key":null,"value":null,"principles":[],"sources":[{"repository":"owner-notes","path":"lessons/05-database-search/01-postgresql-modeling.md","url":null,"accessed":null,"anchor":null,"source_digest":"232c19df55fd144e3c7db25aa82e39ae4546295345e772d243623d7533808bf9","author":"Chủ sở hữu","license":"Sử dụng nội bộ","attribution":"Diễn đạt lại từ tài liệu nguồn","scope":"Sử dụng nội bộ","parent_digest":null}],"checks":["postgresql-check-required-value"]}
```
Sai: quantity integer CHECK (quantity > 0) nhận NULL.
Đúng: quantity integer NOT NULL CHECK (quantity > 0).
Kiểm: psql
Không áp dụng khi: Bản nháp được phép thiếu số lượng.

### Giữ hàng bên trái
```json library-rule
{"id":"postgresql-outer-join","version":"1","scope":"code","level":"required","key":null,"value":null,"principles":[],"sources":[{"repository":"owner-notes","path":"lessons/05-database-search/01-postgresql-modeling.md","url":null,"accessed":null,"anchor":null,"source_digest":"232c19df55fd144e3c7db25aa82e39ae4546295345e772d243623d7533808bf9","author":"Chủ sở hữu","license":"Sử dụng nội bộ","attribution":"Diễn đạt lại từ tài liệu nguồn","scope":"Sử dụng nội bộ","parent_digest":null}],"checks":[]}
```
Sai: LEFT JOIN ticket t ON t.team_id=a.id WHERE t.status='open'.
Đúng: Đưa t.status='open' vào ON; đếm COUNT(t.id).
Kiểm: test
Không áp dụng khi: Cần loại cả đội không có phiếu mở.

### Cập nhật nguyên tử
```json library-rule
{"id":"postgresql-atomic-update","version":"1","scope":"code","level":"required","key":null,"value":null,"principles":[],"sources":[{"repository":"owner-notes","path":"lessons/05-database-search/03-transaction-mvcc.md","url":null,"accessed":null,"anchor":null,"source_digest":"5870328f948fbc8c33f3e0140c1692d00c8f676853c290d216e8c6791f42f62d","author":"Chủ sở hữu","license":"Sử dụng nội bộ","attribution":"Diễn đạt lại từ tài liệu nguồn","scope":"Sử dụng nội bộ","parent_digest":null}],"checks":[]}
```
Sai: Đọc stock=10 rồi ghi stock=9 cho mỗi đơn.
Đúng: UPDATE inventory SET stock=stock-1 WHERE id=1 AND stock>0 RETURNING stock; không có dòng là hết hàng.
Kiểm: test
Không áp dụng khi: Không có cập nhật cạnh tranh.

### Thứ tự khóa
```json library-rule
{"id":"postgresql-lock-order","version":"1","scope":"code","level":"required","key":null,"value":null,"principles":[],"sources":[{"repository":"owner-notes","path":"lessons/05-database-search/03-transaction-mvcc.md","url":null,"accessed":null,"anchor":null,"source_digest":"5870328f948fbc8c33f3e0140c1692d00c8f676853c290d216e8c6791f42f62d","author":"Chủ sở hữu","license":"Sử dụng nội bộ","attribution":"Diễn đạt lại từ tài liệu nguồn","scope":"Sử dụng nội bộ","parent_digest":null}],"checks":[]}
```
Sai: Hai giao dịch khóa hai tài khoản theo chiều ngược nhau.
Đúng: Khóa từng tài khoản theo id tăng dần trước khi chuyển.
Kiểm: test
Không áp dụng khi: Giao dịch chỉ khóa một tài khoản.

### Thử lại giao dịch
```json library-rule
{"id":"postgresql-transaction-retry","version":"1","scope":"code","level":"required","key":null,"value":null,"principles":[],"sources":[{"repository":"owner-notes","path":"lessons/05-database-search/03-transaction-mvcc.md","url":null,"accessed":null,"anchor":null,"source_digest":"5870328f948fbc8c33f3e0140c1692d00c8f676853c290d216e8c6791f42f62d","author":"Chủ sở hữu","license":"Sử dụng nội bộ","attribution":"Diễn đạt lại từ tài liệu nguồn","scope":"Sử dụng nội bộ","parent_digest":null}],"checks":[]}
```
Sai: Sau lỗi serialization chỉ chạy lại UPDATE cuối.
Đúng: Rollback rồi thử lại toàn giao dịch có giới hạn.
Kiểm: test
Không áp dụng khi: Lỗi không thuộc loại được phép thử lại.

### Ảnh chụp mỗi câu
```json library-rule
{"id":"postgresql-read-committed","version":"1","scope":"code","level":"required","key":null,"value":null,"principles":[],"sources":[{"repository":"owner-notes","path":"lessons/05-database-search/03-transaction-mvcc.md","url":null,"accessed":null,"anchor":null,"source_digest":"5870328f948fbc8c33f3e0140c1692d00c8f676853c290d216e8c6791f42f62d","author":"Chủ sở hữu","license":"Sử dụng nội bộ","attribution":"Diễn đạt lại từ tài liệu nguồn","scope":"Sử dụng nội bộ","parent_digest":null}],"checks":[]}
```
Sai: Hai SELECT ở READ COMMITTED luôn thấy cùng snapshot.
Đúng: Dùng REPEATABLE READ khi cần snapshot chung; xử lý lỗi serialization.
Kiểm: test
Không áp dụng khi: Mỗi câu được phép thấy dữ liệu mới.

### Trang theo khóa
```json library-rule
{"id":"postgresql-keyset","version":"1","scope":"code","level":"advisory","key":null,"value":null,"principles":[],"sources":[{"repository":"owner-notes","path":"lessons/05-database-search/02-index-query-optimization.md","url":null,"accessed":null,"anchor":null,"source_digest":"0b4b544b60e20c14ed083aa7c78886e829a0f2d90eb2580fcdbd5d9fa06fb8bf","author":"Chủ sở hữu","license":"Sử dụng nội bộ","attribution":"Diễn đạt lại từ tài liệu nguồn","scope":"Sử dụng nội bộ","parent_digest":null}],"checks":[]}
```
Sai: OFFSET lớn để đọc tiếp danh sách.
Đúng: WHERE id > :last_id ORDER BY id LIMIT :n; cột sắp xếp không duy nhất thì thêm id làm khóa phụ.
Kiểm: review
Không áp dụng khi: Cần nhảy đến trang tùy ý và chấp nhận chi phí.

### Index theo truy vấn
```json library-rule
{"id":"postgresql-query-index","version":"1","scope":"code","level":"advisory","key":null,"value":null,"principles":[],"sources":[{"repository":"owner-notes","path":"lessons/05-database-search/02-index-query-optimization.md","url":null,"accessed":null,"anchor":null,"source_digest":"0b4b544b60e20c14ed083aa7c78886e829a0f2d90eb2580fcdbd5d9fa06fb8bf","author":"Chủ sở hữu","license":"Sử dụng nội bộ","attribution":"Diễn đạt lại từ tài liệu nguồn","scope":"Sử dụng nội bộ","parent_digest":null}],"checks":[]}
```
Sai: Thêm index cho cột chưa được truy vấn.
Đúng: Dựa vào WHERE, ORDER BY và EXPLAIN ANALYZE của truy vấn thực.
Kiểm: review
Không áp dụng khi: Chưa có truy vấn cần tối ưu.

### Giảm khóa migration
```json library-rule
{"id":"postgresql-migration-lock","version":"1","scope":"code","level":"advisory","key":null,"value":null,"principles":[],"sources":[{"repository":"owner-notes","path":"lessons/05-database-search/02-index-query-optimization.md","url":null,"accessed":null,"anchor":null,"source_digest":"0b4b544b60e20c14ed083aa7c78886e829a0f2d90eb2580fcdbd5d9fa06fb8bf","author":"Chủ sở hữu","license":"Sử dụng nội bộ","attribution":"Diễn đạt lại từ tài liệu nguồn","scope":"Sử dụng nội bộ","parent_digest":null}],"checks":[]}
```
Sai: Tạo index thường trên bảng đang phục vụ lớn.
Đúng: CREATE INDEX CONCURRENTLY ngoài transaction block; lỗi giữa chừng để lại index INVALID, phải xóa rồi tạo lại.
Kiểm: review
Không áp dụng khi: Bảng mới, chưa có truy cập đồng thời.

### Giữ hợp đồng truy vấn
```json library-rule
{"id":"postgresql-query-contract","version":"1","scope":"code","level":"required","key":null,"value":null,"principles":["L"],"sources":[{"repository":"owner-notes","path":"lessons/05-database-search/01-postgresql-modeling.md","url":null,"accessed":null,"anchor":null,"source_digest":"232c19df55fd144e3c7db25aa82e39ae4546295345e772d243623d7533808bf9","author":"Chủ sở hữu","license":"Sử dụng nội bộ","attribution":"Diễn đạt lại từ tài liệu nguồn","scope":"Sử dụng nội bộ","parent_digest":null}],"checks":[]}
```
Sai: Thay view một hàng mỗi khách bằng JOIN nhân hàng.
Đúng: View thay thế giữ số hàng và ý nghĩa cột đã hứa.
Kiểm: test
Không áp dụng khi: Caller đã đổi sang hợp đồng mới.

### Tránh tách quá mức
```json library-rule
{"id":"postgresql-simple-query","version":"1","scope":"code","level":"advisory","key":null,"value":null,"principles":["KISS","YAGNI"],"sources":[{"repository":"owner-notes","path":"rules/topics/database.md","url":null,"accessed":null,"anchor":null,"source_digest":"a35f5e2cf933b24994b514c147d6507039fc907c43cc7ec2fe503f953f9f8056","author":"Chủ sở hữu","license":"Sử dụng nội bộ","attribution":"Diễn đạt lại từ tài liệu nguồn","scope":"Sử dụng nội bộ","parent_digest":null}],"checks":[]}
```
Sai: Một SELECT duy nhất qua ba lớp chỉ chuyển tiếp.
Đúng: Gọi SQL trực tiếp; tách khi có biến thể hoặc ranh giới thật.
Kiểm: review
Không áp dụng khi: Lớp đó kiểm soát quyền hoặc cô lập I/O cần thiết.

### SOLID với schema và truy vấn
```json library-rule
{"id":"postgresql-solid-scope","version":"1","scope":"code","level":"advisory","key":null,"value":null,"principles":["S","O","I","D"],"sources":[{"repository":"owner-notes","path":"rules/topics/database.md","url":null,"accessed":null,"anchor":null,"source_digest":"a35f5e2cf933b24994b514c147d6507039fc907c43cc7ec2fe503f953f9f8056","author":"Chủ sở hữu","license":"Sử dụng nội bộ","attribution":"Diễn đạt lại từ tài liệu nguồn","scope":"Sử dụng nội bộ","parent_digest":null}],"checks":[]}
```
Sai: Bọc mỗi bảng bằng một lớp trừu tượng để đủ chữ SOLID.
Đúng: S: mỗi bảng giữ một loại sự thật. I: truy vấn chỉ trả cột cần. O và D thuộc code gọi SQL, không thuộc schema.
Kiểm: review
Không áp dụng khi: Bảng tổng hợp cố ý nhân bản dữ liệu để đọc nhanh.
