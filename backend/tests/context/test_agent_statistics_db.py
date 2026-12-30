"""Kiểm tra đề xuất thống kê trên PostgreSQL thật."""

from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy import insert, select, update

from aegisflow.context import agent_versions as av
from aegisflow.db import tables as t


def stage_for_role(bundle: Any, role: str) -> str:
    loaded = av.materialize(bundle)
    return next(key for key, value in loaded.registry.stages.items() if value.role == role)


def cheap_stage(bundle: Any) -> tuple[str, str]:
    loaded = av.materialize(bundle)
    assert loaded.registry.route_rules is not None
    role = next(role for role, rule in loaded.registry.route_rules.roles.items() if rule.tier == "cheap")
    return role, stage_for_role(bundle, role)


def seed_plan_risk(
    engine: Any, project: str, risk: str, *, stage: str | None = None, version: int = 1
) -> tuple[Any, str]:
    with engine.begin() as conn:
        run = conn.execute(select(t.stage_run).where(t.stage_run.c.project_id == project)).first()
        assert run is not None
        task = conn.execute(select(t.task).where(t.task.c.project_id == project)).first()
        assert task is not None
        plan = conn.execute(
            select(t.plan).where(t.plan.c.project_id == project, t.plan.c.version == version)
        ).first()
        assert plan is not None
        payload = dict(plan.payload)
        payload["tasks"] = [
            dict(item) | {"key": task.key, "risk": risk}
            for item in payload["tasks"]
            if item["key"] == task.key
        ]
        conn.execute(
            update(t.plan)
            .where(t.plan.c.project_id == project, t.plan.c.version == version)
            .values(payload=payload)
        )
        conn.execute(
            update(t.stage_run)
            .where(t.stage_run.c.id == run.id)
            .values(scope="task", stage_id=stage or run.stage_id, task_id=task.id, plan_version=version)
        )
    return run, task.id


def add_attempts(
    engine: Any,
    project: str,
    bundle: Any,
    run: Any,
    *,
    count: int,
    prefix: str,
    cli: str | None = None,
    passed: int = 0,
    version: str | None = None,
    ended_at: datetime | None = None,
    executor: str = "real",
    outcome: str = "failed",
) -> list[str]:
    request_id = run.request_id
    ended_at = ended_at or datetime.now(UTC) - timedelta(hours=1)
    ids = [f"{prefix}-{index}" for index in range(count)]
    with engine.begin() as conn:
        last_generation = (
            conn.scalar(
                select(t.attempt.c.generation)
                .where(t.attempt.c.project_id == project, t.attempt.c.stage_run_id == run.id)
                .order_by(t.attempt.c.generation.desc())
                .limit(1)
            )
            or 0
        )
        for index, identifier in enumerate(ids):
            conn.execute(
                insert(t.attempt).values(
                    project_id=project,
                    id=identifier,
                    stage_run_id=run.id,
                    request_id=request_id,
                    generation=last_generation + index + 1,
                    policy_epoch=1,
                    executor=executor,
                    outcome="passed" if index < passed else outcome,
                    ended_at=ended_at,
                    subject_version=version or bundle.version,
                    cli=cli,
                )
            )
    return ids


def pointer_row(bundle: Any, actor_id: str, revision: int = 1) -> dict[str, Any]:
    return {
        "scope": "global",
        "revision": revision,
        "subject_version": bundle.version,
        "subject": bundle.subject.model_dump(mode="json"),
        "action": "activate",
        "profile": "test",
        "reason": "test",
        "actor_id": actor_id,
        "command_key": f"pointer-{revision}",
    }
