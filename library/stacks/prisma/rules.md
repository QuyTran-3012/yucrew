### Pool
```json library-rule
{"id":"prisma-client","version":"1","scope":"code","level":"required","key":null,"value":null,"principles":["S","D"],"sources":[{"repository":"stack-research","path":"prisma.md","url":null,"accessed":null,"anchor":"PRISMA-R01","source_digest":"f0ceb56561b190251feb580720b10f2e65ffccfeaed6b5f459b8673d4a12ac93","author":null,"license":null,"attribution":null,"scope":"Nghiên cứu nội bộ","parent_digest":null}],"checks":[]}
```
Sai: Handler tạo client mới.
Đúng: Tạo một client; handler dùng `sharedDb.user.count()`.
Kiểm: test vòng đời, kết nối.
Không áp dụng khi: Script độc lập đóng client trong `finally`.

### Ghi hàng loạt
```json library-rule
{"id":"prisma-scope","version":"1","scope":"code","level":"required","key":null,"value":null,"principles":[],"sources":[{"repository":"stack-research","path":"prisma.md","url":null,"accessed":null,"anchor":"PRISMA-R02","source_digest":"f0ceb56561b190251feb580720b10f2e65ffccfeaed6b5f459b8673d4a12ac93","author":null,"license":null,"attribution":null,"scope":"Nghiên cứu nội bộ","parent_digest":null}],"checks":[]}
```
Sai: `db.user.deleteMany({})` từ request.
Đúng: Kiểm `id` rồi `db.user.deleteMany({where: {id}})`.
Kiểm: test phạm vi.
Không áp dụng khi: Bảo trì toàn bảng có kế hoạch riêng.

### Điều kiện undefined
```json library-rule
{"id":"prisma-undefined","version":"1","scope":"code","level":"required","key":null,"value":null,"principles":[],"sources":[{"repository":"stack-research","path":"prisma.md","url":null,"accessed":null,"anchor":"PRISMA-R03","source_digest":"f0ceb56561b190251feb580720b10f2e65ffccfeaed6b5f459b8673d4a12ac93","author":null,"license":null,"attribution":null,"scope":"Nghiên cứu nội bộ","parent_digest":null}],"checks":[]}
```
Sai: `db.user.deleteMany({where: {id: input.id}})` khi id có thể thiếu.
Đúng: `if (input.id === undefined) throw Error()` rồi dùng id.
Kiểm: test thiếu selector.
Không áp dụng khi: Chủ động bỏ trường tùy chọn.

### Transaction
```json library-rule
{"id":"prisma-transaction","version":"1","scope":"code","level":"required","key":null,"value":null,"principles":["S"],"sources":[{"repository":"stack-research","path":"prisma.md","url":null,"accessed":null,"anchor":"PRISMA-R04","source_digest":"f0ceb56561b190251feb580720b10f2e65ffccfeaed6b5f459b8673d4a12ac93","author":null,"license":null,"attribution":null,"scope":"Nghiên cứu nội bộ","parent_digest":null}],"checks":[]}
```
Sai: Trong callback ghi bằng `db.user.create(...)`.
Đúng: Mọi ghi nguyên tử dùng `tx.user.create(...)`.
Kiểm: test rollback.
Không áp dụng khi: Việc độc lập sau commit.

### Transaction ngắn
```json library-rule
{"id":"prisma-transaction-time","version":"1","scope":"code","level":"required","key":null,"value":null,"principles":[],"sources":[{"repository":"stack-research","path":"prisma.md","url":null,"accessed":null,"anchor":"PRISMA-R05","source_digest":"f0ceb56561b190251feb580720b10f2e65ffccfeaed6b5f459b8673d4a12ac93","author":null,"license":null,"attribution":null,"scope":"Nghiên cứu nội bộ","parent_digest":null}],"checks":[]}
```
Sai: `db.$transaction(async tx => { await fetch(url); return tx.user.count() })`.
Đúng: Gọi mạng trước; `db.$transaction(tx => apply(tx, input))`.
Kiểm: review và test timeout.
Không áp dụng khi: Không có I/O mạng.

### Retry transaction
```json library-rule
{"id":"prisma-retry","version":"1","scope":"code","level":"required","key":null,"value":null,"principles":[],"sources":[{"repository":"stack-research","path":"prisma.md","url":null,"accessed":null,"anchor":"PRISMA-R06","source_digest":"f0ceb56561b190251feb580720b10f2e65ffccfeaed6b5f459b8673d4a12ac93","author":null,"license":null,"attribution":null,"scope":"Nghiên cứu nội bộ","parent_digest":null}],"checks":[]}
```
Sai: Bắt mọi lỗi rồi chạy lại vô hạn.
Đúng: `withSerializableRetry(db, tx => apply(tx, command))`: chỉ P2034, hoặc P2010 có mã gốc `40001`; giới hạn lượt; chạy lại callback.
Kiểm: test retry và lỗi khác.
Không áp dụng khi: Không cần retry.

### Xung đột khóa
```json library-rule
{"id":"prisma-conflict","version":"1","scope":"code","level":"required","key":null,"value":null,"principles":[],"sources":[{"repository":"stack-research","path":"prisma.md","url":null,"accessed":null,"anchor":"Rules","source_digest":"f0ceb56561b190251feb580720b10f2e65ffccfeaed6b5f459b8673d4a12ac93","author":null,"license":null,"attribution":null,"scope":"Nghiên cứu nội bộ","parent_digest":null}],"checks":[]}
```
Sai: `catch (e) { return conflict }` sau upsert.
Đúng: `catch (e) { if (isExpectedP2002(e)) return conflict; throw e }`; helper kiểm mã và khóa.
Kiểm: test tranh chấp và lỗi khác.
Không áp dụng khi: Khóa không rõ: ném lỗi.

### Query lặp
```json library-rule
{"id":"prisma-queries","version":"1","scope":"code","level":"advisory","key":null,"value":null,"principles":[],"sources":[{"repository":"stack-research","path":"prisma.md","url":null,"accessed":null,"anchor":"PRISMA-R09","source_digest":"f0ceb56561b190251feb580720b10f2e65ffccfeaed6b5f459b8673d4a12ac93","author":null,"license":null,"attribution":null,"scope":"Nghiên cứu nội bộ","parent_digest":null}],"checks":[]}
```
Sai: `for (const u of users) await db.post.findMany({where:{authorId:u.id}})`.
Đúng: `db.user.findMany({include:{posts:true}})`; đo số query.
Kiểm: test đếm SQL.
Không áp dụng khi: Tải riêng khi người dùng mở.

### SQL thô
```json library-rule
{"id":"prisma-raw","version":"1","scope":"code","level":"required","key":null,"value":null,"principles":[],"sources":[{"repository":"stack-research","path":"prisma.md","url":null,"accessed":null,"anchor":"PRISMA-R10","source_digest":"f0ceb56561b190251feb580720b10f2e65ffccfeaed6b5f459b8673d4a12ac93","author":null,"license":null,"attribution":null,"scope":"Nghiên cứu nội bộ","parent_digest":null}],"checks":["prisma-check-unsafe-raw"]}
```
Sai: `db.$queryRawUnsafe("SELECT ... " + input)`.
Đúng: ``db.$queryRaw(Prisma.sql`SELECT id FROM "User" WHERE email = ${email}`)``.
Kiểm: test input có dấu nháy.
Không áp dụng khi: SQL tĩnh đã duyệt; identifier cần allowlist.

### Cột bắt buộc
```json library-rule
{"id":"prisma-migration","version":"1","scope":"code","level":"required","key":null,"value":null,"principles":[],"sources":[{"repository":"stack-research","path":"prisma.md","url":null,"accessed":null,"anchor":"PRISMA-R11","source_digest":"f0ceb56561b190251feb580720b10f2e65ffccfeaed6b5f459b8673d4a12ac93","author":null,"license":null,"attribution":null,"scope":"Nghiên cứu nội bộ","parent_digest":null}],"checks":[]}
```
Sai: `ALTER TABLE "User" ADD COLUMN name TEXT NOT NULL` khi có hàng.
Đúng: `ALTER TABLE "User" ADD COLUMN name TEXT`; backfill, kiểm rồi đặt NOT NULL.
Kiểm: test dữ liệu cũ.
Không áp dụng khi: Bảng rỗng hoặc default hợp lệ.

### Deploy và shadow database
```json library-rule
{"id":"prisma-deploy","version":"1","scope":"code","level":"required","key":null,"value":null,"principles":[],"sources":[{"repository":"stack-research","path":"prisma.md","url":null,"accessed":null,"anchor":"PRISMA-R12","source_digest":"f0ceb56561b190251feb580720b10f2e65ffccfeaed6b5f459b8673d4a12ac93","author":null,"license":null,"attribution":null,"scope":"Nghiên cứu nội bộ","parent_digest":null}],"checks":[]}
```
Sai: Production chạy `prisma migrate reset --force`.
Đúng: Review SQL rồi `prisma migrate deploy`; shadow là database riêng.
Kiểm: review và test DB tạm.
Không áp dụng khi: Reset chỉ dùng DB disposable.

### Kiểu qua biên
```json library-rule
{"id":"prisma-boundary","version":"1","scope":"code","level":"required","key":null,"value":null,"principles":[],"sources":[{"repository":"stack-research","path":"prisma.md","url":null,"accessed":null,"anchor":"PRISMA-R13","source_digest":"f0ceb56561b190251feb580720b10f2e65ffccfeaed6b5f459b8673d4a12ac93","author":null,"license":null,"attribution":null,"scope":"Nghiên cứu nội bộ","parent_digest":null}],"checks":[]}
```
Sai: `JSON.stringify(row)` khi row chứa BigInt; ép Decimal qua Number.
Đúng: `{id: row.id.toString(), total: row.total.toString()}`; phân biệt `Prisma.DbNull` và `Prisma.JsonNull`.
Kiểm: test round trip và hai loại null.
Không áp dụng khi: Binary có schema riêng.

### Phân trang
```json library-rule
{"id":"prisma-paging","version":"1","scope":"code","level":"required","key":null,"value":null,"principles":[],"sources":[{"repository":"stack-research","path":"prisma.md","url":null,"accessed":null,"anchor":"PRISMA-R14","source_digest":"f0ceb56561b190251feb580720b10f2e65ffccfeaed6b5f459b8673d4a12ac93","author":null,"license":null,"attribution":null,"scope":"Nghiên cứu nội bộ","parent_digest":null}],"checks":[]}
```
Sai: `db.post.findMany({take:20})` không có thứ tự.
Đúng: `db.post.findMany({take:20, orderBy:{id:"asc"}})`; cursor dùng cùng thứ tự duy nhất.
Kiểm: test cursor.
Không áp dụng khi: Không phân trang.

### SOLID Prisma
```json library-rule
{"id":"prisma-solid","version":"1","scope":"code","level":"advisory","key":null,"value":null,"principles":["O","L","I","D"],"sources":[{"repository":"stack-research","path":"prisma.md","url":null,"accessed":null,"anchor":"SOLID","source_digest":"f0ceb56561b190251feb580720b10f2e65ffccfeaed6b5f459b8673d4a12ac93","author":null,"license":null,"attribution":null,"scope":"Nghiên cứu nội bộ","parent_digest":null}],"checks":[]}
```
Sai: Domain import singleton; mock `findUnique` luôn trả object.
Đúng: Inject `Pick<PrismaClient, "user">`; mock giữ `User | null` và lỗi.
Kiểm: review và test null.
Không áp dụng khi: Use case nhỏ không cần port riêng.
