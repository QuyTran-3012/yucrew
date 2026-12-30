### Hạn cache
```json library-rule
{"id":"redis-ttl","version":"1","scope":"code","level":"required","key":null,"value":null,"principles":[],"sources":[{"repository":"stack-research","path":"redis.md","url":null,"accessed":null,"anchor":"RD-01","source_digest":"e6526c52958ae8c12dac157e2d617beb14a9656e1e877e5f419f1460e5e52165","author":null,"license":null,"attribution":null,"scope":"Nghiên cứu nội bộ","parent_digest":null}],"checks":[]}
```
Sai: `set(k,v); expire(k,t)`.
Đúng: `set(k,v,{expiration:{type:"EX",value:t}})`; ghi lại dùng `KEEPTTL` nếu đã có hạn, hoặc đặt hạn mới.
Kiểm: test PTTL sau ghi và ghi lại.
Không áp dụng khi: key bền.

### Sở hữu khóa
```json library-rule
{"id":"redis-lock","version":"1","scope":"code","level":"required","key":null,"value":null,"principles":[],"sources":[{"repository":"stack-research","path":"redis.md","url":null,"accessed":null,"anchor":"RD-03","source_digest":"e6526c52958ae8c12dac157e2d617beb14a9656e1e877e5f419f1460e5e52165","author":null,"license":null,"attribution":null,"scope":"Nghiên cứu nội bộ","parent_digest":null}],"checks":[]}
```
Sai: `setNX(k,owner); pExpire(k,t); del(k)`.
Đúng: `set(k,owner,{condition:"NX",expiration:{type:"PX",value:t}})`; trả bằng Lua so sánh owner rồi DEL.
Kiểm: test owner mới không bị xóa.
Không áp dụng khi: Không có lease.

### Fencing ngoài Redis
```json library-rule
{"id":"redis-fence","version":"1","scope":"code","level":"required","key":null,"value":null,"principles":[],"sources":[{"repository":"stack-research","path":"redis.md","url":null,"accessed":null,"anchor":"RD-04","source_digest":"e6526c52958ae8c12dac157e2d617beb14a9656e1e877e5f419f1460e5e52165","author":null,"license":null,"attribution":null,"scope":"Nghiên cứu nội bộ","parent_digest":null}],"checks":[]}
```
Sai: `if (lease) storage.write(v)`.
Đúng: `storage.writeIfNewer(fence,v)`; fence bền, tăng; từ chối fence cũ.
Kiểm: test worker cũ ghi sau worker mới.
Không áp dụng khi: việc trùng idempotent được phép.

### Đổi nguồn, cache
```json library-rule
{"id":"redis-invalidate","version":"1","scope":"code","level":"required","key":null,"value":null,"principles":[],"sources":[{"repository":"stack-research","path":"redis.md","url":null,"accessed":null,"anchor":"RD-05","source_digest":"e6526c52958ae8c12dac157e2d617beb14a9656e1e877e5f419f1460e5e52165","author":null,"license":null,"attribution":null,"scope":"Nghiên cứu nội bộ","parent_digest":null}],"checks":[]}
```
Sai: `del(k); db.commit()`.
Đúng: `db.commitWithOutbox(change)` rồi xóa cache; version chặn refill cũ.
Kiểm: test crash và refill cũ.
Không áp dụng khi: Chấp nhận stale theo TTL.

### Miss và lỗi nguồn
```json library-rule
{"id":"redis-miss","version":"1","scope":"code","level":"required","key":null,"value":null,"principles":[],"sources":[{"repository":"stack-research","path":"redis.md","url":null,"accessed":null,"anchor":"RD-06","source_digest":"e6526c52958ae8c12dac157e2d617beb14a9656e1e877e5f419f1460e5e52165","author":null,"license":null,"attribution":null,"scope":"Nghiên cứu nội bộ","parent_digest":null}],"checks":[]}
```
Sai: `return !raw ? load() : raw`.
Đúng: `raw === null ? singleFlight(k,load) : raw`; giới hạn loader; lỗi cache đọc nguồn, lỗi nguồn phải lan.
Kiểm: test đồng thời, chuỗi rỗng và lỗi nguồn.
Không áp dụng khi: Không có cache.

### Quét key
```json library-rule
{"id":"redis-scan","version":"1","scope":"code","level":"required","key":null,"value":null,"principles":[],"sources":[{"repository":"stack-research","path":"redis.md","url":null,"accessed":null,"anchor":"RD-07","source_digest":"e6526c52958ae8c12dac157e2d617beb14a9656e1e877e5f419f1460e5e52165","author":null,"license":null,"attribution":null,"scope":"Nghiên cứu nội bộ","parent_digest":null}],"checks":["redis-check-keys"]}
```
Sai: `c.keys("app:*")`.
Đúng: `for await (const keys of c.scanIterator({COUNT:100})) { if (keys.length) await c.mGet(keys); }`; chịu key trùng.
Kiểm: test batch.
Không áp dụng khi: Fixture offline nhỏ.

### Tách dữ liệu bền
```json library-rule
{"id":"redis-isolation","version":"1","scope":"code","level":"required","key":null,"value":null,"principles":[],"sources":[{"repository":"stack-research","path":"redis.md","url":null,"accessed":null,"anchor":"RD-08","source_digest":"e6526c52958ae8c12dac157e2d617beb14a9656e1e877e5f419f1460e5e52165","author":null,"license":null,"attribution":null,"scope":"Nghiên cứu nội bộ","parent_digest":null}],"checks":[]}
```
Sai: `allkeys-lru` cho cache và job duy nhất.
Đúng: Cache riêng; job: `noeviction`, persistence, backup, xử lý OOM.
Kiểm: review topology; test restore.
Không áp dụng khi: Dữ liệu tái tạo được.

### Xử lý việc bền
```json library-rule
{"id":"redis-stream","version":"1","scope":"code","level":"required","key":null,"value":null,"principles":[],"sources":[{"repository":"stack-research","path":"redis.md","url":null,"accessed":null,"anchor":"RD-10","source_digest":"e6526c52958ae8c12dac157e2d617beb14a9656e1e877e5f419f1460e5e52165","author":null,"license":null,"attribution":null,"scope":"Nghiên cứu nội bộ","parent_digest":null}],"checks":[]}
```
Sai: `publish(channel,job)` hoặc ACK trước xử lý.
Đúng: `await durableProcessOnce(id); await c.xAck(stream,group,id)`; nhận pending bằng XAUTOCLAIM có cursor. Chọn RPO.
Kiểm: test mất worker và giao trùng.
Không áp dụng khi: Cho phép mất tin.

### Lỗi giữa lệnh
```json library-rule
{"id":"redis-atomic","version":"1","scope":"code","level":"required","key":null,"value":null,"principles":[],"sources":[{"repository":"stack-research","path":"redis.md","url":null,"accessed":null,"anchor":"RD-11","source_digest":"e6526c52958ae8c12dac157e2d617beb14a9656e1e877e5f419f1460e5e52165","author":null,"license":null,"attribution":null,"scope":"Nghiên cứu nội bộ","parent_digest":null}],"checks":[]}
```
Sai: `multi().set(k,"x").lPush(k,"v").exec()` rồi giả định rollback.
Đúng: Kiểm dữ liệu trước khi ghi; EXEC lỗi thì đọc `MultiErrorReply.replies`: lệnh khác đã ghi. Lua cũng vậy.
Kiểm: test lỗi giữa các lệnh.
Không áp dụng khi: Chỉ đọc.

### Hạn bộ đếm
```json library-rule
{"id":"redis-rate","version":"1","scope":"code","level":"required","key":null,"value":null,"principles":[],"sources":[{"repository":"stack-research","path":"redis.md","url":null,"accessed":null,"anchor":"RD-12","source_digest":"e6526c52958ae8c12dac157e2d617beb14a9656e1e877e5f419f1460e5e52165","author":null,"license":null,"attribution":null,"scope":"Nghiên cứu nội bộ","parent_digest":null}],"checks":[]}
```
Sai: `incr(k); pExpire(k,t)`.
Đúng: `eval(rateScript,{keys:[k],arguments:[String(t)]})`: script kiểm t rồi INCR và đặt hạn.
Kiểm: test đồng thời và PTTL.
Không áp dụng khi: Counter không hết hạn.

### Kết nối
```json library-rule
{"id":"redis-connection","version":"1","scope":"code","level":"required","key":null,"value":null,"principles":[],"sources":[{"repository":"stack-research","path":"redis.md","url":null,"accessed":null,"anchor":"RD-13","source_digest":"e6526c52958ae8c12dac157e2d617beb14a9656e1e877e5f419f1460e5e52165","author":null,"license":null,"attribution":null,"scope":"Nghiên cứu nội bộ","parent_digest":null}],"checks":[]}
```
Sai: `createClient()` mỗi request không listener.
Đúng: Owner: `c.on("error", onError); await c.connect()`; drain, close; quá hạn destroy.
Kiểm: test lỗi kết nối và shutdown.
Không áp dụng khi: subscription dùng client riêng.

### Retry
```json library-rule
{"id":"redis-retry","version":"1","scope":"code","level":"required","key":null,"value":null,"principles":[],"sources":[{"repository":"stack-research","path":"redis.md","url":null,"accessed":null,"anchor":"RD-14","source_digest":"e6526c52958ae8c12dac157e2d617beb14a9656e1e877e5f419f1460e5e52165","author":null,"license":null,"attribution":null,"scope":"Nghiên cứu nội bộ","parent_digest":null}],"checks":[]}
```
Sai: `catch { await c.incr(k) }`.
Đúng: `await reconcile(operationId)` trước retry; timeout không chứng minh chưa chạy.
Kiểm: test mất reply sau thực thi.
Không áp dụng khi: Đọc có retry giới hạn.

### Nguồn script
```json library-rule
{"id":"redis-script","version":"1","scope":"code","level":"required","key":null,"value":null,"principles":[],"sources":[{"repository":"stack-research","path":"redis.md","url":null,"accessed":null,"anchor":"RD-15","source_digest":"e6526c52958ae8c12dac157e2d617beb14a9656e1e877e5f419f1460e5e52165","author":null,"license":null,"attribution":null,"scope":"Nghiên cứu nội bộ","parent_digest":null}],"checks":[]}
```
Sai: `eval(request.body,...)`.
Đúng: `eval(fixedScript,{keys:[k],arguments:[value]})`; key ở KEYS, value ở ARGV.
Kiểm: review nguồn script.
Không áp dụng khi: Không dùng script.

### Adapter
```json library-rule
{"id":"redis-solid","version":"1","scope":"code","level":"advisory","key":null,"value":null,"principles":["S","O","L","I","D"],"sources":[{"repository":"stack-research","path":"redis.md","url":null,"accessed":null,"anchor":"SOLID","source_digest":"e6526c52958ae8c12dac157e2d617beb14a9656e1e877e5f419f1460e5e52165","author":null,"license":null,"attribution":null,"scope":"Nghiên cứu nội bộ","parent_digest":null}],"checks":[]}
```
Sai: `domain` tạo Redis client và ôm mọi lệnh.
Đúng: Domain nhận port cache; adapter nhận loader/validator; test TTL thật; main giữ client.
Kiểm: review; test hợp đồng.
Không áp dụng khi: Script nhỏ.
