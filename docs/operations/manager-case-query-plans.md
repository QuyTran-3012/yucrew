# Kế hoạch truy vấn hồ sơ Manager

PostgreSQL 17.12 (Debian 17.12-1.pgdg13+1); SQLAlchemy 2.1.10; Python 3.12.3.
Đo trên aegisflow_test với project giả không có hàng; chỉ minh họa kế hoạch, không phải benchmark tải thật.
Hai truy vấn danh sách đã đổi điều kiện, cùng giới hạn và phạm vi project như mã chạy thật.

## Ask Manager list_requests

```text
Limit  (cost=16.35..65.42 rows=1 width=367) (actual time=0.024..0.026 rows=0 loops=1)
  Buffers: shared hit=1
  ->  Result  (cost=16.35..65.42 rows=1 width=367) (actual time=0.023..0.025 rows=0 loops=1)
        Buffers: shared hit=1
        ->  Sort  (cost=16.35..16.35 rows=1 width=363) (actual time=0.023..0.023 rows=0 loops=1)
              Sort Key: request.updated_at DESC, request.id
              Sort Method: quicksort  Memory: 25kB
              Buffers: shared hit=1
              ->  Nested Loop  (cost=0.29..16.34 rows=1 width=363) (actual time=0.016..0.017 rows=0 loops=1)
                    Buffers: shared hit=1
                    ->  Index Scan using ix_request_keyset on request  (cost=0.14..8.16 rows=1 width=331) (actual time=0.016..0.016 rows=0 loops=1)
                          Index Cond: (project_id = 'plan-project'::text)
                          Buffers: shared hit=1
                    ->  Index Scan using pk_project on project  (cost=0.15..8.17 rows=1 width=64) (never executed)
                          Index Cond: (id = 'plan-project'::text)
        SubPlan 1
          ->  Nested Loop Anti Join  (cost=0.29..16.34 rows=1 width=0) (never executed)
                Join Filter: (approval.gate_run_id = gate.gate_run_id)
                ->  Index Scan using ix_gate_project_id_request_id_gate_run_id on gate  (cost=0.14..8.16 rows=1 width=64) (never executed)
                      Index Cond: ((project_id = request.project_id) AND (request_id = request.id))
                      Filter: (closed_at IS NULL)
                ->  Index Only Scan using ix_approval_project_id_gate_run_id_gate on approval  (cost=0.14..8.16 rows=1 width=64) (never executed)
                      Index Cond: (project_id = request.project_id)
                      Heap Fetches: 0
        SubPlan 3
          ->  Index Scan using ix_stage_run_quota_due on stage_run  (cost=0.14..8.16 rows=1 width=0) (never executed)
                Index Cond: ((not_before IS NOT NULL) AND (project_id = request.project_id))
                Filter: (request_id = request.id)
        SubPlan 5
          ->  Result  (cost=0.29..16.34 rows=1 width=0) (never executed)
                One-Time Filter: (request.base_sha IS NULL)
                ->  Nested Loop  (cost=0.29..16.34 rows=1 width=0) (never executed)
                      Join Filter: (request_dependency.needs_request_id = needed.id)
                      ->  Index Only Scan using pk_request_dependency on request_dependency  (cost=0.15..8.17 rows=1 width=64) (never executed)
                            Index Cond: ((project_id = request.project_id) AND (request_id = request.id))
                            Heap Fetches: 0
                      ->  Index Scan using pk_request on request needed  (cost=0.14..8.16 rows=1 width=64) (never executed)
                            Index Cond: (project_id = request.project_id)
                            Filter: (status <> 'merged'::text)
        SubPlan 6
          ->  Limit  (cost=8.19..8.20 rows=1 width=44) (never executed)
                ->  Sort  (cost=8.19..8.20 rows=1 width=44) (never executed)
                      Sort Key: external_operation.created_at DESC, external_operation.id DESC
                      ->  Index Scan using uq_external_operation_project_id_request_id_kind_base_s_56c7 on external_operation  (cost=0.15..8.18 rows=1 width=44) (never executed)
                            Index Cond: ((project_id = request.project_id) AND (request_id = request.id) AND (kind = 'pull_request'::text))
                            Filter: (status = 'confirmed'::text)
Planning:
  Buffers: shared hit=32
Planning Time: 1.031 ms
Execution Time: 0.184 ms
```

## Portfolio owner queue

```text
Limit  (cost=40.90..40.91 rows=2 width=240) (actual time=0.036..0.038 rows=0 loops=1)
  Buffers: shared hit=3
  ->  Sort  (cost=40.90..40.91 rows=2 width=240) (actual time=0.035..0.037 rows=0 loops=1)
        Sort Key: gate.opened_at NULLS FIRST, request.project_id, request.id, gate.kind
        Sort Method: quicksort  Memory: 25kB
        Buffers: shared hit=3
        ->  WindowAgg  (cost=20.74..40.89 rows=2 width=240) (actual time=0.016..0.018 rows=0 loops=1)
              Buffers: shared hit=3
              ->  Append  (cost=0.58..40.87 rows=2 width=232) (actual time=0.015..0.016 rows=0 loops=1)
                    Buffers: shared hit=3
                    ->  Nested Loop Anti Join  (cost=0.58..32.69 rows=1 width=232) (actual time=0.006..0.007 rows=0 loops=1)
                          Join Filter: (approval.gate_run_id = gate.gate_run_id)
                          Buffers: shared hit=2
                          ->  Nested Loop  (cost=0.43..24.52 rows=1 width=232) (actual time=0.006..0.007 rows=0 loops=1)
                                Join Filter: (gate.gate_run_id = stage_run.id)
                                Buffers: shared hit=2
                                ->  Nested Loop  (cost=0.29..16.34 rows=1 width=232) (actual time=0.005..0.006 rows=0 loops=1)
                                      Join Filter: (request.id = gate.request_id)
                                      Buffers: shared hit=2
                                      ->  Index Scan using uq_gate_project_id_gate_run_id_kind on gate  (cost=0.14..8.16 rows=1 width=136) (actual time=0.005..0.005 rows=0 loops=1)
                                            Index Cond: (project_id = 'plan-project'::text)
                                            Filter: (closed_at IS NULL)
                                            Buffers: shared hit=2
                                      ->  Index Scan using pk_request on request  (cost=0.14..8.16 rows=1 width=128) (never executed)
                                            Index Cond: (project_id = 'plan-project'::text)
                                            Filter: (status <> ALL ('{merged,cancelled}'::text[]))
                                ->  Index Scan using pk_stage_run on stage_run  (cost=0.14..8.16 rows=1 width=64) (never executed)
                                      Index Cond: (project_id = 'plan-project'::text)
                                      Filter: (status = 'waiting_approval'::text)
                          ->  Index Only Scan using ix_approval_project_id_gate_run_id_gate on approval  (cost=0.14..8.16 rows=1 width=64) (never executed)
                                Index Cond: (project_id = 'plan-project'::text)
                                Heap Fetches: 0
                    ->  Index Scan using ix_request_keyset on request request_1  (cost=0.14..8.17 rows=1 width=232) (actual time=0.008..0.008 rows=0 loops=1)
                          Index Cond: (project_id = 'plan-project'::text)
                          Filter: ((status = ANY ('{blocked,failed}'::text[])) AND (blocked_reason IS DISTINCT FROM 'manager_fixing'::text))
                          Buffers: shared hit=1
Planning:
  Buffers: shared hit=13
Planning Time: 0.881 ms
Execution Time: 0.093 ms
```

## Claim sau khi loại request paused

PostgreSQL 17.12 (Debian 17.12-1.pgdg13+1); SQLAlchemy 2.1.10.
EXPLAIN ANALYZE của đúng SELECT đầu tiên trong `_claim`, trên aegisflow_test
sau bộ test, không có hàng case; không phải benchmark tải thật.

```text
Limit  (cost=20.42..20.44 rows=1 width=648) (actual time=0.054..0.055 rows=0 loops=1)
  Buffers: shared hit=6
  ->  LockRows  (cost=20.42..20.44 rows=1 width=648) (actual time=0.053..0.054 rows=0 loops=1)
        Buffers: shared hit=6
        ->  Sort  (cost=20.42..20.43 rows=1 width=648) (actual time=0.052..0.053 rows=0 loops=1)
              Sort Key: manager_case.created_at, manager_case.project_id, manager_case.id
              Sort Method: quicksort  Memory: 25kB
              Buffers: shared hit=6
              ->  Nested Loop  (cost=0.14..20.41 rows=1 width=648) (actual time=0.005..0.006 rows=0 loops=1)
                    ->  Seq Scan on manager_case  (cost=0.00..12.10 rows=1 width=642) (actual time=0.005..0.005 rows=0 loops=1)
                          Filter: ((state = 'queued'::text) OR ((state = 'asking'::text) AND (claim_expires_at <= '2026-12-29 15:29:56.839559+00'::timestamp with time zone)))
                    ->  Index Scan using ix_request_keyset on request  (cost=0.14..8.16 rows=1 width=70) (never executed)
                          Index Cond: ((project_id = manager_case.project_id) AND (id = manager_case.request_id))
                          Filter: (status <> 'paused'::text)
Planning:
  Buffers: shared hit=435 read=8
Planning Time: 1.511 ms
Execution Time: 0.140 ms
```

## Lịch sử quyết định được nhận — X2, 2026-12-29

PostgreSQL 17.12 (Debian 17.12-1.pgdg13+1); SQLAlchemy 2.1.10; Python 3.12.3.
Đọc project/request giả không có hàng trên aegisflow_test; không phải benchmark tải thật.
Lấy case có action, loại ask_owner dự phòng bằng NOT EXISTS trên event_key.
Một truy vấn cho toàn lịch sử request; không đọc từng task/case riêng lẻ.

```sql
SELECT manager_case.project_id, manager_case.id, manager_case.request_id, manager_case.stage_run_id, manager_case.attempt_id, manager_case.task_id, manager_case.stage_id, manager_case.error_kind, manager_case.blocked_reason, manager_case.original_status, manager_case.signature, manager_case.code_digest, manager_case.state, manager_case.revision, manager_case.claim_owner, manager_case.claim_expires_at, manager_case.ticket, manager_case.action, manager_case.stop_reason, manager_case.call_attempt_id, manager_case.usage_id, manager_case.created_at, manager_case.ended_at 
FROM manager_case 
WHERE manager_case.project_id = 'manager-plan-project' AND manager_case.request_id = 'manager-plan-request' AND manager_case.action IS NOT NULL AND NOT (EXISTS (SELECT manager_decision.id 
FROM manager_decision 
WHERE manager_decision.project_id = manager_case.project_id AND manager_decision.event_key = (manager_case.id || ':fallback') AND manager_decision.code = 'manager_fallback')) ORDER BY manager_case.ended_at, manager_case.id
```

```text
Sort  (cost=16.35..16.36 rows=1 width=636) (actual time=0.053..0.054 rows=0 loops=1)
  Sort Key: manager_case.ended_at, manager_case.id
  Sort Method: quicksort  Memory: 25kB
  Buffers: shared hit=7
  ->  Nested Loop Anti Join  (cost=0.29..16.34 rows=1 width=636) (actual time=0.019..0.019 rows=0 loops=1)
        Join Filter: (manager_decision.event_key = (manager_case.id || ':fallback'::text))
        Buffers: shared hit=1
        ->  Index Scan using ix_manager_case_project_id_usage_id on manager_case  (cost=0.14..8.16 rows=1 width=636) (actual time=0.018..0.018 rows=0 loops=1)
              Index Cond: (project_id = 'manager-plan-project'::text)
              Filter: ((action IS NOT NULL) AND (request_id = 'manager-plan-request'::text))
              Buffers: shared hit=1
        ->  Index Scan using uq_manager_decision_event on manager_decision  (cost=0.14..8.16 rows=1 width=64) (never executed)
              Index Cond: (project_id = 'manager-plan-project'::text)
              Filter: (code = 'manager_fallback'::text)
Planning:
  Buffers: shared hit=422
Planning Time: 1.361 ms
Execution Time: 0.110 ms
```
