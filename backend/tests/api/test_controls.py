import itertools
import threading
import uuid
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import insert, select, update

from aegisflow.api.transitions import TRANSITIONS, next_request_status
from aegisflow.contracts.entities import RequestStatus
from aegisflow.db import tables
from aegisflow.db.engine import etag_of
from aegisflow.orchestration.registry import RequestFlags

ACTIVE = ("planning", "waiting_approval", "running", "pr_open", "blocked", "failed")


@pytest.fixture
def project(member_project, bind_repository) -> str:
    project_id = member_project("alpha")
    bind_repository(project_id)
    return project_id


def rows(db, table, **where):
    db.rollback()
    query = select(table)
    for name, value in where.items():
        query = query.where(table.c[name] == value)
    return db.execute(query).all()


def one(db, table, **where):
    [row] = rows(db, table, **where)
    return row


def assert_blocked(response, reason):
    body = response.json()
    assert (response.status_code, body.get("kind"), body.get("reasons")) == (422, "blocked", [reason]), body


def command(client, headers, url, object_id, revision, key=None):
    return client.post(
        url,
        json={"revision": revision},
        headers=headers
        | {"Idempotency-Key": key or uuid.uuid4().hex, "If-Match": etag_of(object_id, revision)},
    )


def control(client, headers, db, project_id, request_id, action, **kwargs):
    revision = one(db, tables.request, id=request_id).revision
    url = f"/api/v1/projects/{project_id}/requests/{request_id}/{action}"
    return command(client, headers, url, request_id, revision, **kwargs)


def approve(client, headers, seeded):
    return client.post(
        f"/api/v1/projects/{seeded.project_id}/requests/{seeded.request_id}/approvals",
        json={
            "gateRunId": seeded.gate_run_id,
            "gate": seeded.kind,
            "revision": 1,
            "digest": seeded.digest,
            "decision": "approve",
        },
        headers=headers | {"Idempotency-Key": uuid.uuid4().hex, "If-Match": etag_of(seeded.gate_run_id, 1)},
    )


def retry(client, headers, db, project_id, task_id):
    revision = one(db, tables.task, id=task_id).revision
    url = f"/api/v1/projects/{project_id}/tasks/{task_id}/retry"
    return command(client, headers, url, task_id, revision)


@pytest.mark.parametrize("status", ACTIVE)
def test_pause_then_resume_restores_the_previous_status(client, db, signed_in, project, make_request, status):
    request_id = make_request(project, status=status)
    paused = control(client, signed_in, db, project, request_id, "pause")
    assert (paused.status_code, paused.json()["value"]) == (200, {"requestId": request_id, "revision": 2})
    row = one(db, tables.request)
    assert (row.status, row.previous_status) == ("paused", status)
    assert_blocked(control(client, signed_in, db, project, request_id, "pause"), "not_applicable")
    resumed = control(client, signed_in, db, project, request_id, "resume")
    assert resumed.json()["value"] == {"requestId": request_id, "revision": 3}
    row = one(db, tables.request)
    assert (row.status, row.previous_status) == (status, None)
    assert_blocked(control(client, signed_in, db, project, request_id, "resume"), "not_applicable")
    db.rollback()
    queued = db.execute(select(tables.outbox).order_by(tables.outbox.c.id)).all()
    assert [(m.topic, m.dedupe_key) for m in queued] == [
        ("request.paused", f"request.paused:{request_id}:2"),
        ("request.advance", f"request.advance:{request_id}:3"),
    ]
    events = rows(db, tables.event)
    assert [event.type for event in events] == ["request.paused", "request.resumed"]
    assert {event.payload["requestId"] for event in events} == {request_id}
    audit = client.get(f"/api/v1/projects/{project}/audit?request={request_id}", headers=signed_in)
    assert [item["action"] for item in audit.json()["items"]] == ["request.resumed", "request.paused"]


@pytest.mark.parametrize("action", ["cancel", "pause", "resume"])
def test_close_intent_blocks_request_controls_without_changes(
    client, db, engine, signed_in, project, make_request, action
):
    status = "paused" if action == "resume" else "pr_open"
    request_id = make_request(
        project, status=status, previous_status="pr_open" if status == "paused" else None
    )
    with engine.begin() as conn:
        conn.execute(
            insert(tables.external_operation).values(
                project_id=project,
                id=uuid.uuid4().hex,
                request_id=request_id,
                kind="close_pr",
                base_sha="a" * 40,
                head_sha="b" * 40,
                status="intended",
                receipt={"number": 7},
            )
        )
    before = one(db, tables.request, id=request_id)
    response = control(client, signed_in, db, project, request_id, action)
    assert_blocked(response, "close_in_progress")
    assert one(db, tables.request, id=request_id) == before
    assert rows(db, tables.event) == [] and rows(db, tables.outbox) == []


def test_resume_submits_a_draft_under_the_create_repository_rules(
    client, db, engine, signed_in, project, make_request
):
    request_id = make_request(project, draft=True)
    assert_blocked(control(client, signed_in, db, project, request_id, "pause"), "not_applicable")
    with engine.begin() as conn:
        conn.execute(update(tables.repository_binding).values(clone_path=None))
    assert_blocked(control(client, signed_in, db, project, request_id, "resume"), "clone_required")
    assert rows(db, tables.outbox) == []
    with engine.begin() as conn:
        conn.execute(update(tables.repository_binding).values(clone_path="clones/repo"))
    assert control(client, signed_in, db, project, request_id, "resume").status_code == 200
    row = one(db, tables.request)
    assert (row.draft, row.status, row.revision) == (False, "planning", 2)
    message = one(db, tables.outbox)
    assert (message.topic, message.dedupe_key, message.payload) == (
        "request.submitted",
        f"request.submitted:{request_id}:2",
        {"request_id": request_id},
    )


def settle(engine, owner, seeded):
    """Chủ sở hữu đã duyệt cổng đang chờ: không còn gì mở."""
    with engine.begin() as conn:
        conn.execute(
            insert(tables.approval).values(
                project_id=seeded.project_id,
                id=uuid.uuid4().hex,
                request_id=seeded.request_id,
                gate_run_id=seeded.gate_run_id,
                gate=seeded.kind,
                target_id=seeded.request_id,
                revision=1,
                digest=seeded.digest,
                decision="approved",
                actor_id=owner,
            )
        )
        conn.execute(
            update(tables.stage_run)
            .where(tables.stage_run.c.id == seeded.gate_run_id)
            .values(status="succeeded")
        )


def add_run(conn, seeded, status, *, task_key="TASK-1", attempt=None, stage_id="any"):
    run_id = uuid.uuid4().hex
    conn.execute(
        insert(tables.stage_run).values(
            project_id=seeded.project_id,
            id=run_id,
            request_id=seeded.request_id,
            task_id=seeded.task_ids[task_key],
            stage_id=stage_id,
            scope="task",
            revision=1,
            status=status,
        )
    )
    if attempt is not None:
        conn.execute(
            insert(tables.attempt).values(
                project_id=seeded.project_id,
                id=f"{run_id}-attempt",
                stage_run_id=run_id,
                request_id=seeded.request_id,
                generation=1,
                policy_epoch=1,
                **attempt,
            )
        )
    return run_id


def test_cancel_closes_gates_tasks_and_runs_and_keeps_usage(
    client, db, engine, clock, owner, signed_in, project, seed_gate, add_gate
):
    seeded = seed_gate(project, "design", workflow="ui-feature", tasks={"TASK-1": [], "TASK-2": []})
    approved = add_gate(project, seeded.request_id, "plan", "ui-feature", status="succeeded")
    with engine.begin() as conn:
        conn.execute(
            insert(tables.approval).values(
                project_id=project,
                id=uuid.uuid4().hex,
                request_id=seeded.request_id,
                gate_run_id=approved.gate_run_id,
                gate="plan",
                target_id=seeded.request_id,
                revision=1,
                digest=approved.digest,
                decision="approved",
                actor_id=owner,
            )
        )
        running = add_run(conn, seeded, "running", attempt={"reserved_tokens": 500})
        queued = add_run(conn, seeded, "queued")
        done = add_run(conn, seeded, "succeeded", task_key="TASK-2")
        conn.execute(
            update(tables.task)
            .where(tables.task.c.id == seeded.task_ids["TASK-1"])
            .values(status="running", reserved_tokens=500)
        )
        conn.execute(
            update(tables.task)
            .where(tables.task.c.id == seeded.task_ids["TASK-2"])
            .values(status="completed")
        )
        conn.execute(
            insert(tables.usage_record).values(
                project_id=project,
                id="usage",
                attempt_id=f"{running}-attempt",
                provider="simulated",
                payload={"input_total": 1},
            )
        )
    usage = rows(db, tables.usage_record)
    response = control(client, signed_in, db, project, seeded.request_id, "cancel")
    assert response.status_code == 200
    request = one(db, tables.request)
    assert (request.status, request.current_stage_id, request.merge) == ("cancelled", None, None)
    pending = one(db, tables.gate, gate_run_id=seeded.gate_run_id)
    assert (pending.closed_reason, pending.closed_at, pending.revision) == ("request_cancelled", clock.now, 2)
    assert one(db, tables.gate, gate_run_id=approved.gate_run_id).closed_at is None
    assert one(db, tables.approval).active is False
    status = {run.id: run.status for run in rows(db, tables.stage_run)}
    assert [status[i] for i in (seeded.gate_run_id, approved.gate_run_id, running, queued, done)] == [
        "cancelled",
        "succeeded",
        "cancelled",
        "cancelled",
        "succeeded",
    ]
    attempt = one(db, tables.attempt, id=f"{running}-attempt")
    assert (attempt.ended_at, attempt.reserved_tokens, attempt.pending_tokens) == (clock.now, None, 500)
    assert attempt.outcome == "cancelled"
    task = one(db, tables.task, id=seeded.task_ids["TASK-1"])
    assert (task.status, task.reserved_tokens, task.pending_tokens, task.reconciled) == (
        "cancelled",
        None,
        500,
        False,
    )
    assert one(db, tables.task, id=seeded.task_ids["TASK-2"]).status == "completed"
    assert rows(db, tables.usage_record) == usage
    assert one(db, tables.outbox).dedupe_key == f"request.cancelled:{seeded.request_id}:2"
    # Cổng đã đóng: quyết định cũ không còn giá trị.
    old = client.post(
        f"/api/v1/projects/{project}/requests/{seeded.request_id}/approvals",
        json={
            "gateRunId": seeded.gate_run_id,
            "gate": "design",
            "revision": 2,
            "digest": seeded.digest,
            "decision": "request_changes",
            "comment": "x",
        },
        headers=signed_in | {"Idempotency-Key": "late", "If-Match": etag_of(seeded.gate_run_id, 2)},
    )
    assert old.status_code == 412


@pytest.mark.parametrize("status", ["merged", "cancelled"])
def test_control_rejects_terminal_requests(client, db, signed_in, project, make_request, status):
    request_id = make_request(project, status=status)
    for action in ("pause", "resume", "cancel"):
        assert_blocked(control(client, signed_in, db, project, request_id, action), "not_applicable")
    assert (one(db, tables.request).revision, rows(db, tables.outbox), rows(db, tables.event)) == (1, [], [])


def test_control_preconditions_and_missing_objects(
    client, db, signed_in, project, make_request, make_project
):
    request_id = make_request(project)
    foreign = make_request(make_project("foreign"))
    url = f"/api/v1/projects/{project}/requests/{request_id}/pause"
    missing = client.post(url, json={"revision": 1}, headers=signed_in | {"Idempotency-Key": "a"})
    assert missing.status_code == 428
    old = command(client, signed_in, url, request_id, 2)
    assert (old.status_code, old.json()["current_revision"]) == (412, 1)
    for other in (foreign, "missing", "a%00b"):
        base = f"/api/v1/projects/{project}"
        for target in (f"{base}/requests/{other}/pause", f"{base}/tasks/{other}/retry"):
            response = command(client, signed_in, target, other, 1)
            assert (response.status_code, response.json()["code"]) == (404, "not_found"), target


def test_pause_and_cancel_with_one_key_conflict(client, db, signed_in, project, make_request):
    request_id = make_request(project)
    base = f"/api/v1/projects/{project}/requests/{request_id}"
    assert command(client, signed_in, f"{base}/pause", request_id, 1, key="k").status_code == 200
    assert command(client, signed_in, f"{base}/cancel", request_id, 1, key="k").status_code == 409


def test_retry_moves_the_request_back_to_the_task(
    client, db, app, engine, owner, signed_in, project, seed_gate
):
    seeded = seed_gate(project, tasks={"TASK-1": [], "TASK-2": ["TASK-1"]}, status="failed")
    settle(engine, owner, seeded)
    task_id = seeded.task_ids["TASK-2"]
    with engine.begin() as conn:
        conn.execute(update(tables.task).where(tables.task.c.id == task_id).values(status="failed"))
    response = retry(client, signed_in, db, project, task_id)
    assert (response.status_code, response.json()["value"]) == (
        200,
        {"requestId": seeded.request_id, "revision": 2},
    )
    task = one(db, tables.task, id=task_id)
    assert (task.status, task.retry_temporary, task.revision) == ("queued", 1, 2)
    request = one(db, tables.request)
    definition = app.state.registry.workflows["small-change"]
    assert (request.status, request.current_stage_id) == ("running", definition.per_task[0])
    # Bước của task thứ hai, sau toàn bộ bước của task thứ nhất.
    assert request.cursor == len(definition.planning) + len(definition.design.stages) + len(
        definition.per_task
    )
    message = one(db, tables.outbox)
    assert (message.topic, message.dedupe_key) == (
        "request.advance",
        f"request.advance:{seeded.request_id}:2",
    )
    assert message.payload == {"request_id": seeded.request_id, "task_id": task_id}
    assert one(db, tables.event).type == "retry"
    assert one(db, tables.retry_grant).cause == "owner"


@pytest.mark.parametrize(
    ("task", "reason"),
    [
        ({"retry_kind": "temporary", "retry_temporary": 1}, "retry_limit"),
        ({"retry_kind": "scope", "retry_scope": 1}, "retry_limit"),
        ({"retry_kind": "fix", "retry_fix": 2}, "retry_limit"),
        ({"retry_kind": "fix", "retry_fix": 1}, None),
        ({"retry_fix": 2, "retry_temporary": 0}, None),
        ({"reconciled": False}, "reconciliation_required"),
        ({"pending_tokens": 1}, "reconciliation_required"),
        ({"reserved_tokens": 1}, "budget_exhausted"),
        ({"status": "completed"}, "not_applicable"),
        ({"status": "blocked"}, None),
    ],
)
def test_retry_respects_kind_limit_and_reconciliation(
    client, db, engine, owner, signed_in, project, seed_gate, task, reason
):
    seeded = seed_gate(project, status="failed")
    settle(engine, owner, seeded)
    with engine.begin() as conn:
        conn.execute(update(tables.task).values({"status": "failed"} | task))
    response = retry(client, signed_in, db, project, seeded.task_ids["TASK-1"])
    if reason is None:
        assert response.status_code == 200
    else:
        assert_blocked(response, reason)
        assert rows(db, tables.outbox) == []


def test_retry_limits_the_whole_request_and_waits_for_every_attempt(
    client, db, app, engine, owner, signed_in, project, seed_gate
):
    seeded = seed_gate(project, tasks={"TASK-1": [], "TASK-2": []}, status="failed")
    settle(engine, owner, seeded)
    first, second = seeded.task_ids["TASK-1"], seeded.task_ids["TASK-2"]
    limit = app.state.registry.workflows["small-change"].max_extra_attempts_per_request
    with engine.begin() as conn:
        conn.execute(update(tables.task).values(status="failed"))
        conn.execute(update(tables.task).where(tables.task.c.id == second).values(retry_fix=limit))
    assert_blocked(retry(client, signed_in, db, project, first), "retry_limit")
    with engine.begin() as conn:
        conn.execute(update(tables.task).values(retry_fix=0))
        add_run(conn, seeded, "failed", task_key="TASK-2", attempt={"pending_tokens": 10})
    assert_blocked(retry(client, signed_in, db, project, first), "reconciliation_required")


@pytest.mark.parametrize("status", ["paused", "cancelled", "merged"])
def test_retry_needs_a_live_request(client, db, engine, signed_in, project, seed_gate, status):
    seeded = seed_gate(project, status=status)
    with engine.begin() as conn:
        conn.execute(update(tables.task).values(status="failed"))
    assert_blocked(retry(client, signed_in, db, project, seeded.task_ids["TASK-1"]), "not_applicable")


def test_pause_and_approve_race_leaves_a_legal_state(client, db, signed_in, project, seed_gate):
    for _ in range(20):
        seeded = seed_gate(project, tasks={})  # task.key là duy nhất trong project
        base = f"/api/v1/projects/{project}/requests/{seeded.request_id}"
        barrier = threading.Barrier(2)

        def pause(base=base, seeded=seeded, barrier=barrier):
            barrier.wait()
            return command(client, signed_in, f"{base}/pause", seeded.request_id, 1)

        def accept(seeded=seeded, barrier=barrier):
            barrier.wait()
            return approve(client, signed_in, seeded)

        with ThreadPoolExecutor(2) as pool:
            paused, approved = [f.result(timeout=30) for f in (pool.submit(pause), pool.submit(accept))]
        request = one(db, tables.request, id=seeded.request_id)
        decisions = rows(db, tables.approval, gate_run_id=seeded.gate_run_id)
        outcome = (paused.status_code, approved.status_code, request.status, len(decisions))
        assert outcome in ((200, 422, "paused", 0), (412, 200, "running", 1)), outcome


@pytest.mark.parametrize("status", ["running", "failed", "blocked", "pr_open"])
def test_retry_is_refused_while_a_gate_is_undecided(
    client, db, engine, signed_in, project, seed_gate, status
):
    seeded = seed_gate(project, status=status)
    with engine.begin() as conn:
        conn.execute(update(tables.task).values(status="failed"))
        # Cả khi stage run của cổng không còn "đang chờ", cổng chưa quyết định vẫn chặn.
        conn.execute(update(tables.stage_run).values(status="failed"))
    assert_blocked(retry(client, signed_in, db, project, seeded.task_ids["TASK-1"]), "not_applicable")
    assert (one(db, tables.request).revision, rows(db, tables.outbox)) == (1, [])


@pytest.mark.parametrize("live", ["queued", "running", "waiting_approval"])
def test_retry_is_refused_while_another_run_is_unfinished(
    client, db, engine, owner, signed_in, project, seed_gate, live
):
    seeded = seed_gate(project, tasks={"TASK-1": [], "TASK-2": []}, status="running")
    settle(engine, owner, seeded)
    with engine.begin() as conn:
        conn.execute(
            update(tables.task).where(tables.task.c.id == seeded.task_ids["TASK-1"]).values(status="failed")
        )
        add_run(conn, seeded, live, task_key="TASK-2")
    assert_blocked(retry(client, signed_in, db, project, seeded.task_ids["TASK-1"]), "not_applicable")
    assert rows(db, tables.outbox) == []


def test_approve_and_retry_race_never_skips_the_approval(client, db, engine, signed_in, project, seed_gate):
    for number in range(20):
        key = f"TASK-{number + 1}"
        seeded = seed_gate(project, tasks={key: []})
        task_id = seeded.task_ids[key]
        with engine.begin() as conn:
            conn.execute(update(tables.task).where(tables.task.c.id == task_id).values(status="failed"))
        barrier = threading.Barrier(2)

        def again(task_id=task_id, barrier=barrier):
            barrier.wait()
            url = f"/api/v1/projects/{project}/tasks/{task_id}/retry"
            return command(client, signed_in, url, task_id, 1)

        def accept(seeded=seeded, barrier=barrier):
            barrier.wait()
            return approve(client, signed_in, seeded)

        with ThreadPoolExecutor(2) as pool:
            retried, approved = [f.result(timeout=30) for f in (pool.submit(again), pool.submit(accept))]
        decided = rows(db, tables.approval, gate_run_id=seeded.gate_run_id)
        assert (approved.status_code, len(decided)) == (200, 1)
        # Retry chỉ được sau khi cổng đã được duyệt; trước đó nó bị từ chối.
        assert retried.status_code in (200, 422), retried.json()
        assert one(db, tables.request, id=seeded.request_id).status == "running"


@pytest.mark.parametrize(
    ("failed_at", "design_approved", "expected"),
    [
        ("reproduce", False, "reproduce"),
        ("reproduce", True, "reproduce"),
        ("implement", True, "implement"),
        (None, True, "implement"),
        # Cổng design chưa duyệt: không được nhảy qua nó.
        ("implement", False, "design"),
        (None, False, "design"),
    ],
)
def test_retry_restarts_at_the_failed_stage_without_passing_a_gate(
    client,
    db,
    app,
    engine,
    owner,
    signed_in,
    project,
    seed_gate,
    add_gate,
    failed_at,
    design_approved,
    expected,
):
    definition = app.state.registry.workflows["bugfix"]
    stages = {
        "reproduce": definition.after_plan[0],
        "implement": definition.per_task[0],
        "verify": definition.per_task[1],
        "design": definition.design.stages[0],
    }
    seeded = seed_gate(project, workflow="bugfix", touches_ui=True, status="failed")
    settle(engine, owner, seeded)
    if design_approved:
        settle(engine, owner, add_gate(project, seeded.request_id, "design", "bugfix"))
    with engine.begin() as conn:
        conn.execute(update(tables.task).values(status="failed"))
        if failed_at:
            # Lần hỏng cũ hơn ở stage khác không được tính.
            add_run(conn, seeded, "failed", stage_id=definition.per_task[1])
            add_run(conn, seeded, "failed", stage_id=stages[failed_at])
    assert retry(client, signed_in, db, project, seeded.task_ids["TASK-1"]).status_code == 200
    request = one(db, tables.request)
    assert request.current_stage_id == stages[expected]
    steps = app.state.registry.expand(
        "bugfix",
        RequestFlags(touches_ui=True, touches_backend=False, has_approved_baseline=False),
        {"TASK-1": []},
    )
    assert steps[request.cursor].stage_id == stages[expected]


@pytest.mark.parametrize(
    ("failed", "retry_kind", "scope_route", "expected"),
    [
        ("verify", "temporary", None, "verify"),
        ("verify", "fix", None, "implement"),  # verify.on_fail.route
        ("verify", "scope", None, "verify"),  # verify không khai báo scope_error
        ("verify", "scope", "implement", "implement"),
        ("implement", "fix", None, "implement"),  # implement không khai báo on_fail
        ("implement", "scope", None, "implement"),
    ],
)
def test_retry_restarts_where_the_route_of_the_retry_kind_points(
    client, db, app, engine, owner, signed_in, project, seed_gate, failed, retry_kind, scope_route, expected
):
    registry = app.state.registry
    implement, verify = registry.workflows["small-change"].per_task
    stages = {"implement": implement, "verify": verify}
    if scope_route:  # registry thật chỉ có scope_error trỏ về chính nó
        definition = registry.stages[stages[failed]]
        route = registry.stages[implement].scope_error.model_copy(update={"route": stages[scope_route]})
        changed = definition.model_copy(update={"scope_error": route})
        app.state.registry = registry.model_copy(
            update={"stages": dict(registry.stages) | {stages[failed]: changed}}
        )
    seeded = seed_gate(project, status="failed")
    settle(engine, owner, seeded)
    with engine.begin() as conn:
        conn.execute(update(tables.task).values(status="failed", retry_kind=retry_kind))
        add_run(conn, seeded, "failed", stage_id=stages[failed])
    assert retry(client, signed_in, db, project, seeded.task_ids["TASK-1"]).status_code == 200
    assert one(db, tables.request).current_stage_id == stages[expected]


def test_retry_ignores_a_failure_that_later_succeeded(
    client, db, app, engine, owner, signed_in, project, seed_gate
):
    definition = app.state.registry.workflows["bugfix"]
    reproduce, implement = definition.after_plan[0], definition.per_task[0]
    seeded = seed_gate(project, workflow="bugfix", status="blocked")
    settle(engine, owner, seeded)
    with engine.begin() as conn:
        conn.execute(update(tables.task).values(status="blocked"))
        add_run(conn, seeded, "failed", stage_id=reproduce)
        add_run(conn, seeded, "succeeded", stage_id=reproduce)
        add_run(conn, seeded, "cancelled", stage_id=implement)
    assert retry(client, signed_in, db, project, seeded.task_ids["TASK-1"]).status_code == 200
    assert one(db, tables.request).current_stage_id == implement


def test_deciding_the_newest_gate_closes_the_older_ones(
    client, db, clock, engine, signed_in, project, seed_gate, add_gate
):
    older = seed_gate(project)
    newer = add_gate(project, older.request_id, "plan", "small-change", task_ids=older.task_ids)
    assert approve(client, signed_in, newer).status_code == 200
    closed = one(db, tables.gate, gate_run_id=older.gate_run_id)
    assert (closed.closed_reason, closed.closed_at, closed.revision) == ("superseded", clock.now, 2)
    assert one(db, tables.stage_run, id=older.gate_run_id).status == "cancelled"
    assert one(db, tables.stage_run, id=newer.gate_run_id).status == "succeeded"
    assert one(db, tables.gate, gate_run_id=newer.gate_run_id).closed_at is None
    with engine.begin() as conn:
        conn.execute(update(tables.task).values(status="failed"))
    assert retry(client, signed_in, db, project, older.task_ids["TASK-1"]).status_code == 200


def test_approve_and_cancel_race_leaves_a_legal_state(client, db, signed_in, project, seed_gate):
    for _ in range(20):
        seeded = seed_gate(project, tasks={})
        url = f"/api/v1/projects/{project}/requests/{seeded.request_id}/cancel"
        barrier = threading.Barrier(2)

        def cancel(url=url, seeded=seeded, barrier=barrier):
            barrier.wait()
            return command(client, signed_in, url, seeded.request_id, 1)

        def accept(seeded=seeded, barrier=barrier):
            barrier.wait()
            return approve(client, signed_in, seeded)

        with ThreadPoolExecutor(2) as pool:
            cancelled, approved = [f.result(timeout=30) for f in (pool.submit(cancel), pool.submit(accept))]
        request = one(db, tables.request, id=seeded.request_id)
        decided = rows(db, tables.approval, gate_run_id=seeded.gate_run_id)
        outcome = (cancelled.status_code, approved.status_code, request.status, len(decided))
        assert outcome in ((200, 412, "cancelled", 0), (412, 200, "running", 1)), outcome


def test_every_transition_outside_the_table_is_rejected():
    # Mọi trạng thái trước merged; cancelled là kết thúc.
    open_states = ("planning", "waiting_approval", "running", "pr_open", "paused", "blocked", "failed")
    actions = {"pause", "block", "fail", "cancel", "submit", "retry", "open_gate", "open_pr", "merge"}
    actions.add("retry_planning")
    actions |= {"approve_plan", "approve_design", "approve_pr", "change_plan", "change_design", "change_pr"}
    actions |= {f"resume_{status}" for status in RequestStatus}
    expected = {}
    for action, target in (("pause", "paused"), ("block", "blocked"), ("fail", "failed")):
        expected |= {(status, action): target for status in open_states if status != target}
    expected |= {(status, "cancel"): "cancelled" for status in open_states}
    for stopped in ("paused", "blocked"):
        expected |= {(stopped, f"resume_{status}"): status for status in open_states if status != stopped}
    expected |= {(status, "retry"): "running" for status in ("running", "pr_open", "blocked", "failed")}
    expected |= {(status, "retry_planning"): "planning" for status in ("failed", "blocked")}
    expected |= {
        ("planning", "submit"): "planning",
        ("planning", "open_gate"): "waiting_approval",
        ("running", "open_gate"): "waiting_approval",
        ("running", "open_pr"): "pr_open",
        ("pr_open", "approve_pr"): "pr_open",
        ("pr_open", "merge"): "merged",
        ("waiting_approval", "approve_plan"): "running",
        ("waiting_approval", "approve_design"): "running",
        ("waiting_approval", "change_plan"): "planning",
        ("waiting_approval", "change_design"): "running",
        ("pr_open", "change_pr"): "running",
    }
    assert {(str(k[0]), k[1]): str(v) for k, v in TRANSITIONS.items()} == expected
    for current, action in itertools.product(RequestStatus, actions | {"", "resume"}):
        if (current, action) in expected:
            assert next_request_status(current, action) == expected[current, action]
        else:
            with pytest.raises(ValueError):
                next_request_status(current, action)


def test_the_resume_route_only_resumes_a_paused_request(client, db, signed_in, project, make_request):
    request_id = make_request(project, status="blocked", previous_status="running")
    assert_blocked(control(client, signed_in, db, project, request_id, "resume"), "not_applicable")
    assert one(db, tables.request).status == "blocked"


def test_pause_preserves_blocked_history_and_resume_returns_to_blocked(
    client, db, engine, signed_in, project, make_request
):
    request_id = make_request(project, status="blocked")
    with engine.begin() as conn:
        conn.execute(
            update(tables.request)
            .where(tables.request.c.id == request_id)
            .values(previous_status="running", blocked_reason="artifact_invalid")
        )
    assert control(client, signed_in, db, project, request_id, "pause").status_code == 200
    assert control(client, signed_in, db, project, request_id, "resume").status_code == 200
    row = one(db, tables.request, id=request_id)
    assert (row.status, row.previous_status, row.blocked_reason) == ("blocked", "running", "artifact_invalid")


def test_owner_retries_failed_planning_request(client, db, signed_in, project, make_request):
    request_id = make_request(project, status="failed")
    response = control(client, signed_in, db, project, request_id, "retry")
    assert response.status_code == 200
    row = one(db, tables.request, id=request_id)
    assert (row.status, row.previous_status, row.blocked_reason) == ("planning", None, None)
    assert one(db, tables.retry_grant).cause == "owner"


def test_pause_keeps_running_attempt_and_cancel_revokes_it(
    client, db, engine, owner, signed_in, project, seed_gate
):
    seeded = seed_gate(project, status="running")
    settle(engine, owner, seeded)
    with engine.begin() as conn:
        run_id = add_run(
            conn,
            seeded,
            "running",
            attempt={"holds_write": True, "lease_expires_at": datetime.now(UTC) + timedelta(minutes=1)},
        )
    before = one(db, tables.request, id=seeded.request_id).policy_epoch
    assert control(client, signed_in, db, project, seeded.request_id, "pause").status_code == 200
    assert one(db, tables.attempt, stage_run_id=run_id).holds_write is True
    assert one(db, tables.request, id=seeded.request_id).policy_epoch == before
    assert control(client, signed_in, db, project, seeded.request_id, "cancel").status_code == 200
    assert one(db, tables.attempt, stage_run_id=run_id).holds_write is False
    assert one(db, tables.request, id=seeded.request_id).policy_epoch == before + 1


def test_resume_rejects_revoked_approval(client, db, app, engine, owner, signed_in, project, seed_gate):
    seeded = seed_gate(project, status="running")
    settle(engine, owner, seeded)
    with engine.begin() as conn:
        conn.execute(
            update(tables.request)
            .where(tables.request.c.id == seeded.request_id)
            .values(cursor=len(app.state.registry.workflows["small-change"].planning))
        )
        conn.execute(
            update(tables.approval)
            .where(tables.approval.c.request_id == seeded.request_id)
            .values(active=False)
        )
    assert control(client, signed_in, db, project, seeded.request_id, "pause").status_code == 200
    assert_blocked(control(client, signed_in, db, project, seeded.request_id, "resume"), "approval_invalid")


def test_request_retry_requires_reconciliation(client, db, engine, signed_in, project, make_request):
    request_id = make_request(project, status="blocked")
    with engine.begin() as conn:
        conn.execute(
            update(tables.request)
            .where(tables.request.c.id == request_id)
            .values(blocked_reason="reconciliation_required")
        )
    assert_blocked(control(client, signed_in, db, project, request_id, "retry"), "reconciliation_required")


def test_resume_rejects_changed_plan_base(client, db, engine, owner, signed_in, project, seed_gate, app):
    seeded = seed_gate(project, status="running")
    settle(engine, owner, seeded)
    with engine.begin() as conn:
        conn.execute(
            update(tables.request)
            .where(tables.request.c.id == seeded.request_id)
            .values(cursor=len(app.state.registry.workflows["small-change"].planning), base_sha="b" * 40)
        )
    assert control(client, signed_in, db, project, seeded.request_id, "pause").status_code == 200
    assert_blocked(control(client, signed_in, db, project, seeded.request_id, "resume"), "base_changed")


def test_resume_accepts_plan_base_with_active_carryover(
    client, db, engine, owner, signed_in, project, seed_gate, app
):
    import uuid

    from aegisflow.contracts.entities import ApprovalCarryover

    seeded = seed_gate(project, status="running")
    settle(engine, owner, seeded)
    old, current = "a" * 40, "b" * 40
    approval_id = uuid.uuid4().hex
    with engine.begin() as conn:
        conn.execute(
            update(tables.request)
            .where(tables.request.c.id == seeded.request_id)
            .values(cursor=len(app.state.registry.workflows["small-change"].planning), base_sha=current)
        )
        conn.execute(
            update(tables.plan)
            .where(tables.plan.c.project_id == project, tables.plan.c.request_id == seeded.request_id)
            .values(payload={"base_sha": old, "tasks": []})
        )
        approval_id = conn.scalar(
            select(tables.approval.c.id).where(
                tables.approval.c.project_id == project,
                tables.approval.c.request_id == seeded.request_id,
                tables.approval.c.gate == "plan",
            )
        )
        assert approval_id is not None
        conn.execute(
            update(tables.approval)
            .where(tables.approval.c.project_id == project, tables.approval.c.id == approval_id)
            .values(decision="approved", active=True)
        )
        carry = ApprovalCarryover(
            approval_id=approval_id,
            gate="plan",
            from_base_sha=old,
            to_base_sha=current,
            changed_paths=(),
            rule_version="v1",
            overlap=(),
            patch_applies=True,
            refactor_ui=False,
        )
        conn.execute(
            insert(tables.approval_carryover).values(
                project_id=project,
                id=uuid.uuid4().hex,
                approval_id=approval_id,
                payload=carry.model_dump(mode="json"),
            )
        )
    assert control(client, signed_in, db, project, seeded.request_id, "pause").status_code == 200
    assert control(client, signed_in, db, project, seeded.request_id, "resume").status_code == 200


def test_request_retry_restores_running_after_pause_then_block(
    client, db, engine, signed_in, project, make_request, app
):
    request_id = make_request(project, status="running")
    assert control(client, signed_in, db, project, request_id, "pause").status_code == 200
    with engine.begin() as conn:
        conn.execute(
            update(tables.request)
            .where(tables.request.c.id == request_id)
            .values(
                status="blocked",
                blocked_reason="artifact_invalid",
                cursor=len(app.state.registry.workflows["feature"].planning),
            )
        )
    assert control(client, signed_in, db, project, request_id, "retry").status_code == 200
    row = one(db, tables.request, id=request_id)
    assert (row.status, row.previous_status, row.blocked_reason) == ("running", None, None)
    assert one(db, tables.retry_grant).cause == "owner"


def test_retry_does_not_start_after_latest_task_run(
    client, db, app, engine, owner, signed_in, project, seed_gate
):
    seeded = seed_gate(project, status="failed")
    settle(engine, owner, seeded)
    first, second = app.state.registry.workflows["small-change"].per_task
    with engine.begin() as conn:
        conn.execute(update(tables.task).values(status="failed"))
        add_run(conn, seeded, "failed", stage_id=second)
        add_run(conn, seeded, "cancelled", stage_id=first)
        conn.execute(
            update(tables.request).values(blocked_reason="artifact_invalid", previous_status="running")
        )
    assert retry(client, signed_in, db, project, seeded.task_ids["TASK-1"]).status_code == 200
    row = one(db, tables.request)
    assert (row.current_stage_id, row.blocked_reason, row.previous_status) == (first, None, None)
    assert one(db, tables.retry_grant).cause == "owner"


def test_request_retry_rejects_pending_attempt_tokens(
    client, db, engine, owner, signed_in, project, seed_gate
):
    seeded = seed_gate(project, status="blocked")
    settle(engine, owner, seeded)
    with engine.begin() as conn:
        add_run(conn, seeded, "failed", attempt={"pending_tokens": 1})
    assert_blocked(
        control(client, signed_in, db, project, seeded.request_id, "retry"), "reconciliation_required"
    )


def test_snapshot_reports_blocked_reason(client, engine, signed_in, project, make_request):
    request_id = make_request(project, status="blocked")
    with engine.begin() as conn:
        conn.execute(
            update(tables.request)
            .where(tables.request.c.id == request_id)
            .values(blocked_reason="artifact_invalid")
        )
    response = client.get(f"/api/v1/projects/{project}/snapshot", headers=signed_in)
    assert response.status_code == 200
    [view] = response.json()["requests"]
    assert view["blockedReason"] == "artifact_invalid"
    with engine.begin() as conn:
        conn.execute(update(tables.request).where(tables.request.c.id == request_id).values(status="paused"))
    response = client.get(f"/api/v1/projects/{project}/snapshot", headers=signed_in)
    assert response.json()["requests"][0]["blockedReason"] is None


def test_request_retry_needs_membership_and_replays_the_same_key(
    client, db, make_project, member_project, make_request, signed_in, project
):
    hidden = make_request(make_project("hidden-retry"), status="failed")
    hidden_project = one(db, tables.request, id=hidden).project_id
    assert control(client, signed_in, db, hidden_project, hidden, "retry").status_code == 404
    request_id = make_request(project, status="failed")
    revision = one(db, tables.request, id=request_id).revision
    headers = signed_in | {"Idempotency-Key": uuid.uuid4().hex, "If-Match": etag_of(request_id, revision)}
    url = f"/api/v1/projects/{project}/requests/{request_id}/retry"
    replies = [client.post(url, json={"revision": revision}, headers=headers) for _ in range(2)]
    assert [reply.status_code for reply in replies] == [200, 200]
    assert replies[0].json() == replies[1].json()
    assert len(rows(db, tables.retry_grant)) == len(rows(db, tables.outbox)) == 1


@pytest.mark.parametrize("tasks", [{"TASK-1": ["TASK-1"]}, {"TASK-1": ["TASK-404"]}])
def test_broken_task_graph_can_still_be_read_and_cancelled(client, db, signed_in, project, seed_gate, tasks):
    seeded = seed_gate(project, tasks=tasks)
    url = f"/api/v1/projects/{project}/requests/{seeded.request_id}"
    detail = client.get(url, headers=signed_in)
    assert detail.status_code == 200, detail.text
    assert client.get(f"/api/v1/projects/{project}/requests", headers=signed_in).status_code == 200
    response = control(client, signed_in, db, project, seeded.request_id, "cancel")
    assert response.status_code == 200, response.text
    assert one(db, tables.request, id=seeded.request_id).status == "cancelled"
    assert client.get(url, headers=signed_in).status_code == 200


def test_resume_rejects_changed_agent_pin(client, signed_in, project, make_request, monkeypatch, app):
    from types import SimpleNamespace

    from aegisflow.context import agent_pins

    request_id = make_request(project, status="paused", previous_status="planning")
    monkeypatch.setattr(
        agent_pins, "for_request", lambda *args: SimpleNamespace(version="old", registry=app.state.registry)
    )
    response = command(
        client, signed_in, f"/api/v1/projects/{project}/requests/{request_id}/resume", request_id, 1
    )
    assert response.status_code == 409
    assert response.json()["code"] == "agent_version_changed"


def test_broken_snapshot_still_lets_the_owner_pause_and_cancel(
    client, signed_in, db, project, make_request, monkeypatch
):
    """Bản đã ghim hỏng thì không chạy tiếp được, nhưng luôn dừng được."""
    from aegisflow.api.errors import ApiError
    from aegisflow.context import agent_pins

    def broken(*args):
        raise ApiError(409, "snapshot_corrupt", "Agent snapshot is unavailable")

    monkeypatch.setattr(agent_pins, "for_request", broken)
    paused = make_request(project, status="planning")
    assert control(client, signed_in, db, project, paused, "pause").status_code == 200
    db.rollback()
    refused = control(client, signed_in, db, project, paused, "resume")
    assert (refused.status_code, refused.json()["code"]) == (409, "snapshot_corrupt")
    db.rollback()
    assert control(client, signed_in, db, project, paused, "cancel").status_code == 200
