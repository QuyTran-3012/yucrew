Đối chiếu node-redis 6.4.0, TypeScript 5.9.3 strict; đã chạy trên Redis 8 thật. Biến `c`, `k`, `v`, `t` là client, key, value, số dương.

### Hạn khi SET
Từ: 6.4 (đã xác nhận). Nguồn: [1]
```ts good
await c.set(k,v,{expiration:{type:'EX',value:t}});
```
```ts old
await c.set(k,v,'EX',t);
```
Công cụ báo: TS2554; lúc chạy trả OK nhưng key không có hạn.

### Lấy lease
Từ: 6.4 (đã xác nhận). Nguồn: [1]
```ts good
await c.set(k,v,{condition:'NX',expiration:{type:'PX',value:t}});
```
```ts old
await c.set(k,v,'PX',t,'NX');
```
Công cụ báo: TS2554; lúc chạy bỏ cả NX và PX: ai cũng nhận OK, khóa vô tác dụng.

### Scan theo batch
Từ: node-redis 5. Nguồn: [2]
```ts good
for await (const keys of c.scanIterator()) if (keys.length) await c.mGet(keys);
```
```ts old
for await (const key of c.scanIterator()) await c.get(key);
```
Công cụ báo: TS2345; iterator trả mảng, có thể rỗng: `mGet([])` lỗi.

### Đóng kết nối
Từ: node-redis 5. Nguồn: [2]
```ts good
await c.close();
```
```ts old
await c.disconnect();
```
Công cụ báo: tsc chấp nhận; lệnh đang chờ bị hủy, close thì đợi. Buộc đóng: destroy.

### QUIT
Từ: Redis 7.2. Nguồn: [2]
```ts good
await c.close();
```
```ts old
await c.quit();
```
Công cụ báo: tsc chấp nhận; QUIT deprecated từ Redis 7.2.

### Xóa nhiều key
Từ: 6.4 (đã xác nhận). Nguồn: [3]
```ts good
await c.del([k,v]);
```
```ts old
await c.del(k,v);
```
Công cụ báo: TS2554; lúc chạy chỉ xóa key đầu.

### Lease có hạn nguyên tử
Từ: Redis 2.6.12. Nguồn: [4]
```ts good
await c.set(k,v,{condition:'NX',expiration:{type:'PX',value:t}});
```
```ts old
await c.setNX(k,v); await c.pExpire(k,t);
```
Công cụ báo: tsc chấp nhận; chết giữa hai lệnh để lại khóa vô hạn, và PEXPIRE có thể sửa hạn khóa người khác.

### Nhận cache miss
Từ: Redis 8. Nguồn: [5]
```ts good
if (raw === null) await load();
```
```ts old
if (!raw) await load();
```
Công cụ báo: tsc chấp nhận; chuỗi rỗng bị coi là miss.

### Giữ hạn khi ghi lại
Từ: Redis 6. Nguồn: [4]
```ts good
await c.set(k,v,{expiration:'KEEPTTL'});
```
```ts old
await c.set(k,v); // tưởng TTL vẫn còn
```
Công cụ báo: tsc chấp nhận; SET xóa TTL cũ. KEEPTTL không tạo TTL mới.

## Nguồn
Ngày truy cập: 2026-12-28.
[1]: https://raw.githubusercontent.com/redis/node-redis/redis@6.4.0/packages/client/lib/commands/SET.ts
[2]: https://raw.githubusercontent.com/redis/node-redis/redis@6.4.0/docs/v4-to-v5.md
[3]: https://raw.githubusercontent.com/redis/node-redis/redis@6.4.0/packages/redis/README.md
[4]: https://redis.io/docs/latest/commands/set/
[5]: https://redis.io/docs/latest/commands/get/
