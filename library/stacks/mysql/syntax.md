MySQL 8.4.13, mysql2 3.27.0; mọi khối SQL đã chạy trên máy chủ thật.

### CTE cho INSERT
Phạm vi: 8.4. Nguồn: [1]
```sql good
INSERT INTO report_row(id) WITH x AS (SELECT 7 AS id) SELECT id FROM x;
```
```sql old
WITH x AS (SELECT 7 AS id) INSERT INTO report_row(id) SELECT id FROM x;
```
Công cụ báo: good chạy; old lỗi 1064.

### Lọc hàm cửa sổ
Phạm vi: 8.4. Nguồn: [2]
```sql good
SELECT id FROM (SELECT id, ROW_NUMBER() OVER (ORDER BY id) rn FROM event) ranked WHERE rn<=5;
```
```sql old
SELECT id FROM event WHERE ROW_NUMBER() OVER (ORDER BY id)<=5;
```
Công cụ báo: good chạy; old lỗi 3593.

### Alias hàng trong upsert
Từ: 8.0.19; VALUES() deprecated từ 8.0.20. Nguồn: [3]
```sql good
INSERT INTO counter(id,n) VALUES(1,3) AS new ON DUPLICATE KEY UPDATE n=new.n;
```
```sql old
INSERT INTO counter(id,n) VALUES(1,3) ON DUPLICATE KEY UPDATE n=VALUES(n);
```
Công cụ báo: cả hai chạy; old cảnh báo 1287, chưa bị bỏ.

### CHECK và NULL
Từ: 8.0.16. Nguồn: [4]
```sql good
CREATE TABLE stock(qty INT NOT NULL CHECK(qty>=0));
```
```sql old
CREATE TABLE stock(qty INT CHECK(qty>=0));
```
Công cụ báo: good chặn NULL (1048); old nhận NULL vì CHECK cho UNKNOWN đi qua.

### Khóa chia sẻ
Phạm vi: 8.4. Nguồn: [5]
```sql good
SELECT id FROM account WHERE id=1 FOR SHARE;
```
```sql old
SELECT id FROM account WHERE id=1 LOCK IN SHARE MODE;
```
Công cụ báo: cả hai chạy; dùng dạng good.

### Thêm index online
Phạm vi: 8.4. Nguồn: [6]
```sql good
ALTER TABLE account ADD INDEX idx_label(label), ALGORITHM=INPLACE, LOCK=NONE;
```
```sql old
CREATE INDEX CONCURRENTLY idx_label ON account(label);
```
Công cụ báo: good chạy; old lỗi 1064.

### Trạng thái binary log
Từ: 8.4.0. Nguồn: [7]
```sql good
SHOW BINARY LOG STATUS;
```
```sql old
SHOW MASTER STATUS;
```
Công cụ báo: old lỗi 1064; good cần quyền REPLICATION CLIENT.

### Promise và ID vừa chèn
Từ: mysql2 3.27.0. Nguồn: [8]
```ts good
import mysql from 'mysql2/promise';
import type { ResultSetHeader } from 'mysql2';
const pool = mysql.createPool({multipleStatements:false});
const [result] = await pool.execute<ResultSetHeader>('INSERT INTO note(body) VALUES (?)', ['a']);
const id = result.insertId;
```
```ts old
import mysql from 'mysql2';
const pool = mysql.createPool({});
const [rows] = await pool.query('SELECT 1');
```
Công cụ báo: tsc strict 5.9.3: good đạt, old TS2488; chưa chạy MySQL.

## Nguồn
[1]: https://dev.mysql.com/doc/refman/8.4/en/with.html
[2]: https://dev.mysql.com/doc/refman/8.4/en/window-functions-usage.html
[3]: https://dev.mysql.com/doc/refman/8.4/en/insert-on-duplicate.html
[4]: https://dev.mysql.com/doc/refman/8.4/en/create-table-check-constraints.html
[5]: https://dev.mysql.com/doc/refman/8.4/en/innodb-locking-reads.html
[6]: https://dev.mysql.com/doc/refman/8.4/en/innodb-online-ddl-operations.html
[7]: https://dev.mysql.com/doc/refman/8.4/en/mysql-nutshell.html
[8]: https://raw.githubusercontent.com/sidorares/node-mysql2/v3.27.0/website/docs/index.mdx

Nguồn truy cập 2026-12-28.
