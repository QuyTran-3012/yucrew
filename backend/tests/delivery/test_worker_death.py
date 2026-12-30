from collections import Counter
from datetime import UTC, datetime, timedelta
from uuid import uuid4

import pytest
from sqlalchemy import func, select, update

from aegisflow.db import tables as t
from aegisflow.db.engine import etag_of
from aegisflow.delivery.draft_pr import lookup_operation
from aegisflow.orchestration import execute, recovery
from aegisflow.orchestration.commit import LeaseLost
from aegisflow.orchestration.outputs import adapter_outputs
from aegisflow.orchestration.policy import EnginePolicy
from tests.orchestration.conftest import REGISTRY


class Crash(BaseException):
    pass


def die_and_recover(lab, request, limit=None):
    with pytest.raises(Crash):
        lab.resume(request)
    with lab.engine.begin() as conn:
        attempt = conn.execute(
            select(t.attempt).where(t.attempt.c.request_id == request.id, t.attempt.c.ended_at.is_(None))
        ).one()
        succeeded = set(
            conn.scalars(
                select(t.stage_run.c.id).where(
                    t.stage_run.c.request_id == request.id, t.stage_run.c.status == "succeeded"
                )
            )
        )
        if limit is not None:
            conn.execute(
                update(t.budget_fund)
                .where(t.budget_fund.c.scope == "request", t.budget_fund.c.scope_key == request.id)
                .values(limit_tokens=limit)
            )
        conn.execute(
            update(t.attempt)
            .where(t.attempt.c.id == attempt.id)
            .values(lease_expires_at=datetime.now(UTC) - timedelta(seconds=30))
        )
        expired = next(x for x in recovery.scan_expired(conn) if x.attempt_id == attempt.id)
    decision = recovery.recover(
        lab.engine,
        expired,
        lambda _: recovery.Observations(process="stopped", external="clear"),
        registry=REGISTRY,
        policy=EnginePolicy(),
        now=datetime.now(UTC) - timedelta(seconds=10),
    )
    assert decision.action in ("requeued", "blocked")
    recovery.reconcile_operations(
        lab.engine,
        lambda op: lookup_operation(
            op,
            repo_for=lambda _: lab.clone,
            transport_for=lambda _: lab.transport,
            github_for=lambda _: lab.github,
        ),
    )
    if decision.action == "blocked":
        with lab.engine.connect() as conn:
            row = conn.execute(select(t.request).where(t.request.c.id == request.id)).one()
        assert row.blocked_reason == "crash"
        response = lab.client.post(
            f"/api/v1/projects/{lab.project}/requests/{request.id}/retry",
            json={"revision": row.revision},
            headers=lab.signed_in
            | {"Idempotency-Key": uuid4().hex, "If-Match": etag_of(request.id, row.revision)},
        )
        assert response.status_code == 200, response.status_code
    return lab.resume(request), attempt, succeeded


@pytest.mark.parametrize("point", ["implement", "after_push", "after_create", "pr_result", "review"])
def test_worker_dies(small_lab, monkeypatch, point):
    lab = small_lab
    request = lab.create()
    calls, reached, before = [], [], []
    original = lab.adapter.run

    def run(data, output, stop):
        outputs = adapter_outputs(REGISTRY.stages[data.stage_id], data.workflow)
        calls.append((data.stage_id, data.task_key, data.attempt_id))
        result = original(data, output, stop)
        target = {"implement": "handoff", "pr_result": "pr", "review": "review"}.get(point)
        if target in outputs and not reached:
            reached.append(data.attempt_id)
            before.append(len(calls))
            raise Crash()
        return result

    monkeypatch.setattr(lab.adapter, "run", run)
    if point == "after_push":
        push = lab.transport.push

        def die(*args, **kwargs):
            result = push(*args, **kwargs)
            if not reached:
                reached.append(True)
                before.append(len(calls))
                raise Crash()
            return result

        monkeypatch.setattr(lab.transport, "push", die)
    if point == "after_create":

        def die_after_create():
            if not reached:
                reached.append(True)
                before.append(len(calls))
                raise Crash()

        lab.github.after = die_after_create
    # Model đã gọi mà chưa rõ số token thì quỹ giữ trọn trần của bước: implement cần chủ dự án tăng hạn mức.
    row, attempt, succeeded = die_and_recover(lab, request, 2_000_000 if point == "implement" else None)
    assert reached
    assert row.status == "pr_open", (row.status, row.blocked_reason)
    assert lab.github.creates == len(lab.github.pulls) == len(lab.pushes) == 1
    assert lab.git(lab.remote, "rev-parse", f"refs/heads/aegisflow/{request.key}") == row.head_sha
    with lab.engine.connect() as conn:
        ops = conn.scalar(
            select(func.count())
            .select_from(t.external_operation)
            .where(
                t.external_operation.c.request_id == request.id,
                t.external_operation.c.kind == "pull_request",
                t.external_operation.c.status == "confirmed",
            )
        )
        duplicates = conn.execute(
            select(t.usage_record.c.attempt_id)
            .join(t.attempt, t.attempt.c.id == t.usage_record.c.attempt_id)
            .where(t.attempt.c.request_id == request.id)
            .group_by(t.usage_record.c.attempt_id)
            .having(func.count() > 1)
        ).all()
        diffs = conn.execute(
            select(t.task.c.id, t.stage_run.c.id)
            .join(t.stage_run, t.stage_run.c.task_id == t.task.c.id)
            .join(t.artifact, t.artifact.c.stage_run_id == t.stage_run.c.id)
            .where(
                t.task.c.request_id == request.id,
                t.stage_run.c.status == "succeeded",
                t.artifact.c.kind.in_(("diff", "patch")),
            )
        ).all()
        tasks = conn.scalar(select(func.count()).select_from(t.task).where(t.task.c.request_id == request.id))
        old_attempts = set(
            conn.scalars(select(t.attempt.c.id).where(t.attempt.c.stage_run_id.in_(succeeded)))
        )
    assert ops == 1 and not duplicates
    assert len(diffs) == tasks and len({task for task, _ in diffs}) == tasks
    counts = Counter((stage, task) for stage, task, _ in calls)
    assert max(counts.values()) <= 2
    prior = {(stage, task) for stage, task, a in calls if a in old_attempts}
    assert all((stage, task) not in prior for stage, task, _ in calls[before[0] :])


def test_death_with_late_worker(small_lab, monkeypatch):
    lab = small_lab
    request = lab.create()
    accept = execute.accept
    captured = []

    def die(conn, lease, outputs, **kwargs):
        stage = conn.scalar(select(t.stage_run.c.stage_id).where(t.stage_run.c.id == lease.run_id))
        names = adapter_outputs(REGISTRY.stages[stage], "small-change")
        if "handoff" in names and not captured:
            captured.append((lease, outputs, kwargs))
            raise Crash()
        return accept(conn, lease, outputs, **kwargs)

    monkeypatch.setattr(execute, "accept", die)
    row, attempt, _ = die_and_recover(lab, request)
    assert row.status == "pr_open" and len(captured) == 1
    lease, outputs, kwargs = captured[0]
    assert lease.attempt_id == attempt.id
    with lab.engine.connect() as conn:
        before = tuple(
            conn.scalar(select(func.count()).select_from(table))
            for table in (t.artifact, t.event, t.external_operation)
        )
        request_before = conn.execute(select(t.request).where(t.request.c.id == request.id)).one()
    with pytest.raises(LeaseLost), lab.engine.begin() as conn:
        accept(conn, lease, outputs, **kwargs)
    with lab.engine.connect() as conn:
        after = tuple(
            conn.scalar(select(func.count()).select_from(table))
            for table in (t.artifact, t.event, t.external_operation)
        )
        request_after = conn.execute(select(t.request).where(t.request.c.id == request.id)).one()
    assert before == after and request_before == request_after
    assert len(lab.pushes) == lab.github.creates == len(lab.github.pulls) == 1


def test_implement_death_stops_at_the_default_budget(small_lab, monkeypatch):
    lab = small_lab
    request = lab.create()
    original = lab.adapter.run
    reached = []

    def run(data, output, stop):
        result = original(data, output, stop)
        if "handoff" in adapter_outputs(REGISTRY.stages[data.stage_id], data.workflow) and not reached:
            reached.append(data.attempt_id)
            raise Crash()
        return result

    monkeypatch.setattr(lab.adapter, "run", run)
    row, _, _ = die_and_recover(lab, request)
    assert reached and (row.status, row.blocked_reason) == ("blocked", "budget")
    assert not lab.pushes and not lab.github.pulls
