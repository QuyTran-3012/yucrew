"""Chọn và dựng checkpoint cho từng task."""

from collections.abc import Callable, Mapping
from datetime import datetime
from hashlib import sha256
from pathlib import Path

from sqlalchemy import Connection, and_, select

from aegisflow.contracts.artifacts import Plan
from aegisflow.contracts.base import Contract
from aegisflow.db import tables as t
from aegisflow.delivery.candidate import Checkpoint, DeliveryRejected, assemble, dependency_order
from aegisflow.delivery.git import GitFailed, apply_patch, keep


class AcceptedDiff(Contract):
    artifact_id: str
    blob_sha256: str
    task_key: str


class TaskStart(Contract):
    start_sha: str


class TaskHead(Contract):
    start_sha: str
    head_sha: str


def accepted_diffs(
    conn: Connection,
    project_id: str,
    request_id: str,
    plan_version: int,
    *,
    versions: tuple[int, ...] | None = None,
) -> Mapping[str, AcceptedDiff]:
    rows = conn.execute(
        select(t.task.c.key, t.artifact.c.id, t.artifact.c.blob_sha256)
        .join(
            t.stage_run,
            and_(
                t.stage_run.c.project_id == t.task.c.project_id,
                t.stage_run.c.request_id == t.task.c.request_id,
                t.stage_run.c.task_id == t.task.c.id,
            ),
        )
        .join(
            t.artifact,
            and_(
                t.artifact.c.project_id == t.stage_run.c.project_id,
                t.artifact.c.request_id == t.stage_run.c.request_id,
                t.artifact.c.stage_run_id == t.stage_run.c.id,
                t.artifact.c.task_id == t.task.c.id,
            ),
        )
        .where(
            t.task.c.project_id == project_id,
            t.task.c.request_id == request_id,
            t.stage_run.c.plan_version.in_(versions if versions is not None else (plan_version,)),
            t.task.c.status != "cancelled",
            t.stage_run.c.status == "succeeded",
            t.stage_run.c.reason.is_distinct_from("superseded"),
            t.artifact.c.kind.in_(("diff", "patch")),
        )
        .order_by(t.artifact.c.created_at, t.artifact.c.revision, t.artifact.c.id)
    )
    return {
        row.key: AcceptedDiff(task_key=row.key, artifact_id=row.id, blob_sha256=row.blob_sha256)
        for row in rows
    }


def _build(
    repo: Path,
    *,
    base_sha: str,
    plan: Plan,
    task_key: str,
    diffs: Mapping[str, AcceptedDiff],
    load: Callable[[str], bytes],
    keep_as: str,
    at: datetime,
    name: str,
    check_tree: Callable[[str], None] | None = None,
) -> str:
    """Commit trên base gồm mọi task mà `task_key` phụ thuộc, thêm chính nó khi `name` là head."""
    tasks = {task.key: task for task in plan.tasks}
    if len(tasks) != len(plan.tasks) or task_key not in tasks:
        raise DeliveryRejected("dependency_invalid")
    order = dependency_order({key: task.depends_on for key, task in tasks.items()})
    wanted = {task_key}
    for key in reversed(order):
        if key in wanted:
            wanted.update(tasks[key].depends_on)
    if name == "start":
        wanted.remove(task_key)
    if missing := tuple(sorted(wanted - diffs.keys())):
        raise DeliveryRejected("checkpoint_missing", missing)
    checkpoints = tuple(
        Checkpoint(
            task_key=key,
            depends_on=tasks[key].depends_on,
            allowed_files=tasks[key].allowed_files,
            patch=load(diffs[key].blob_sha256),
            patch_sha256=diffs[key].blob_sha256,
        )
        for key in order
        if key in wanted
    )
    sha = base_sha
    if checkpoints:
        try:
            sha = assemble(
                repo,
                base_sha,
                checkpoints,
                tuple(item.task_key for item in checkpoints),
                message=f"AegisFlow {keep_as} {task_key} {name}",
                at=at,
                check_tree=check_tree,
            ).head_sha
        except GitFailed as error:
            if error.code == "patch_conflict":
                raise DeliveryRejected("patch_conflict") from None
            raise
    keep(repo, f"refs/aegisflow/{keep_as}/{task_key}/{name}", sha)
    return sha


def task_start(
    repo: Path,
    *,
    base_sha: str,
    plan: Plan,
    task_key: str,
    diffs: Mapping[str, AcceptedDiff],
    load: Callable[[str], bytes],
    keep_as: str,
    at: datetime,
    check_tree: Callable[[str], None] | None = None,
) -> TaskStart:
    return TaskStart(
        start_sha=_build(
            repo,
            base_sha=base_sha,
            plan=plan,
            task_key=task_key,
            diffs=diffs,
            load=load,
            keep_as=keep_as,
            at=at,
            name="start",
            check_tree=check_tree,
        )
    )


def task_head(
    repo: Path,
    *,
    base_sha: str,
    plan: Plan,
    task_key: str,
    diffs: Mapping[str, AcceptedDiff],
    load: Callable[[str], bytes],
    keep_as: str,
    at: datetime,
    own: bytes,
) -> TaskHead:
    start = task_start(
        repo, base_sha=base_sha, plan=plan, task_key=task_key, diffs=diffs, load=load, keep_as=keep_as, at=at
    ).start_sha
    digest = sha256(own).hexdigest()
    mine = AcceptedDiff(task_key=task_key, artifact_id=task_key, blob_sha256=digest)
    head = _build(
        repo,
        base_sha=base_sha,
        plan=plan,
        task_key=task_key,
        diffs={**diffs, task_key: mine},
        load=lambda value: own if value == digest else load(value),
        keep_as=keep_as,
        at=at,
        name="head",
    )
    return TaskHead(start_sha=start, head_sha=head)


def workspace_seed(repo: Path, *, start_sha: str, own: bytes | None) -> bytes | None:
    if own is not None:
        try:
            apply_patch(repo, start_sha, own)
        except GitFailed as exc:
            if exc.code == "patch_conflict":
                raise DeliveryRejected("patch_conflict") from None
            raise
    return own
