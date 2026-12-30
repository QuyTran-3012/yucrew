"""Chuyển outbox sang hàng đợi và phát lại công việc còn thiếu."""

import json
import logging
from collections.abc import Mapping
from datetime import datetime

from sqlalchemy import Connection, Engine, exists, func, select, text
from sqlalchemy.exc import IntegrityError

from aegisflow.api.decisions import change
from aegisflow.db import tables as t
from aegisflow.execution.fake_repositories import fake_git
from aegisflow.execution.outbox import Handler, LeaveQueued, drain
from aegisflow.orchestration.agent_runtime import RegistryResolver, prepare_registry
from aegisflow.orchestration.base_refresh import refresh_finished
from aegisflow.orchestration.dependencies import waiting_on
from aegisflow.orchestration.fairness import rebalance
from aegisflow.orchestration.registry import Registry
from aegisflow.orchestration.schedule import after_merge, block_request, schedule_next

log = logging.getLogger(__name__)


def defer_run(
    conn: Connection, project_id: str, run_id: str, generation: int, *, not_before: datetime | None = None
) -> bool:
    try:
        with conn.begin_nested():
            conn.execute(
                text("""SELECT procrastinate_defer_jobs_v2(ARRAY[
                ROW('stages', 'run_stage', 0, NULL, :key, CAST(:args AS jsonb),
                    :scheduled_at, NULL)::procrastinate_job_to_defer_v2])"""),
                {
                    "key": f"run:{run_id}:{generation}",
                    "args": json.dumps({"project_id": project_id, "run_id": run_id}),
                    "scheduled_at": not_before,
                },
            )
            try:
                # Savepoint riêng: lỗi SQL ở đây không được làm hỏng việc thêm job.
                with conn.begin_nested():
                    rebalance(conn)
            except Exception as error:
                log.warning("queue_fairness %s", type(error).__name__)
    except IntegrityError as error:
        if getattr(getattr(error.orig, "diag", None), "constraint_name", None) == (
            "procrastinate_jobs_queueing_lock_idx_v1"
        ):
            return False
        raise
    return True


def handlers(registry: Registry, *, follow_base: bool = False, prepared=None) -> Mapping[str, Handler]:
    def ready(conn, item, at):
        run = conn.execute(
            select(t.stage_run).where(
                t.stage_run.c.project_id == item.project_id, t.stage_run.c.id == item.payload["run_id"]
            )
        ).first()
        if run is not None and run.status == "queued":
            defer_run(conn, item.project_id, run.id, item.payload["generation"], not_before=run.not_before)

    def advance(conn, item, at):
        selected = (
            prepared.get((item.project_id, item.payload["request_id"])) if prepared is not None else None
        )
        if prepared is not None and selected is None:
            raise LeaveQueued()
        advance_request(
            conn,
            item.project_id,
            item.payload["request_id"],
            selected[1] if selected else registry,
            at,
            follow_base=follow_base,
            expected_pin=selected,
        )

    def noop(conn, item, at):
        pass

    return {
        "stage.ready": ready,
        "request.submitted": advance,
        "request.advance": advance,
        "request.paused": noop,
        "request.cancelled": noop,
    }


def advance_request(conn, project_id, request_id, registry, at, *, follow_base=False, expected_pin=None):
    binding = conn.execute(
        select(t.repository_binding)
        .where(
            t.repository_binding.c.project_id == project_id,
            t.repository_binding.c.archived_at.is_(None),
        )
        .order_by(t.repository_binding.c.id)
        .limit(1)
        .with_for_update()
    ).first()
    row = conn.execute(
        select(t.request)
        .where(t.request.c.project_id == project_id, t.request.c.id == request_id)
        .with_for_update()
    ).first()
    if row is None or row.draft or row.status not in ("planning", "running") and not after_merge(row):
        return ()
    if expected_pin is not None and row.agent_version != expected_pin[0]:
        raise LeaveQueued()
    needed = waiting_on(conn, row)
    if needed:
        if any(r.status == "cancelled" for r in needed):
            block_request(conn, row, "dependency_cancelled", at)
        return ()
    if row.base_sha is None:
        if binding is None:
            if follow_base:
                raise LeaveQueued()
            raise ValueError("missing_binding")
        values = {}
        if follow_base:
            if (
                binding.status != "ready"
                or not binding.clone_path
                or not refresh_finished(binding, row, at)
                or binding.remote_sha is None
            ):
                raise LeaveQueued()
            values.update(base_fetched_at=binding.remote_fetched_at, base_refresh_error=binding.refresh_error)
        base = binding.remote_sha or fake_git("base", binding.identity, "main")[1]
        change(conn, t.request, row, base_sha=base, **values)
        row = conn.execute(
            select(t.request).where(t.request.c.project_id == project_id, t.request.c.id == row.id)
        ).one()
    return schedule_next(conn, row, registry=registry, now=at, follow_base=follow_base)


def relay(
    engine: Engine,
    registry: Registry,
    *,
    limit: int = 50,
    follow_base: bool = False,
    resolver: RegistryResolver | None = None,
) -> int:
    if resolver is None:
        return drain(engine, handlers(registry, follow_base=follow_base), limit=limit)
    with engine.connect() as conn:
        items = conn.execute(
            select(t.outbox, t.request.c.agent_version, t.request.c.status)
            .outerjoin(
                t.request,
                (t.request.c.project_id == t.outbox.c.project_id)
                & (t.request.c.id == t.outbox.c.payload["request_id"].astext),
            )
            .where(
                t.outbox.c.done_at.is_(None),
                t.outbox.c.failed_at.is_(None),
                t.outbox.c.topic.in_(handlers(registry)),
            )
            .order_by(t.outbox.c.id)
        ).all()
    prepared, eligible = {}, []
    for item in items:
        request_id = item.payload.get("request_id")
        if item.topic in ("request.submitted", "request.advance"):
            key = (item.project_id, request_id)
            if key not in prepared:
                prepared[key] = prepare_registry(
                    engine, *key, registry, resolver, observed=(item.agent_version, item.status)
                )
            if prepared[key] is None:
                continue
        eligible.append(item.id)
    return drain(
        engine,
        handlers(registry, follow_base=follow_base, prepared=prepared),
        limit=limit,
        only_if=t.outbox.c.id.in_(eligible),
    )


# Chỉ job `todo` mới tính là còn: job `doing` của worker chết trước khi claim nằm lại mãi mãi,
# còn job trùng thì claim từ chối nên vô hại.
_NEEDS_WORK = text("""
    SELECT r.project_id, r.id
    FROM request r
    WHERE (r.status IN ('planning', 'running') OR (
        r.status = 'blocked' AND r.blocked_reason = 'manager_question'
        AND EXISTS (SELECT 1 FROM manager_question q WHERE q.project_id = r.project_id
          AND q.request_id = r.id AND q.closed_at IS NULL)
        AND EXISTS (SELECT 1 FROM stage_run i WHERE i.project_id = r.project_id
          AND i.request_id = r.id AND i.status = 'queued' AND i.reason = 'manager_independent')
    ) OR (
        r.status = 'merged' AND r.merge->>'state' = 'merged'
        AND r.merge->>'verification' = 'verified' AND r.merge->'receipt' IS NOT NULL
        AND jsonb_typeof(r.merge->'receipt') = 'object' AND r.merge->'receipt' <> '{}'::jsonb
    )) AND NOT r.draft
      AND (r.status <> 'merged' OR (
        r.current_stage_id IS NOT NULL AND NOT EXISTS (
            SELECT 1 FROM stage_run failed
            WHERE failed.project_id = r.project_id AND failed.request_id = r.id
              AND failed.step_index = r.cursor AND failed.status = 'failed'
              AND failed.reason IS DISTINCT FROM 'superseded'
        )
      ))
      AND (
        EXISTS (
            SELECT 1 FROM stage_run s
            WHERE s.project_id = r.project_id AND s.request_id = r.id AND s.status = 'queued'
              AND (s.not_before IS NULL OR s.not_before <= clock_timestamp())
              AND NOT EXISTS (
                SELECT 1 FROM procrastinate_jobs j
                WHERE j.status = 'todo' AND j.queueing_lock LIKE 'run:' || s.id || ':%'
              )
        )
        OR (
            (r.base_sha IS NOT NULL OR EXISTS (
                SELECT 1 FROM request_dependency d
                WHERE d.project_id = r.project_id AND d.request_id = r.id
            ) OR EXISTS (
                SELECT 1 FROM outbox o WHERE o.project_id = r.project_id
                AND o.payload->>'request_id' = r.id AND o.topic IN ('request.submitted', 'request.advance')
            ))
            -- Còn chờ request khác thì chưa có việc; không để chúng chiếm hết LIMIT.
            AND (r.base_sha IS NOT NULL OR EXISTS (
                SELECT 1 FROM request_dependency d JOIN request n
                  ON n.project_id = d.project_id AND n.id = d.needs_request_id
                WHERE d.project_id = r.project_id AND d.request_id = r.id AND n.status = 'cancelled'
            ) OR NOT EXISTS (
                SELECT 1 FROM request_dependency d JOIN request n
                  ON n.project_id = d.project_id AND n.id = d.needs_request_id
                WHERE d.project_id = r.project_id AND d.request_id = r.id AND n.status <> 'merged'
            ))
            AND NOT EXISTS (
                SELECT 1 FROM stage_run s
                WHERE s.project_id = r.project_id AND s.request_id = r.id
                  AND s.status IN ('queued', 'running', 'waiting_approval')
            )
            AND NOT EXISTS (
                SELECT 1 FROM gate g
                WHERE g.project_id = r.project_id AND g.request_id = r.id AND g.closed_at IS NULL
                  AND NOT EXISTS (
                    SELECT 1 FROM approval a
                    WHERE a.project_id = g.project_id AND a.gate_run_id = g.gate_run_id
                  )
            )
        )
      )
    ORDER BY r.updated_at, r.id
""")


def redeliver(
    engine: Engine,
    registry: Registry,
    *,
    limit: int = 50,
    follow_base: bool = False,
    resolver: RegistryResolver | None = None,
) -> int:
    """Phát lại run đến hạn mà không còn job, và tạo bước kế cho request đang chạy mà không có việc."""
    count = 0
    with engine.connect() as conn:
        if _service_paused(conn):
            return 0
        work = _NEEDS_WORK.columns(t.request.c.project_id, t.request.c.id).subquery()
        candidates = conn.execute(
            select(t.request.c.project_id, t.request.c.id, t.request.c.agent_version, t.request.c.status)
            .join(work, (work.c.project_id == t.request.c.project_id) & (work.c.id == t.request.c.id))
            .order_by(t.request.c.updated_at, t.request.c.id)
        ).all()
    processed = 0
    for project_id, request_id, version, status in candidates:
        if processed >= limit:
            break
        prepared = prepare_registry(
            engine, project_id, request_id, registry, resolver, observed=(version, status)
        )
        if prepared is None:
            continue
        pin, selected = prepared
        processed += 1
        with engine.begin() as conn:
            conn.execute(
                select(t.repository_binding)
                .where(
                    t.repository_binding.c.project_id == project_id,
                    t.repository_binding.c.archived_at.is_(None),
                )
                .with_for_update()
            ).first()
            row = conn.execute(
                select(t.request)
                .where(t.request.c.project_id == project_id, t.request.c.id == request_id)
                .with_for_update()
            ).one()
            if row.agent_version != pin:
                continue
            from aegisflow.manager.independent import waiting

            if (
                row.status not in ("planning", "running") and not after_merge(row) and not waiting(row)
            ) or _service_paused(conn):
                continue
            at = conn.execute(select(func.clock_timestamp())).scalar_one()
            runs = conn.execute(
                select(t.stage_run.c.id, func.coalesce(func.max(t.attempt.c.generation), 0) + 1)
                .outerjoin(
                    t.attempt,
                    (t.attempt.c.project_id == t.stage_run.c.project_id)
                    & (t.attempt.c.stage_run_id == t.stage_run.c.id),
                )
                .where(
                    t.stage_run.c.project_id == project_id,
                    t.stage_run.c.request_id == request_id,
                    t.stage_run.c.status == "queued",
                    *(((t.stage_run.c.reason == "manager_independent"),) if waiting(row) else ()),
                    t.stage_run.c.not_before.is_(None) | (t.stage_run.c.not_before <= at),
                )
                .group_by(t.stage_run.c.id)
            ).all()
            if runs:
                count += sum(defer_run(conn, project_id, run, generation) for run, generation in runs)
            elif not row.draft and not waiting(row):
                try:
                    count += len(
                        advance_request(conn, project_id, request_id, selected, at, follow_base=follow_base)
                    )
                except LeaveQueued:
                    continue
    return count


def _service_paused(conn: Connection) -> bool:
    return bool(conn.scalar(select(exists().where(t.service_state.c.paused.is_(True)))))
