-- Kiểm tra mapping state với dữ liệu thật trước khi dùng bản xuất này.
-- psql -q -v checks_digest=… -At -f scripts/export-ai-office.sql
-- Ghép equivalence bằng tay sau khi xuất.
BEGIN READ ONLY;

SELECT document FROM (
  SELECT 0 AS ordering, json_build_object(
    'kind', 'source', 'name', 'ai-office', 'cached_in_input', true,
    'checks_digest', :'checks_digest'
  )::text AS document
  UNION ALL
  SELECT 1, json_build_object(
    'kind', 'request', 'id', r.id, 'workflow', COALESCE(r.workflow_id, 'unknown'),
    'outcome', CASE r.state
      WHEN 'DONE' THEN 'succeeded'
      WHEN 'FAILED' THEN 'failed'
      WHEN 'CANCELLED' THEN 'cancelled'
      ELSE 'open'
    END,
    'first_pass', CASE WHEN EXISTS (
      SELECT 1 FROM ai_office_task_runs tr
      JOIN ai_office_tasks t ON t.id = tr.task_id
      JOIN ai_office_plans p ON p.id = t.plan_id
      WHERE p.request_id = r.id
    ) THEN NOT EXISTS (
      SELECT 1 FROM ai_office_task_runs tr
      JOIN ai_office_tasks t ON t.id = tr.task_id
      JOIN ai_office_plans p ON p.id = t.plan_id
      WHERE p.request_id = r.id AND tr.attempt > 1
    ) ELSE NULL END,
    'repair_rounds', (
      SELECT SUM(GREATEST(tr.attempt - 1, 0)) FROM ai_office_task_runs tr
      JOIN ai_office_tasks t ON t.id = tr.task_id
      JOIN ai_office_plans p ON p.id = t.plan_id
      WHERE p.request_id = r.id
    ),
    'equivalence', NULL
  )::text
  FROM ai_office_requests r
  UNION ALL
  SELECT 2, json_build_object(
    'kind', 'run', 'id', ar.id, 'request_id', ar.request_id,
    'task_request_id', p.request_id, 'stage', ar.stage, 'status', ar.status,
    'input_tokens', ar.input_tokens, 'output_tokens', ar.output_tokens,
    'cached_tokens', ar.cached_tokens
  )::text
  FROM ai_office_agent_runs ar
  LEFT JOIN ai_office_task_runs tr ON tr.id = ar.task_run_id
  LEFT JOIN ai_office_tasks t ON t.id = tr.task_id
  LEFT JOIN ai_office_plans p ON p.id = t.plan_id
) AS rows ORDER BY ordering;

COMMIT;
