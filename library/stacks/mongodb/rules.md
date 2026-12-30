### Client theo tiến trình
```json library-rule
{"id":"mongodb-client","version":"1","scope":"code","level":"required","key":null,"value":null,"principles":[],"sources":[{"repository":"stack-research","path":"mongodb.md","url":null,"accessed":null,"anchor":"Rules","source_digest":"a25b54eb2e59d61c162b9c3e7ccacee39bac27afbcc053ba24d0a016aa61fb68","author":null,"license":null,"attribution":null,"scope":"Nghiên cứu MongoDB","parent_digest":null}],"checks":[]}
```
Sai: `new MongoClient(uri)` trong mỗi request.
Đúng: Driver: `const client = new MongoClient(uri)` tại startup; dùng chung và đóng khi dừng.
Kiểm: review
Không áp dụng khi: Credential khác cần client riêng.

### Mảng có giới hạn
```json library-rule
{"id":"mongodb-array","version":"1","scope":"code","level":"required","key":null,"value":null,"principles":[],"sources":[{"repository":"stack-research","path":"mongodb.md","url":null,"accessed":null,"anchor":"Rules","source_digest":"a25b54eb2e59d61c162b9c3e7ccacee39bac27afbcc053ba24d0a016aa61fb68","author":null,"license":null,"attribution":null,"scope":"Nghiên cứu MongoDB","parent_digest":null}],"checks":[]}
```
Sai: `$push: { recent: event }` không giới hạn.
Đúng: `$push: { recent: { $each: [event], $slice: -20 } }`; giới hạn byte mỗi phần tử.
Kiểm: test
Không áp dụng khi: Lịch sử bắt buộc lưu đủ trong collection riêng.

### Cập nhật nguyên tử
```json library-rule
{"id":"mongodb-atomic","version":"1","scope":"code","level":"required","key":null,"value":null,"principles":[],"sources":[{"repository":"stack-research","path":"mongodb.md","url":null,"accessed":null,"anchor":"Rules","source_digest":"a25b54eb2e59d61c162b9c3e7ccacee39bac27afbcc053ba24d0a016aa61fb68","author":null,"license":null,"attribution":null,"scope":"Nghiên cứu MongoDB","parent_digest":null}],"checks":[]}
```
Sai: đọc `n` rồi `$set: { count: n + 1 }`.
Đúng: `updateOne({ _id }, { $inc: { count: 1 } })`; hoặc lọc revision và kiểm matchedCount.
Kiểm: test
Không áp dụng khi: Không có ghi đồng thời theo hợp đồng.

### Session và retry transaction
```json library-rule
{"id":"mongodb-transaction","version":"1","scope":"code","level":"required","key":null,"value":null,"principles":[],"sources":[{"repository":"stack-research","path":"mongodb.md","url":null,"accessed":null,"anchor":"Rules","source_digest":"a25b54eb2e59d61c162b9c3e7ccacee39bac27afbcc053ba24d0a016aa61fb68","author":null,"license":null,"attribution":null,"scope":"Nghiên cứu MongoDB","parent_digest":null}],"checks":[]}
```
Sai: `await a.updateOne(f, u, { session }); await b.updateOne(g, v)` trong callback.
Đúng: Driver: `await a.updateOne(f,u,{session}); await b.updateOne(g,v,{session})`. Callback chạy lại; ghi outbox, cần replica set.
Kiểm: test
Không áp dụng khi: Một document giữ invariant nguyên tử.

### Filter scalar và strictQuery
```json library-rule
{"id":"mongodb-filter","version":"1","scope":"code","level":"required","key":null,"value":null,"principles":[],"sources":[{"repository":"stack-research","path":"mongodb.md","url":null,"accessed":null,"anchor":"Rules","source_digest":"a25b54eb2e59d61c162b9c3e7ccacee39bac27afbcc053ba24d0a016aa61fb68","author":null,"license":null,"attribution":null,"scope":"Nghiên cứu MongoDB","parent_digest":null}],"checks":["mongodb-check-strict-query"]}
```
Sai: `User.deleteMany(req.body)`; `strictQuery: true` bỏ trường gõ sai: xóa tất cả.
Đúng: Parse scalar rồi `User.findOne({ email })`: `$gt` vẫn qua `'throw'`. Mongoose: `new Schema(fields, { strictQuery: 'throw' })`.
Kiểm: test
Không áp dụng khi: Query builder nội bộ tin cậy.

### Index duy nhất
```json library-rule
{"id":"mongodb-unique","version":"1","scope":"code","level":"required","key":null,"value":null,"principles":[],"sources":[{"repository":"stack-research","path":"mongodb.md","url":null,"accessed":null,"anchor":"Rules","source_digest":"a25b54eb2e59d61c162b9c3e7ccacee39bac27afbcc053ba24d0a016aa61fb68","author":null,"license":null,"attribution":null,"scope":"Nghiên cứu MongoDB","parent_digest":null}],"checks":[]}
```
Sai: `if (!await users.findOne({ email })) await users.insertOne(doc)`.
Đúng: Driver triển khai `createIndex({ email: 1 }, { unique: true })`; phân loại lỗi server code 11000.
Kiểm: test
Không áp dụng khi: Trường không cần duy nhất; trường optional cần partial index.

### Validator server
```json library-rule
{"id":"mongodb-validator","version":"1","scope":"code","level":"required","key":null,"value":null,"principles":[],"sources":[{"repository":"stack-research","path":"mongodb.md","url":null,"accessed":null,"anchor":"Rules","source_digest":"a25b54eb2e59d61c162b9c3e7ccacee39bac27afbcc053ba24d0a016aa61fb68","author":null,"license":null,"attribution":null,"scope":"Nghiên cứu MongoDB","parent_digest":null}],"checks":[]}
```
Sai: `users.insertOne(body as UserDoc)` chỉ ép kiểu.
Đúng: Driver ghi DTO đã parse; server dùng `validator: { $jsonSchema: schema }` cho mọi writer.
Kiểm: test
Không áp dụng khi: Migration có quyền bypass và hậu kiểm.

### Write concern và đọc sau ghi
```json library-rule
{"id":"mongodb-concern","version":"1","scope":"code","level":"required","key":null,"value":null,"principles":[],"sources":[{"repository":"stack-research","path":"mongodb.md","url":null,"accessed":null,"anchor":"Rules","source_digest":"a25b54eb2e59d61c162b9c3e7ccacee39bac27afbcc053ba24d0a016aa61fb68","author":null,"license":null,"attribution":null,"scope":"Nghiên cứu MongoDB","parent_digest":null}],"checks":[]}
```
Sai: `insertOne(doc, { writeConcern: { w: 0 } })` cho dữ liệu cần bền.
Đúng: Driver chọn `writeConcern: { w: 'majority' }` và đọc ngay từ primary. Timeout chưa xác định kết quả.
Kiểm: review
Không áp dụng khi: Dữ liệu cho phép mất hoặc đọc cũ theo hợp đồng.

### Index theo truy vấn
```json library-rule
{"id":"mongodb-index","version":"1","scope":"code","level":"advisory","key":null,"value":null,"principles":[],"sources":[{"repository":"stack-research","path":"mongodb.md","url":null,"accessed":null,"anchor":"Rules","source_digest":"a25b54eb2e59d61c162b9c3e7ccacee39bac27afbcc053ba24d0a016aa61fb68","author":null,"license":null,"attribution":null,"scope":"Nghiên cứu MongoDB","parent_digest":null}],"checks":[]}
```
Sai: `createIndex({ createdAt: 1 })` cho mọi query.
Đúng: Với equality email và sort thời gian, thử `createIndex({ email: 1, createdAt: -1 })`, đo explain.
Kiểm: review
Không áp dụng khi: Scan được chọn sau khi đo.

### Bulk có thể ghi một phần
```json library-rule
{"id":"mongodb-bulk","version":"1","scope":"code","level":"required","key":null,"value":null,"principles":[],"sources":[{"repository":"stack-research","path":"mongodb.md","url":null,"accessed":null,"anchor":"Rules","source_digest":"a25b54eb2e59d61c162b9c3e7ccacee39bac27afbcc053ba24d0a016aa61fb68","author":null,"license":null,"attribution":null,"scope":"Nghiên cứu MongoDB","parent_digest":null}],"checks":[]}
```
Sai: `catch { return { inserted: 0 } }` sau `bulkWrite`.
Đúng: Driver phân loại lỗi và partial result; ordered dừng tại lỗi, không rollback các write trước.
Kiểm: test
Không áp dụng khi: Các write nằm trong transaction đã abort.

### Biên BSON và JSON
```json library-rule
{"id":"mongodb-bson","version":"1","scope":"code","level":"required","key":null,"value":null,"principles":[],"sources":[{"repository":"stack-research","path":"mongodb.md","url":null,"accessed":null,"anchor":"Rules","source_digest":"a25b54eb2e59d61c162b9c3e7ccacee39bac27afbcc053ba24d0a016aa61fb68","author":null,"license":null,"attribution":null,"scope":"Nghiên cứu MongoDB","parent_digest":null}],"checks":[]}
```
Sai: `Number(row.amount.toString())` làm mất chính xác Decimal128.
Đúng: `{ id: row._id.toHexString(), amount: row.amount.toString(), at: row.at.toISOString() }`.
Kiểm: test
Không áp dụng khi: Endpoint dùng EJSON có hợp đồng riêng.

### Ranh giới repository
```json library-rule
{"id":"mongodb-solid","version":"1","scope":"code","level":"advisory","key":null,"value":null,"principles":["S","O","L","I","D"],"sources":[{"repository":"stack-research","path":"mongodb.md","url":null,"accessed":null,"anchor":"SOLID","source_digest":"a25b54eb2e59d61c162b9c3e7ccacee39bac27afbcc053ba24d0a016aa61fb68","author":null,"license":null,"attribution":null,"scope":"Nghiên cứu MongoDB","parent_digest":null}],"checks":[]}
```
Sai: `handler()` vừa parse HTTP vừa gọi Mongo và quyết định nghiệp vụ.
Đúng: `service(repo)` nhận cổng nhỏ; adapter giữ query, hai adapter giữ cùng hợp đồng lỗi và kết quả. Không chia lớp cho mỗi query.
Kiểm: review
Không áp dụng khi: Script dùng một lần.
