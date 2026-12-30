### Đồng bộ schema
```json library-rule
{"id":"typeorm-schema","version":"1","scope":"code","level":"required","key":null,"value":null,"principles":[],"sources":[{"repository":"stack-research","path":"typeorm.md","url":null,"accessed":null,"anchor":"TO-R01","source_digest":"eb2ca5ca94d97dbab030528b417e788d8f17965eb278083ad2943837a0fb4d8f","author":null,"license":null,"attribution":null,"scope":"Sử dụng nội bộ","parent_digest":null}],"checks":["typeorm-check-synchronize"]}
```
Sai: `synchronize: true` trên DB cần giữ.
Đúng: `synchronize: false`; dùng migration đã duyệt.
Kiểm: test
Không áp dụng khi: DB fixture dùng một lần.

### Manager giao dịch
```json library-rule
{"id":"typeorm-transaction","version":"1","scope":"code","level":"required","key":null,"value":null,"principles":[],"sources":[{"repository":"stack-research","path":"typeorm.md","url":null,"accessed":null,"anchor":"TO-R02","source_digest":"eb2ca5ca94d97dbab030528b417e788d8f17965eb278083ad2943837a0fb4d8f","author":null,"license":null,"attribution":null,"scope":"Sử dụng nội bộ","parent_digest":null}],"checks":[]}
```
Sai: Dùng repository ngoài `ds.transaction`.
Đúng: `ds.transaction(em => em.getRepository(Account).update({id}, patch))`.
Kiểm: test
Không áp dụng khi: Đã dùng `em.getRepository` hay `em.withRepository`.

### Chủ QueryRunner
```json library-rule
{"id":"typeorm-runner","version":"1","scope":"code","level":"required","key":null,"value":null,"principles":[],"sources":[{"repository":"stack-research","path":"typeorm.md","url":null,"accessed":null,"anchor":"TO-R03","source_digest":"eb2ca5ca94d97dbab030528b417e788d8f17965eb278083ad2943837a0fb4d8f","author":null,"license":null,"attribution":null,"scope":"Sử dụng nội bộ","parent_digest":null}],"checks":[]}
```
Sai: Commit rồi bỏ runner đang giữ kết nối.
Đúng: `try { await qr.connect() } finally { await qr.release() }` ở chủ sở hữu.
Kiểm: test
Không áp dụng khi: Hàm mượn runner từ chủ khác.

### Khóa truy vấn
```json library-rule
{"id":"typeorm-key","version":"1","scope":"code","level":"required","key":null,"value":null,"principles":[],"sources":[{"repository":"stack-research","path":"typeorm.md","url":null,"accessed":null,"anchor":"TO-R04","source_digest":"eb2ca5ca94d97dbab030528b417e788d8f17965eb278083ad2943837a0fb4d8f","author":null,"license":null,"attribution":null,"scope":"Sử dụng nội bộ","parent_digest":null}],"checks":[]}
```
Sai: `repo.findOneBy({id})` khi ID có thể thiếu.
Đúng: `if (!id) throw Error("INVALID_ID"); await repo.findOneBy({id})`.
Kiểm: test
Không áp dụng khi: Danh sách có giới hạn không lọc ID.

### Cột patch
```json library-rule
{"id":"typeorm-patch","version":"1","scope":"code","level":"required","key":null,"value":null,"principles":[],"sources":[{"repository":"stack-research","path":"typeorm.md","url":null,"accessed":null,"anchor":"TO-R05","source_digest":"eb2ca5ca94d97dbab030528b417e788d8f17965eb278083ad2943837a0fb4d8f","author":null,"license":null,"attribution":null,"scope":"Sử dụng nội bộ","parent_digest":null}],"checks":[]}
```
Sai: Sửa entity cũ rồi `repo.save(old)`.
Đúng: `const r = await repo.update({id}, {label});` kiểm `r.affected === 1`.
Kiểm: test
Không áp dụng khi: Graph cần cascade hoặc hook và đã kiểm đồng thời.

### Điều kiện phiên bản
```json library-rule
{"id":"typeorm-version","version":"1","scope":"code","level":"required","key":null,"value":null,"principles":[],"sources":[{"repository":"stack-research","path":"typeorm.md","url":null,"accessed":null,"anchor":"TO-R06","source_digest":"eb2ca5ca94d97dbab030528b417e788d8f17965eb278083ad2943837a0fb4d8f","author":null,"license":null,"attribution":null,"scope":"Sử dụng nội bộ","parent_digest":null}],"checks":[]}
```
Sai: Tin `@VersionColumn` tự chặn ghi cũ.
Đúng: `repo.update({id, version: expected}, {label})`; kiểm `affected === 1`.
Kiểm: test
Không áp dụng khi: Đã test khóa bi quan trong giao dịch.

### Ràng buộc unique
```json library-rule
{"id":"typeorm-unique","version":"1","scope":"code","level":"required","key":null,"value":null,"principles":[],"sources":[{"repository":"stack-research","path":"typeorm.md","url":null,"accessed":null,"anchor":"TO-R07","source_digest":"eb2ca5ca94d97dbab030528b417e788d8f17965eb278083ad2943837a0fb4d8f","author":null,"license":null,"attribution":null,"scope":"Sử dụng nội bộ","parent_digest":null}],"checks":[]}
```
Sai: `if (!await repo.existsBy({key})) await repo.insert(input)`.
Đúng: Unique constraint; `repo.insert(input)`, chỉ xử lý `23505` của constraint dự kiến.
Kiểm: test
Không áp dụng khi: Upsert cố ý cập nhật hàng cũ.

### DDL migration
```json library-rule
{"id":"typeorm-migration","version":"1","scope":"code","level":"required","key":null,"value":null,"principles":[],"sources":[{"repository":"stack-research","path":"typeorm.md","url":null,"accessed":null,"anchor":"TO-R08","source_digest":"eb2ca5ca94d97dbab030528b417e788d8f17965eb278083ad2943837a0fb4d8f","author":null,"license":null,"attribution":null,"scope":"Sử dụng nội bộ","parent_digest":null}],"checks":[]}
```
Sai: Tin diff: đổi `varchar` có thể sinh DROP rồi ADD làm mất cột.
Đúng: Thử trên hàng cũ; đọc từng DDL, ví dụ `ALTER COLUMN label TYPE varchar(240)`.
Kiểm: test
Không áp dụng khi: Xóa dữ liệu đã được duyệt.

### Số câu truy vấn relation
```json library-rule
{"id":"typeorm-queries","version":"1","scope":"code","level":"advisory","key":null,"value":null,"principles":[],"sources":[{"repository":"stack-research","path":"typeorm.md","url":null,"accessed":null,"anchor":"TO-R09","source_digest":"eb2ca5ca94d97dbab030528b417e788d8f17965eb278083ad2943837a0fb4d8f","author":null,"license":null,"attribution":null,"scope":"Sử dụng nội bộ","parent_digest":null}],"checks":[]}
```
Sai: Trong vòng lặp gọi `entryRepo.findBy({accountId: a.id})`.
Đúng: Đếm SELECT; gom `findBy({accountId: In(ids)})` khi có `ids`.
Kiểm: test
Không áp dụng khi: Batch đã đo và giới hạn query.

### Tham số và định danh SQL
```json library-rule
{"id":"typeorm-sql","version":"1","scope":"code","level":"required","key":null,"value":null,"principles":[],"sources":[{"repository":"stack-research","path":"typeorm.md","url":null,"accessed":null,"anchor":"TO-R10","source_digest":"eb2ca5ca94d97dbab030528b417e788d8f17965eb278083ad2943837a0fb4d8f","author":null,"license":null,"attribution":null,"scope":"Sử dụng nội bộ","parent_digest":null}],"checks":[]}
```
Sai: Nối input vào `where` hoặc `orderBy(input)`.
Đúng: `qb.where("a.label = :label", {label}).orderBy(columns[key], direction)` sau allow-list key và hướng.
Kiểm: test
Không áp dụng khi: Expression là hằng không chứa input.

### Độ chính xác kiểu dữ liệu
```json library-rule
{"id":"typeorm-precision","version":"1","scope":"code","level":"required","key":null,"value":null,"principles":[],"sources":[{"repository":"stack-research","path":"typeorm.md","url":null,"accessed":null,"anchor":"TO-R11","source_digest":"eb2ca5ca94d97dbab030528b417e788d8f17965eb278083ad2943837a0fb4d8f","author":null,"license":null,"attribution":null,"scope":"Sử dụng nội bộ","parent_digest":null}],"checks":[]}
```
Sai: `Number(row.id)` và `Number(row.balance)`; bỏ múi giờ.
Đúng: Giữ bigint, numeric dạng chuỗi; test round trip thời điểm có múi giờ.
Kiểm: test
Không áp dụng khi: Miền an toàn đã kiểm, không cần múi giờ.

### Trạng thái relation và cascade
```json library-rule
{"id":"typeorm-relations","version":"1","scope":"code","level":"required","key":null,"value":null,"principles":[],"sources":[{"repository":"stack-research","path":"typeorm.md","url":null,"accessed":null,"anchor":"TO-R12","source_digest":"eb2ca5ca94d97dbab030528b417e788d8f17965eb278083ad2943837a0fb4d8f","author":null,"license":null,"attribution":null,"scope":"Sử dụng nội bộ","parent_digest":null}],"checks":[]}
```
Sai: `entries: Entry[] = []` khi chưa nạp relation; bật cascade bừa.
Đúng: `entries?: Entry[]`; chỉ gán khi muốn đổi liên kết, xét từng cascade.
Kiểm: test
Không áp dụng khi: Aggregate mới cố ý rỗng.

### Vòng đời pool
```json library-rule
{"id":"typeorm-pool","version":"1","scope":"code","level":"required","key":null,"value":null,"principles":[],"sources":[{"repository":"stack-research","path":"typeorm.md","url":null,"accessed":null,"anchor":"TO-R14","source_digest":"eb2ca5ca94d97dbab030528b417e788d8f17965eb278083ad2943837a0fb4d8f","author":null,"license":null,"attribution":null,"scope":"Sử dụng nội bộ","parent_digest":null}],"checks":[]}
```
Sai: Mỗi request gọi `new DataSource(options).initialize()`.
Đúng: Bootstrap giữ một DataSource, đóng khi dừng; NestJS dùng singleton.
Kiểm: test
Không áp dụng khi: Cache nhiều DB tenant có giới hạn và đóng khi loại bỏ.

### Biên repository
```json library-rule
{"id":"typeorm-solid","version":"1","scope":"code","level":"advisory","key":null,"value":null,"principles":["S","O","L","I","D"],"sources":[{"repository":"stack-research","path":"typeorm.md","url":null,"accessed":null,"anchor":"SOLID","source_digest":"eb2ca5ca94d97dbab030528b417e788d8f17965eb278083ad2943837a0fb4d8f","author":null,"license":null,"attribution":null,"scope":"Sử dụng nội bộ","parent_digest":null}],"checks":[]}
```
Sai: Service tự tạo DataSource; fake update luôn báo một hàng.
Đúng: Có biến thể: tiêm cổng hẹp; fake giữ conflict, migration giữ DDL.
Kiểm: review
Không áp dụng khi: Một query đơn giản gọi trực tiếp rõ hơn.
