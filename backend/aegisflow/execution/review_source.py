"""Nguồn dữ liệu review của toàn bộ ứng viên."""

from pathlib import Path

from pydantic import Field
from sqlalchemy import select
from sqlalchemy.engine import Engine

from aegisflow.api.blobs import BlobStore
from aegisflow.contracts.artifacts import CriterionEvidence
from aegisflow.contracts.base import Contract, FrozenMap
from aegisflow.db import tables as t
from aegisflow.delivery.candidate import DeliveryRejected
from aegisflow.delivery.git import diff_trees
from aegisflow.execution.adapter import StageInput
from aegisflow.execution.task_source import _loader, _snapshot, load_candidate
from aegisflow.orchestration.commit import _acceptance, _latest_plan
from aegisflow.quality.artifact_rows import latest_artifacts, verify_record
from aegisflow.quality.criteria import build_matrix


class ReviewSource(Contract):
    head_sha: str
    diff: bytes = Field(repr=False)
    handoffs: FrozenMap[str, bytes] = Field(repr=False)
    criteria: tuple[CriterionEvidence, ...]
    changed_files: tuple[str, ...] = ()


def load_review_source(
    engine: Engine, store: BlobStore, *, clone: Path, stage_input: StageInput
) -> ReviewSource:
    with engine.begin() as conn:
        snapshot = _snapshot(engine, stage_input, conn=conn)
        plan, diffs, rows, _ = snapshot
        request = conn.execute(
            select(t.request).where(
                t.request.c.project_id == stage_input.project_id, t.request.c.id == stage_input.request_id
            )
        ).one()
        latest_plan = _latest_plan(conn, request)
        acceptance = _acceptance(conn, request)
        latest, tasks = latest_artifacts(conn, request, plan)
        handoff_rows = {}
        for row in rows:
            if row.kind == "handoff" and row.reason != "superseded":
                handoff_rows[row.key] = row
    candidate = load_candidate(engine, store, clone=clone, stage_input=stage_input, snapshot=snapshot)
    if candidate.head_sha != stage_input.head_sha or request.head_sha != stage_input.head_sha:
        raise DeliveryRejected("stale_candidate")
    if latest_plan is None or latest_plan.version != stage_input.plan_version:
        raise DeliveryRejected("stale_candidate")
    if any(task.key not in handoff_rows for task in plan.tasks):
        raise DeliveryRejected("handoff_missing")
    if "verify" not in latest:
        raise DeliveryRejected("verify_missing")
    criteria = build_matrix(
        plan,
        acceptance,
        head_sha=request.head_sha,
        final=verify_record(latest["verify"], request.head_sha),
        tasks=tasks,
    )
    load, digests = _loader(store, rows, diffs)
    for row in handoff_rows.values():
        digests.setdefault(row.blob_sha256, set()).add(row.sha256)
    return ReviewSource(
        head_sha=candidate.head_sha,
        diff=diff_trees(clone, stage_input.base_sha, candidate.head_sha),
        handoffs={task.key: load(handoff_rows[task.key].blob_sha256) for task in plan.tasks},
        criteria=criteria,
        changed_files=candidate.changed_files,
    )
