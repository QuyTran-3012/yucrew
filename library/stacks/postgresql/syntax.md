Đã kiểm với PostgreSQL 17.12.

### Duy nhất kể cả NULL
Từ: 15. Nguồn: [1]
```sql good
CREATE TABLE t (x int UNIQUE NULLS NOT DISTINCT);
INSERT INTO t VALUES (NULL) ON CONFLICT DO NOTHING;
INSERT INTO t VALUES (NULL) ON CONFLICT DO NOTHING;
SELECT count(*) FROM t;
```
```sql old
CREATE TABLE t (x int UNIQUE);
INSERT INTO t VALUES (NULL), (NULL);
SELECT count(*) FROM t;
```
Công cụ báo: không, vì old trả 2 thay vì 1.

### View giữ RLS của người gọi
Từ: 15. Nguồn: [3]
```sql good
CREATE TABLE t (id int);
CREATE VIEW v WITH (security_invoker = true) AS SELECT id FROM t;
```
```sql old
CREATE TABLE t (id int);
CREATE VIEW v AS SELECT id FROM t;
```
Công cụ báo: không, vì old đọc `t` bằng quyền chủ view, bỏ qua RLS.

### Lấy hàng đã có khi trùng khóa
Từ: 9.5. Nguồn: [4]
```sql good
CREATE TABLE t (id int PRIMARY KEY);
INSERT INTO t VALUES (1);
INSERT INTO t VALUES (1) ON CONFLICT (id) DO UPDATE SET id = excluded.id RETURNING id;
```
```sql old
CREATE TABLE t (id int PRIMARY KEY);
INSERT INTO t VALUES (1);
INSERT INTO t VALUES (1) ON CONFLICT (id) DO NOTHING RETURNING id;
```
Công cụ báo: không, vì old trả 0 hàng. `DO SELECT` của 19 báo 42601.

### Lưu thời điểm có offset
Từ: 17. Nguồn: [5]
```sql good
SELECT '2024-01-01 12:00+07'::timestamptz = '2024-01-01 05:00+00'::timestamptz;
```
```sql old
SELECT '2024-01-01 12:00+07'::timestamp = '2024-01-01 05:00+00'::timestamp;
```
Công cụ báo: không, vì old trả false dù cùng thời điểm.

### Lũy kế từng hàng
Từ: 17. Nguồn: [6]
```sql good
SELECT sum(n) OVER (ORDER BY k ROWS UNBOUNDED PRECEDING) FROM (VALUES (1,1),(1,1)) t(k,n);
```
```sql old
SELECT sum(n) OVER (ORDER BY k) FROM (VALUES (1,1),(1,1)) t(k,n);
```
Công cụ báo: không, vì old trả 2, 2 thay vì 1, 2.

### Lưu cột sinh
Từ: 12. Nguồn: [7]
```sql good
CREATE TABLE t (n int, doubled int GENERATED ALWAYS AS (n*2) STORED);
```
```sql old
CREATE TABLE t (n int, doubled int GENERATED ALWAYS AS (n*2));
```
Công cụ báo: 42601

### Cấu hình theo transaction
Từ: 17. Nguồn: [8]
```sql good
BEGIN; SET LOCAL statement_timeout = '1s'; COMMIT;
SHOW statement_timeout;
```
```sql old
BEGIN; SET statement_timeout = '1s'; COMMIT;
SHOW statement_timeout;
```
Công cụ báo: không, vì old giữ 1s sau COMMIT.

## Nguồn
[1]: https://www.postgresql.org/docs/15/release-15.html
[3]: https://www.postgresql.org/docs/17/sql-createview.html
[4]: https://www.postgresql.org/docs/17/sql-insert.html
[5]: https://www.postgresql.org/docs/17/datatype-datetime.html
[6]: https://www.postgresql.org/docs/17/tutorial-window.html
[7]: https://www.postgresql.org/docs/17/ddl-generated-columns.html
[8]: https://www.postgresql.org/docs/17/sql-set.html
