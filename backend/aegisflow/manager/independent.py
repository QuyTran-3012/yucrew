"""Task độc lập chạy tuần tự; giữ cursor của task đang chờ chủ dự án."""

from uuid import uuid4

from sqlalchemy import insert, select

from aegisflow.api.controls import _busy
from aegisflow.api.decisions import change, request_graph
from aegisflow.db import tables as t
from aegisflow.events import append_event, enqueue
from aegisflow.manager.plan_approval import approved_plan
from aegisflow.orchestration.attempts import unconfirmed_runtime


def waiting(request):
    return request.status == "blocked" and request.blocked_reason == "manager_question"


def allowed_run(conn, request, run):
    if not waiting(request) or run.reason != "manager_independent" or run.task_id is None:
        return False
    q = conn.execute(
        select(t.manager_question).where(
            t.manager_question.c.project_id == request.project_id,
            t.manager_question.c.request_id == request.id,
            t.manager_question.c.closed_at.is_(None),
        )
    ).first()
    from aegisflow.manager.question import binding_matches

    return bool(
        q
        and binding_matches(conn, q)
        and q.task_id is not None
        and q.task_id != run.task_id
        and q.payload.get("binding", {}).get("planVersion") == run.plan_version
    )


def schedule(conn, request, registry, at, supported=None):
    if (
        not waiting(request)
        or _busy(conn, request)
        or unconfirmed_runtime(conn, request.project_id, request.id)
    ):
        return ()
    scope = (
        t.manager_question.c.project_id == request.project_id,
        t.manager_question.c.request_id == request.id,
    )
    q = conn.execute(
        select(t.manager_question).where(*scope, t.manager_question.c.closed_at.is_(None))
    ).first()
    if q is None or q.task_id is None:
        return ()
    case = conn.execute(
        select(t.manager_case).where(
            t.manager_case.c.project_id == request.project_id, t.manager_case.c.id == q.case_id
        )
    ).one()
    # Chỉ lỗi chưa nộp mã; không kiểm chung một cây còn mã hỏng hay kết quả chưa rõ.
    if case.error_kind != "no_change":
        return ()
    tasks = conn.execute(
        select(t.task)
        .where(t.task.c.project_id == request.project_id, t.task.c.request_id == request.id)
        .order_by(t.task.c.id)
        .with_for_update()
    ).all()
    runs = conn.execute(
        select(t.stage_run).where(
            t.stage_run.c.project_id == request.project_id, t.stage_run.c.request_id == request.id
        )
    ).all()
    failed_ids = {task.id for task in tasks if task.status in ("failed", "blocked")}
    if any(
        r.task_id in failed_ids
        and r.status == "succeeded"
        and r.reason != "superseded"
        and registry.stages[r.stage_id].write_mode != "read_only"
        for r in runs
    ):
        return ()
    plan = conn.execute(
        select(t.plan)
        .where(t.plan.c.project_id == request.project_id, t.plan.c.request_id == request.id)
        .order_by(t.plan.c.version.desc())
        .limit(1)
    ).first()
    if (
        plan is None
        or plan.version != q.payload.get("binding", {}).get("planVersion")
        or not approved_plan(conn, request.project_id, request.id, version=plan.version)
    ):
        return ()
    steps, valid = request_graph(conn, registry, request)
    if not valid:
        return ()
    done = {task.key for task in tasks if task.status == "completed"}
    specs = {item["key"]: item for item in plan.payload["tasks"]}
    by_key = {task.key: task for task in tasks}
    for index, step in enumerate(steps):
        task = by_key.get(step.task_key)
        if (
            task is None
            or task.id == q.task_id
            or task.status not in ("planned", "queued", "running")
            or step.skipped
            or step.scope != "task"
        ):
            continue
        if not set(specs[task.key]["depends_on"]).issubset(done):
            continue
        definition = registry.stages[step.stage_id]
        if (
            definition.kind == "gate"
            or definition.write_mode == "worker_git"
            or (supported is not None and step.stage_id not in supported)
        ):
            return ()
        previous = [
            r
            for r in runs
            if r.step_index == index and r.plan_version == plan.version and r.reason != "superseded"
        ]
        if previous:
            latest = max(previous, key=lambda r: r.run_no)
            if latest.status in ("succeeded", "skipped"):
                continue
            return ()
        run_id = uuid4().hex
        number = max((r.run_no for r in runs if r.step_index == index), default=0) + 1
        conn.execute(
            insert(t.stage_run).values(
                project_id=request.project_id,
                request_id=request.id,
                id=run_id,
                task_id=task.id,
                stage_id=step.stage_id,
                scope="task",
                step_index=index,
                plan_version=plan.version,
                run_no=number,
                reason="manager_independent",
                status="queued",
                revision=1,
                queued_at=at,
            )
        )
        if task.status == "planned":
            change(conn, t.task, task, status="queued")
        enqueue(
            conn,
            request.project_id,
            "stage.ready",
            f"stage.ready:{run_id}:1",
            {"run_id": run_id, "request_id": request.id, "generation": 1},
        )
        append_event(
            conn,
            request.project_id,
            "stage.queued",
            {"requestId": request.id, "runId": run_id, "code": "manager_independent"},
            actor_id=None,
        )
        return (run_id,)
    return ()
