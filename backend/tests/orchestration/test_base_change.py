"""Đổi base giữ nguyên tính nguyên tử của request."""

from datetime import UTC, datetime

import pytest
from sqlalchemy import func, insert, select, update

from aegisflow.api.decisions import request_steps
from aegisflow.db import tables as t
from aegisflow.delivery.carryover import BaseDecision
from aegisflow.orchestration.base_change import apply_base_change, impact_for
from tests.orchestration.conftest import REGISTRY


def test_base_change_interfaces_are_available():
    assert callable(impact_for)
    assert callable(apply_base_change)


def test_stale_base_blocks_request_and_records_metadata(engine, make_project, seed_gate, owner):
    project = make_project("base-change")
    seeded = seed_gate(project, workflow="feature", base_sha="a" * 40)
    with engine.begin() as conn:
        conn.execute(
            insert(t.approval).values(
                project_id=project,
                id="plan-approval",
                request_id=seeded.request_id,
                gate_run_id=seeded.gate_run_id,
                gate="plan",
                target_id=seeded.request_id,
                revision=1,
                digest=seeded.digest,
                decision="approved",
                actor_id=owner,
                active=True,
            )
        )
        request = conn.execute(select(t.request).where(t.request.c.id == seeded.request_id)).one()
        steps = request_steps(conn, REGISTRY, request)
        final = len(steps) - len(REGISTRY.workflows["feature"].final.stages)
        conn.execute(
            update(t.request)
            .where(t.request.c.id == seeded.request_id)
            .values(status="pr_open", cursor=final)
        )
        assessed = conn.execute(select(t.request).where(t.request.c.id == seeded.request_id)).one()
        assert apply_base_change(
            conn,
            REGISTRY,
            seeded.request_id,
            from_base="a" * 40,
            to_base="b" * 40,
            assessed=assessed,
            plan_version=1,
            decision=BaseDecision(
                outcome="stale",
                reason="history_rewritten",
                changed_paths=("README.md",),
                overlap=(),
                patch_applies=None,
            ),
            now=datetime(2026, 12, 24, tzinfo=UTC),
        )
    with engine.connect() as conn:
        row = conn.execute(select(t.request).where(t.request.c.id == seeded.request_id)).one()
        event = conn.execute(select(t.event.c.payload).where(t.event.c.type == "request.base_changed")).one()
    assert (row.base_sha, row.status, row.blocked_reason) == ("a" * 40, "blocked", "stale_revision")
    assert event.payload["changedFiles"] == 1 and "changed_paths" not in event.payload


@pytest.mark.parametrize(
    "change",
    (
        "base",
        "head",
        "cursor",
        "status",
        "policy_epoch",
        "plan_version",
        "running_stage",
        "open_merge",
        "open_close",
    ),
)
def test_base_change_refuses_changed_assessment(engine, make_project, seed_gate, owner, change):
    project = make_project(f"base-change-{change}-race")
    seeded = seed_gate(project, workflow="feature", base_sha="a" * 40)
    with engine.begin() as conn:
        conn.execute(
            insert(t.approval).values(
                project_id=project,
                id="plan-approval-race",
                request_id=seeded.request_id,
                gate_run_id=seeded.gate_run_id,
                gate="plan",
                target_id=seeded.request_id,
                revision=1,
                digest=seeded.digest,
                decision="approved",
                actor_id=owner,
                active=True,
            )
        )
        request = conn.execute(select(t.request).where(t.request.c.id == seeded.request_id)).one()
        steps = request_steps(conn, REGISTRY, request)
        final = len(steps) - len(REGISTRY.workflows["feature"].final.stages)
        conn.execute(
            update(t.request)
            .where(t.request.c.id == seeded.request_id)
            .values(status="pr_open", cursor=final, head_sha="c" * 40)
        )
        assessed = conn.execute(select(t.request).where(t.request.c.id == seeded.request_id)).one()
        if change == "base":
            conn.execute(
                update(t.request).where(t.request.c.id == seeded.request_id).values(base_sha="e" * 40)
            )
        elif change == "head":
            conn.execute(
                update(t.request).where(t.request.c.id == seeded.request_id).values(head_sha="d" * 40)
            )
        elif change == "cursor":
            conn.execute(
                update(t.request).where(t.request.c.id == seeded.request_id).values(cursor=final - 1)
            )
        elif change == "status":
            conn.execute(update(t.request).where(t.request.c.id == seeded.request_id).values(status="paused"))
        elif change == "policy_epoch":
            conn.execute(update(t.request).where(t.request.c.id == seeded.request_id).values(policy_epoch=2))
        elif change == "plan_version":
            plan = conn.execute(
                select(t.plan).where(t.plan.c.project_id == project, t.plan.c.request_id == seeded.request_id)
            ).one()
            conn.execute(
                insert(t.plan).values(
                    project_id=project,
                    request_id=seeded.request_id,
                    version=2,
                    digest="f" * 64,
                    artifact_id=plan.artifact_id,
                    payload=plan.payload,
                )
            )
        elif change == "running_stage":
            conn.execute(
                insert(t.stage_run).values(
                    project_id=project,
                    request_id=seeded.request_id,
                    id="running-stage-run",
                    stage_id=REGISTRY.workflows["feature"].final.stages[0],
                    scope="request",
                    revision=1,
                    status="running",
                )
            )
        else:
            conn.execute(
                insert(t.external_operation).values(
                    project_id=project,
                    id=f"{change}-operation",
                    request_id=seeded.request_id,
                    kind="merge" if change == "open_merge" else "close_pr",
                    status="intended",
                )
            )
        before = conn.execute(select(t.request).where(t.request.c.id == seeded.request_id)).one()
        count = conn.scalar(select(func.count()).select_from(t.event))
        assert not apply_base_change(
            conn,
            REGISTRY,
            seeded.request_id,
            from_base="a" * 40,
            to_base="b" * 40,
            assessed=assessed,
            plan_version=1,
            decision=BaseDecision(
                outcome="carry",
                reason=None,
                changed_paths=("README.md",),
                overlap=(),
                patch_applies=True,
            ),
            now=datetime(2026, 12, 24, tzinfo=UTC),
        )
        after = conn.execute(select(t.request).where(t.request.c.id == seeded.request_id)).one()
        assert dict(after._mapping) == dict(before._mapping)
        assert conn.scalar(select(func.count()).select_from(t.event)) == count


def test_bugfix_base_carry_keeps_cancelled_tasks_cancelled(engine, make_project, seed_gate, owner):
    project = make_project("bugfix-base-change")
    seeded = seed_gate(project, workflow="bugfix", base_sha="a" * 40)
    with engine.begin() as conn:
        conn.execute(
            insert(t.approval).values(
                project_id=project,
                id="bugfix-plan-approval",
                request_id=seeded.request_id,
                gate_run_id=seeded.gate_run_id,
                gate="plan",
                target_id=seeded.request_id,
                revision=1,
                digest=seeded.digest,
                decision="approved",
                actor_id=owner,
                active=True,
            )
        )
        request = conn.execute(select(t.request).where(t.request.c.id == seeded.request_id)).one()
        steps = request_steps(conn, REGISTRY, request)
        final = len(steps) - len(REGISTRY.workflows["bugfix"].final.stages)
        conn.execute(
            update(t.request)
            .where(t.request.c.id == seeded.request_id)
            .values(status="pr_open", cursor=final)
        )
        skipped_run_id = "skipped-final-run"
        conn.execute(
            insert(t.stage_run).values(
                project_id=project,
                request_id=seeded.request_id,
                id=skipped_run_id,
                stage_id=steps[final].stage_id,
                step_index=final + 100,
                run_no=1,
                plan_version=1,
                reason="not_applicable",
                scope="request",
                revision=1,
                status="skipped",
            )
        )
        task_id = next(iter(seeded.task_ids.values()))
        conn.execute(update(t.task).where(t.task.c.id == task_id).values(status="cancelled"))
        assessed = conn.execute(select(t.request).where(t.request.c.id == seeded.request_id)).one()
        assert apply_base_change(
            conn,
            REGISTRY,
            seeded.request_id,
            from_base="a" * 40,
            to_base="b" * 40,
            assessed=assessed,
            plan_version=1,
            decision=BaseDecision(
                outcome="carry",
                reason=None,
                changed_paths=("README.md",),
                overlap=(),
                patch_applies=True,
            ),
            now=datetime(2026, 12, 24, tzinfo=UTC),
        )
        task = conn.execute(select(t.task).where(t.task.c.id == task_id)).one()
        skipped = conn.execute(select(t.stage_run).where(t.stage_run.c.id == skipped_run_id)).one()
    assert task.status == "cancelled"
    assert (skipped.status, skipped.reason) == ("skipped", "not_applicable")
