# Đo K03

Chạy từ thư mục gốc sau khi cơ sở dữ liệu kiểm thử đã chạy:

```bash
export YUCREW_TEST_DATABASE_URL=postgresql+psycopg://aegisflow@127.0.0.1:5436/aegisflow_test
UV_CACHE_DIR=.uv-cache uv run --project backend python -m benchmarks.k03_latency --markdown
```

Script chỉ chấp nhận đúng cơ sở dữ liệu `aegisflow_test`, dựng hai project, chạy HTTP thật qua uvicorn, rồi xóa dữ liệu kể cả khi có lỗi.

Mục tiêu cố định: snapshot p95 < 500 ms, approval p95 < 500 ms, event p95 < 2 s, restore < 2 h.

<!-- K03-MEASUREMENTS-BEGIN -->
## Số đo tự động

- Ngày: 2026-12-23
- PostgreSQL: PostgreSQL 17.12 (Debian 17.12-1.pgdg13+1) on x86_64-pc-linux-gnu, compiled by gcc (Debian 14.2.0-19) 14.2.0, 64-bit
- Python: 3.12.3
- CPU: Intel(R) Xeon(R) CPU E5-2680 v4 @ 2.40GHz (56 lõi), RAM: 64275 MiB
- Số hàng: {'projects': 2, 'requests': 4000, 'events': 40000, 'repository_operations': 1000}

Benchmark chỉ có artifact plan nhỏ, nên số snapshot không bao gồm đọc artifact văn bản tới 64 KiB.

| Phép đo | p50 | p95 | max | mẫu | Mục tiêu | Kết quả |
|---|---:|---:|---:|---:|---|---|
| snapshot | 364.583 ms | 436.983 ms | 477.734 ms | 100 | 500 ms | đạt |
| approval | 48.801 ms | 55.247 ms | 95.581 ms | 100 | 500 ms | đạt |
| event | 0.006 s | 0.009 s | 0.017 s | 100 | 2 s | đạt |
| backup | 0.351 s | 0.351 s | 0.351 s | 1 | — | — |
| verify | 0.030 s | 0.030 s | 0.030 s | 1 | — | — |
| restore | 1.049 s | 1.049 s | 1.049 s | 1 | 2 h | đạt |

### Kế hoạch EXPLAIN

```text
-- request-first --
Limit  (cost=0.28..14.64 rows=51 width=320) (actual time=0.048..0.088 rows=51 loops=1)
  Buffers: shared hit=6
  ->  Index Scan using ix_request_keyset on request  (cost=0.28..581.15 rows=2064 width=320) (actual time=0.047..0.077 rows=51 loops=1)
        Index Cond: (project_id = '<id>'::text)
        Buffers: shared hit=6
Planning Time: 0.184 ms
Execution Time: 0.120 ms
-- request-deep --
Limit  (cost=0.28..21.69 rows=51 width=320) (actual time=0.028..0.066 rows=51 loops=1)
  Buffers: shared hit=5
  ->  Index Scan using ix_request_keyset on request  (cost=0.28..476.64 rows=1135 width=320) (actual time=0.026..0.056 rows=51 loops=1)
        Index Cond: ((project_id = '<id>'::text) AND (ROW(created_at, id) < ROW('2026-12-23 17:59:08.278589+00'::timestamp with time zone, '<id>'::text)))
        Buffers: shared hit=5
Planning Time: 0.216 ms
Execution Time: 0.105 ms
-- event --
Limit  (cost=0.41..196.41 rows=500 width=142) (actual time=0.057..0.491 rows=500 loops=1)
  Buffers: shared hit=20
  ->  Index Scan using pk_event on event  (cost=0.41..3923.85 rows=10009 width=142) (actual time=0.055..0.406 rows=500 loops=1)
        Index Cond: ((project_id = '<id>'::text) AND (stream_seq > '10000'::bigint))
        Buffers: shared hit=20
Planning Time: 0.133 ms
Execution Time: 0.564 ms
-- operations --
Limit  (cost=40.80..40.93 rows=51 width=231) (actual time=1.107..1.123 rows=51 loops=1)
  Buffers: shared hit=12
  ->  Sort  (cost=40.80..41.43 rows=250 width=231) (actual time=1.105..1.112 rows=51 loops=1)
        Sort Key: started_at DESC, id DESC
        Sort Method: top-N heapsort  Memory: 47kB
        Buffers: shared hit=12
        ->  Bitmap Heap Scan on repository_operation  (cost=6.71..32.46 rows=250 width=231) (actual time=0.102..0.237 rows=500 loops=1)
              Recheck Cond: ((project_id = '<id>'::text) AND (repository_id = '<id>'::text))
              Heap Blocks: exact=11
              Buffers: shared hit=12
              ->  Bitmap Index Scan on ix_repository_operation_project_id_repository_id  (cost=0.00..6.65 rows=250 width=0) (actual time=0.081..0.081 rows=500 loops=1)
                    Index Cond: ((project_id = '<id>'::text) AND (repository_id = '<id>'::text))
                    Buffers: shared hit=1
Planning:
  Buffers: shared hit=1
Planning Time: 0.171 ms
Execution Time: 1.174 ms
```
<!-- K03-MEASUREMENTS-END -->
