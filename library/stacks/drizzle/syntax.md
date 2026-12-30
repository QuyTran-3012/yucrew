# Cú pháp

Drizzle ORM 0.45.4, Kit 0.31.11, pg 8.23.1, TS 5.9.3, Node 22.23.5. PostgreSQL chưa chạy.

### Ràng buộc của bảng
Từ: chưa rõ. Nguồn: [7].
```ts good
pgTable('items', { name: text() }, (t) => [unique('items_name').on(t.name)]);
```
```ts old
pgTable('items', { name: text() }, (t) => ({ name: unique('items_name').on(t.name) }));
```
Công cụ báo: tsc và runtime nhận cả hai; kiểu khai old là deprecated.

### Schema cho query
Từ: chưa rõ. Nguồn: [1].
```ts good
const db = drizzle(pool, { schema: { items } });
db.query.items.findMany();
```
```ts old
const db = drizzle(pool);
db.query.items.findMany();
```
Công cụ báo: tsc good đạt, old TS2339; runtime good tạo SQL, old TypeError.

### Relations
Từ: chưa rõ. Nguồn: [2].
```ts good
import { relations } from 'drizzle-orm';
relations(items, () => ({}));
```
```ts old
import { defineRelations } from 'drizzle-orm';
defineRelations({ items });
```
Công cụ báo: tsc good đạt, old TS2305; runtime good đạt, old TypeError. Dạng 1.0 không hợp lệ ở đây.

### Điều kiện quan hệ
Từ: chưa rõ. Nguồn: [2].
```ts good
db.query.items.findMany({ where: (t, { eq }) => eq(t.id, 1) });
```
```ts old
db.query.items.findMany({ where: { id: 1 } });
```
Công cụ báo: tsc ESM good đạt, old TS2353; runtime good tạo SQL, old TypeError.

### Đọc quan hệ
Từ: chưa rõ. Nguồn: [3].
```ts good
db.query.owners.findMany({ with: { items: true } });
```
```ts old
db.query.owners.findMany().include({ items: true });
```
Công cụ báo: tsc good đạt, old TS2339; runtime good tạo SQL, old TypeError.

### Upsert
Từ: chưa rõ. Nguồn: [4].
```ts good
db.insert(items).values({ id: 1 }).onConflictDoUpdate({ target: items.id, set: { name: 'x' } });
```
```ts old
db.insert(items).values({ id: 1 }).onDuplicateKeyUpdate({ set: { name: 'x' } });
```
Công cụ báo: tsc good đạt, old TS2339; runtime good tạo SQL, old TypeError.

### Cấu hình Kit
Từ: chưa rõ. Nguồn: [5].
```ts good
defineConfig({ dialect: 'postgresql', schema: './schema.ts' });
```
```ts old
defineConfig({ driver: 'pg', schema: './schema.ts' });
```
Công cụ báo: tsc good đạt, old TS2322; runtime hàm nhận cả hai, chưa chạy CLI.

### Giá trị SQL
Từ: chưa rõ. Nguồn: [6].
```ts good
sql`select ${value}`;
```
```ts old
sql.raw(value);
```
Công cụ báo: tsc đạt cả hai; good có parameter, old đưa thẳng vào SQL.

## Nguồn
[1] https://raw.githubusercontent.com/drizzle-team/drizzle-orm/0.45.4/drizzle-orm/src/node-postgres/driver.ts
[2] https://orm.drizzle.team/docs/relations-v1-v2
[3] https://raw.githubusercontent.com/drizzle-team/drizzle-orm/0.45.4/drizzle-orm/src/pg-core/query-builders/query.ts
[4] https://raw.githubusercontent.com/drizzle-team/drizzle-orm/0.45.4/drizzle-orm/src/pg-core/query-builders/insert.ts
[5] https://orm.drizzle.team/docs/drizzle-config-file
[6] https://orm.drizzle.team/docs/sql
[7] https://raw.githubusercontent.com/drizzle-team/drizzle-orm/0.45.4/drizzle-orm/src/pg-core/table.ts
Truy cập: 2026-12-28.
