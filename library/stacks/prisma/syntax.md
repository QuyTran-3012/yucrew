# Cú pháp

Prisma 7.10.1, TypeScript 5.9.3 `--strict`, Node 22; schema thử có `User`, `Post`, bật `strictUndefinedChecks`. `db`, `email` có sẵn. Đã kiểm bằng `prisma generate`, `prisma validate` và `tsc`; phần cần database chưa chạy.

### Địa chỉ database
Từ: 7.0. Nguồn: [1].
```ts good
// prisma.config.ts
export default defineConfig({
  schema: "prisma/schema.prisma",
  datasource: { url: process.env["DATABASE_URL"] ?? "" },
});
```
```prisma old
datasource db {
  provider = "postgresql"
  url      = env("DATABASE_URL")
}
```
Công cụ báo: `prisma validate` báo P1012 với `url` trong schema.

### Tạo client
Từ: 7.0. Nguồn: [1].
```ts good
import { PrismaPg } from "@prisma/adapter-pg";
import { PrismaClient } from "./generated/prisma/client.js";
const adapter = new PrismaPg({ connectionString: process.env["DATABASE_URL"] ?? "" });
export const db = new PrismaClient({ adapter });
```
```ts old
import { PrismaClient } from "@prisma/client";
export const db = new PrismaClient();
```
Công cụ báo: `tsc` TS2305 ở import; client đã sinh mà thiếu adapter thì TS2554.

### Output generator
Từ: 7.0. Nguồn: [1].
```prisma good
generator client {
  provider = "prisma-client"
  output = "../generated"
}
```
```prisma old
generator client {
  provider = "prisma-client"
}
```
Công cụ báo: `prisma generate` báo thiếu output.

### Middleware
Từ: 6.14. Nguồn: [1].
```ts good
db.$extends({ query: { user: { findMany: ({ args, query }) => query(args) } } });
```
```ts old
db.$use(() => {});
```
Công cụ báo: `tsc` TS2339.

### Ẩn trường
Từ: 7.0. Nguồn: [1].
```ts good
db.user.findMany({omit:{passwordHash:true}});
```
```ts old
db.user.findMany({exclude:{passwordHash:true}});
```
Công cụ báo: `tsc` TS2353.

### Chọn cột
Từ: 7.0. Nguồn: [1].
```ts good
db.user.findMany({select:{id:true,posts:{select:{id:true}}}});
```
```ts old
db.user.findMany({select:{id:true},include:{posts:true}});
```
Công cụ báo: `tsc` TS2345.

### Bỏ trường
Từ: 7.0. Nguồn: [1].
```ts good
db.user.update({where:{id:1},data:{name:Prisma.skip}});
```
```ts old
db.user.update({where:{id:1},data:{name:undefined}});
```
Công cụ báo: `tsc` không báo; `undefined` chỉ bị chặn lúc chạy khi bật `strictUndefinedChecks`.

### SQL tham số
Từ: 7.0. Nguồn: [1].
```ts good
db.$queryRaw(Prisma.sql`SELECT id FROM "User" WHERE email = ${email}`);
```
```ts old
db.$queryRaw("SELECT id FROM User WHERE email = " + email);
```
Công cụ báo: `tsc` TS2345.

### JSON null
Từ: 7.0. Nguồn: [1].
```ts good
db.user.update({where:{id:1},data:{meta:Prisma.JsonNull}});
```
```ts old
db.user.update({where:{id:1},data:{meta:null}});
```
Công cụ báo: `tsc` TS2322.

### Cursor duy nhất
Từ: 7.0. Nguồn: [1].
```ts good
db.post.findMany({cursor:{id:1},skip:1,take:20,orderBy:{id:"asc"}});
```
```ts old
db.post.findMany({cursor:{title:"x"},skip:1,take:20,orderBy:{id:"asc"}});
```
Công cụ báo: `tsc` TS2322.

### Client transaction
Từ: 7.0. Nguồn: [1].
```ts good
db.$transaction(async tx => { await tx.user.count(); return tx.user.count(); });
```
```ts old
db.$transaction(async tx => { await tx.user.count(); return db.user.count(); });
```
Công cụ báo: `tsc` không báo; `db` trong callback ghi ngoài transaction.

## Nguồn
[1] Báo cáo `prisma.md`, các phần Cú pháp và Lỗi AI hay viết sai; truy cập 2026-12-28.
