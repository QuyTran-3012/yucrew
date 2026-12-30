# Cú pháp

Node 22.23.5, TypeORM 1.1.4, TypeScript 5.9.3: `tsc --strict --skipLibCheck --experimentalDecorators`. Các ví dụ dùng `ds: DataSource`, `repo: Repository<Account>`; Account có id, label, entries. Query chưa chạy: cần PostgreSQL.

### Khởi tạo
Từ: 0.3; API cũ bỏ ở 1.0. Nguồn: [1].
```ts good
new DataSource({type: "postgres"})
```
```ts old
import { createConnection } from "typeorm"
```
Công cụ báo: good compile và tạo instance chưa kết nối; old TS2305, runtime export undefined.

### Repository
Từ: 1.0 bỏ helper toàn cục. Nguồn: [1].
```ts good
ds.getRepository(Account)
```
```ts old
import { getRepository } from "typeorm"
```
Công cụ báo: good compile, lấy repository không kết nối được; old TS2724, runtime export undefined.

### Tìm theo khóa
Từ: 0.3. Nguồn: [2].
```ts good
repo.findOneBy({id: "a"})
```
```ts old
repo.findOne("a")
```
Công cụ báo: good compile; old TS2559. Chưa chạy query.

### Options tìm một hàng
Từ: 0.3. Nguồn: [2].
```ts good
repo.findOne({where: {id: "a"}})
```
```ts old
repo.findOne({id: "a"})
```
Công cụ báo: good compile; old TS2353. Chưa chạy query.

### Nạp relation
Từ: 1.0 bỏ mảng chuỗi. Nguồn: [1].
```ts good
repo.find({relations: {entries: true}})
```
```ts old
repo.find({relations: ["entries"]})
```
Công cụ báo: good compile; old TS2322. Chưa chạy query.

### Chọn cột
Từ: 1.0 bỏ mảng chuỗi. Nguồn: [1].
```ts good
repo.find({select: {id: true, label: true}})
```
```ts old
repo.find({select: ["id", "label"]})
```
Công cụ báo: good compile; old TS2322. Chưa chạy query.

### Cột không cập nhật
Từ: 1.0 bỏ option cũ. Nguồn: [1], [3].
```ts good
class A { @Column({type: "text", update: false}) key!: string }
```
```ts old
class A { @Column({type: "text", readonly: true}) key!: string }
```
Công cụ báo: good compile và đăng ký decorator; old TS2769, runtime vẫn nhận option.

### Cột phiên bản
Phạm vi: 1.1.4. Nguồn: [4].
```ts good
class A { @VersionColumn() version!: number }
```
```ts old
import { Version } from "typeorm"; class A { @Version() version!: number }
```
Công cụ báo: good compile và đăng ký decorator; old TS2305, runtime export undefined.

## Nguồn
[1] https://typeorm.io/docs/releases/1.0/upgrading-from-0.3/
[2] https://raw.githubusercontent.com/typeorm/typeorm/1.1.4/packages/typeorm/src/entity-manager/EntityManager.ts
[3] https://raw.githubusercontent.com/typeorm/typeorm/1.1.4/packages/typeorm/src/decorator/options/ColumnOptions.ts
[4] https://raw.githubusercontent.com/typeorm/typeorm/1.1.4/packages/typeorm/src/index.ts
Truy cập: 2026-12-28.
