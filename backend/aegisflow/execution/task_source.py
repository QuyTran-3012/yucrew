"""Dựng mã đầu vào của task từ checkpoint đã nhận."""

import logging
from contextlib import nullcontext
from hashlib import sha256
from pathlib import Path

from pydantic import ValidationError
from sqlalchemy import and_, or_, select
from sqlalchemy.engine import Engine

from aegisflow.api.blobs import BlobStore
from aegisflow.contracts.artifacts import UNFINISHED_DIFF, ArtifactError, Plan
from aegisflow.contracts.base import Contract, FrozenMap
from aegisflow.db import tables as t
from aegisflow.delivery.candidate import Candidate, Checkpoint, DeliveryRejected, assemble
from aegisflow.delivery.checkpoints import accepted_diffs, task_start
from aegisflow.delivery.git import GitFailed, apply_patch, commit_tree, keep, run_git
from aegisflow.delivery.scope import TaskGrant, compare_trees
from aegisflow.execution.adapter import StageInput
from aegisflow.execution.current_state import load as load_ceiling
from aegisflow.execution.current_state import tree_check as current_state_check
from aegisflow.manager.plan_approval import Derivation, approved_plan, inherited_versions

log = logging.getLogger(__name__)


def _graph_enabled(engine: Engine, project: str) -> bool:
    with engine.connect() as conn:
        return bool(
            conn.scalar(
                select(t.repository_binding.c.code_map).where(
                    t.repository_binding.c.project_id == project,
                    t.repository_binding.c.archived_at.is_(None),
                )
            )
        )


def queue_task_graph(engine: Engine, stage_input: StageInput, commit: str, clone: Path) -> None:
    from aegisflow.orchestration.code_graph import graph_ref_access, queue

    try:
        if not _graph_enabled(engine, stage_input.project_id):
            return
        with graph_ref_access(clone):
            ref = f"refs/aegisflow/code-graphs/{commit}"
            tree = tree_sha(clone, commit)
            keep(clone, ref, commit)
            with engine.begin() as conn:
                repository = conn.scalar(
                    select(t.repository_binding.c.id).where(
                        t.repository_binding.c.project_id == stage_input.project_id,
                        t.repository_binding.c.archived_at.is_(None),
                    )
                )
                if repository is not None:
                    queue(
                        conn,
                        stage_input.project_id,
                        repository,
                        commit,
                        "task",
                        request_id=stage_input.request_id,
                        tree_sha=tree,
                    )
            with engine.connect() as conn:
                retained = conn.scalar(
                    select(t.code_graph.c.commit_sha).where(
                        t.code_graph.c.project_id == stage_input.project_id,
                        t.code_graph.c.repository_id == repository,
                        t.code_graph.c.commit_sha == commit,
                        t.code_graph.c.state.in_(("queued", "building", "ready")),
                    )
                )
            if retained is None:
                run_git(clone, "update-ref", "-d", ref, commit, timeout=2)
    except Exception:
        log.warning("graph_queue_failed")


class TaskSource(Contract):
    start_sha: str
    work_sha: str
    seed: bytes | None
    handoffs: FrozenMap[str, bytes]
    seed_dropped: bool


def tree_sha(clone: Path, sha: str) -> str:
    return run_git(clone, "rev-parse", "--verify", f"{sha}^{{tree}}").decode("ascii").strip()


def _snapshot(engine: Engine, stage_input: StageInput, *, conn=None):
    project, request, version = stage_input.project_id, stage_input.request_id, stage_input.plan_version
    with nullcontext(conn) if conn is not None else engine.begin() as conn:
        row = conn.execute(
            select(t.plan.c.payload, t.request.c.created_at)
            .join(
                t.request,
                and_(t.request.c.project_id == t.plan.c.project_id, t.request.c.id == t.plan.c.request_id),
            )
            .where(
                t.plan.c.project_id == project, t.plan.c.request_id == request, t.plan.c.version == version
            )
        ).first()
        if row is None:
            raise DeliveryRejected("dependency_invalid")
        try:
            plan = Plan.model_validate(row.payload)
        except ValidationError:
            raise DeliveryRejected("dependency_invalid") from None
        versions = inherited_versions(conn, project, request, version)
        diffs = accepted_diffs(conn, project, request, version, versions=versions)
        rows = conn.execute(
            select(
                t.task.c.key,
                t.artifact.c.id,
                t.stage_run.c.id.label("run_id"),
                t.artifact.c.kind,
                t.artifact.c.blob_sha256,
                t.artifact.c.sha256,
                t.stage_run.c.reason,
            )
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
                t.task.c.project_id == project,
                t.task.c.request_id == request,
                t.stage_run.c.plan_version.in_(versions),
                t.task.c.key.in_(tuple(task.key for task in plan.tasks)),
                t.stage_run.c.status == "succeeded",
                t.artifact.c.kind.in_(("diff", "patch", "handoff")),
            )
            .order_by(t.artifact.c.created_at, t.artifact.c.revision, t.artifact.c.id)
        ).all()
        at = row.created_at
    return plan, diffs, rows, at


def _loader(store, rows, diffs):
    selected = {item.artifact_id for item in diffs.values()}
    digests = {}
    for item in rows:
        if item.id in selected:
            digests.setdefault(item.blob_sha256, set()).add(item.sha256)

    def load(digest: str) -> bytes:
        with store.open(digest) as handle:
            data = handle.read()
        if sha256(data).hexdigest() != digest or digests.get(digest) != {digest}:
            raise ArtifactError("artifact_corrupt")
        return data

    return load, digests


def queue_dependent_graphs(
    engine: Engine, store: BlobStore, clone: Path, stage_input: StageInput, snapshot
) -> None:
    try:
        if not _graph_enabled(engine, stage_input.project_id):
            return
        plan, diffs, rows, at = snapshot
        load, _ = _loader(store, rows, diffs)
        for task in plan.tasks:
            if stage_input.task_key not in task.depends_on:
                continue
            try:
                start = task_start(
                    clone,
                    base_sha=stage_input.base_sha,
                    plan=plan,
                    task_key=task.key,
                    diffs=diffs,
                    load=load,
                    keep_as=stage_input.request_id,
                    at=at,
                ).start_sha
            except DeliveryRejected as error:
                if error.code == "checkpoint_missing":
                    continue
                raise
            if start != stage_input.base_sha:
                queue_task_graph(engine, stage_input, start, clone)
    except Exception:
        log.warning("graph_queue_failed")


def queue_snapshot_task_graphs(
    engine: Engine, store: BlobStore, clone: Path, stage_input: StageInput, snapshot
) -> None:
    try:
        if not _graph_enabled(engine, stage_input.project_id):
            return
        plan, diffs, rows, at = snapshot
        load, _ = _loader(store, rows, diffs)
        for task in plan.tasks:
            if task.key not in diffs:
                continue
            try:
                start = task_start(
                    clone,
                    base_sha=stage_input.base_sha,
                    plan=plan,
                    task_key=task.key,
                    diffs=diffs,
                    load=load,
                    keep_as=stage_input.request_id,
                    at=at,
                ).start_sha
                tree = apply_patch(clone, start, load(diffs[task.key].blob_sha256))
                work = commit_tree(clone, tree, start, message="AegisFlow task work", at=at)
            except DeliveryRejected as error:
                if error.code == "checkpoint_missing":
                    continue
                raise
            if start != stage_input.base_sha:
                queue_task_graph(engine, stage_input, start, clone)
            queue_task_graph(engine, stage_input, work, clone)
    except Exception:
        log.warning("graph_queue_failed")


def _split_seed(engine, stage_input):
    with engine.connect() as conn:
        case = conn.execute(
            select(t.manager_case).where(
                t.manager_case.c.project_id == stage_input.project_id,
                t.manager_case.c.request_id == stage_input.request_id,
                t.manager_case.c.action == "split_tasks",
            )
        ).first()
        if case is None:
            return None
        accepted = approved_plan(
            conn, stage_input.project_id, stage_input.request_id, version=stage_input.plan_version
        )
        if accepted is None or accepted.plan.derived_from is None:
            return None
        proof = Derivation.model_validate(accepted.plan.derived_from)
        cases = tuple(
            link.case_id
            for link in proof.chain
            if stage_input.task_key
            == f"TASK-{1 + max(int(state.key.removeprefix('TASK-')) for state in link.task_states.tasks)}"
        )
        if not cases:
            return None
        return conn.execute(
            select(t.artifact)
            .join(
                t.manager_case,
                (t.manager_case.c.project_id == t.artifact.c.project_id)
                & (t.manager_case.c.request_id == t.artifact.c.request_id)
                & (t.manager_case.c.task_id == t.artifact.c.task_id),
            )
            .join(
                t.stage_run,
                (t.stage_run.c.project_id == t.artifact.c.project_id)
                & (t.stage_run.c.id == t.artifact.c.stage_run_id),
            )
            .where(
                t.manager_case.c.project_id == stage_input.project_id,
                t.manager_case.c.request_id == stage_input.request_id,
                t.manager_case.c.id.in_(cases),
                t.manager_case.c.action == "split_tasks",
                or_(
                    and_(
                        t.artifact.c.kind == UNFINISHED_DIFF,
                        t.artifact.c.stage_run_id == t.manager_case.c.stage_run_id,
                        t.artifact.c.attempt_id == t.manager_case.c.attempt_id,
                    ),
                    and_(t.artifact.c.kind.in_(("diff", "patch")), t.stage_run.c.status == "succeeded"),
                ),
                t.stage_run.c.plan_version.in_(
                    inherited_versions(
                        conn, stage_input.project_id, stage_input.request_id, stage_input.plan_version
                    )
                ),
                t.artifact.c.base_sha == stage_input.base_sha,
            )
            .order_by(
                (t.artifact.c.kind == UNFINISHED_DIFF).desc(),
                t.artifact.c.created_at.desc(),
                t.artifact.c.id.desc(),
            )
            .limit(1)
        ).first()


def load_task_source(
    engine: Engine,
    store: BlobStore,
    *,
    clone: Path,
    stage_input: StageInput,
    snapshot=None,
    standalone: bool = False,
) -> TaskSource | None:
    key = stage_input.task_key
    if key is None:
        return None
    request = stage_input.request_id
    plan, diffs, rows, at = snapshot if snapshot is not None else _snapshot(engine, stage_input)
    task = next((item for item in plan.tasks if item.key == key), None)
    if task is None:
        raise DeliveryRejected("dependency_invalid")
    load, digests = _loader(store, rows, diffs)
    own = None
    handoff_rows = {}
    for item in rows:
        if item.key == key and item.run_id != stage_input.run_id and item.kind in ("diff", "patch"):
            own = item
        if item.key in task.depends_on and item.kind == "handoff" and item.reason != "superseded":
            handoff_rows[item.key] = item
    for dep in () if standalone else task.depends_on:
        if dep not in handoff_rows:
            raise DeliveryRejected("checkpoint_missing", (dep,))

    split_seed = False
    if own is None and not standalone:
        own = _split_seed(engine, stage_input)
        split_seed = own is not None

    for item in (*handoff_rows.values(), *((own,) if own is not None else ())):
        digests.setdefault(item.blob_sha256, set()).add(item.sha256)

    handoffs = {dep: load(handoff_rows[dep].blob_sha256) for dep in (() if standalone else task.depends_on)}
    check = current_state_check(
        clone, stage_input.base_sha, load_ceiling(engine, stage_input.project_id, request)
    )
    start = (
        stage_input.base_sha
        if standalone
        else task_start(
            clone,
            base_sha=stage_input.base_sha,
            plan=plan,
            task_key=key,
            diffs=diffs,
            load=load,
            keep_as=request,
            at=at,
            check_tree=check,
        ).start_sha
    )
    if check is not None:
        check(tree_sha(clone, start))
    seed = load(own.blob_sha256) if own is not None else None
    work = start
    dropped = False
    if seed is not None:
        try:
            tree = apply_patch(clone, start, seed)
        except GitFailed as exc:
            if exc.code != "patch_conflict":
                raise
            seed, dropped = None, True
        else:
            report = (
                compare_trees(clone, start, tree, (TaskGrant(key=key, allowed_files=task.allowed_files),))
                if split_seed
                else None
            )
            if report is not None and (report.outside or report.forbidden):
                seed, dropped = None, True
            else:
                if check is not None:
                    check(tree)
                work = commit_tree(clone, tree, start, message="AegisFlow task work", at=at)
                keep(clone, f"refs/aegisflow/{request}/{key}/work", work)
    return TaskSource(start_sha=start, work_sha=work, seed=seed, handoffs=handoffs, seed_dropped=dropped)


def load_candidate(
    engine: Engine, store: BlobStore, *, clone: Path, stage_input: StageInput, snapshot=None
) -> Candidate:
    plan, diffs, rows, at = snapshot if snapshot is not None else _snapshot(engine, stage_input)
    required = tuple(task.key for task in plan.tasks)
    if set(required) != set(diffs) or len(set(required)) != len(required):
        raise DeliveryRejected("checkpoint_missing")
    load, _ = _loader(store, rows, diffs)
    checkpoints = tuple(
        Checkpoint(
            task_key=task.key,
            depends_on=task.depends_on,
            allowed_files=task.allowed_files,
            patch=load(diffs[task.key].blob_sha256),
            patch_sha256=diffs[task.key].blob_sha256,
        )
        for task in plan.tasks
    )
    title = " ".join(stage_input.title.splitlines())
    from aegisflow.execution.packages import enforced, pinned_stacks, tree_check

    check = (
        tree_check(
            clone,
            stage_input.base_sha,
            plan,
            pinned_stacks(engine, stage_input.project_id, stage_input.request_id),
        )
        if enforced(plan)
        else None
    )
    ceiling_check = current_state_check(
        clone, stage_input.base_sha, load_ceiling(engine, stage_input.project_id, stage_input.request_id)
    )

    def check_result(tree: str) -> None:
        if ceiling_check is not None:
            ceiling_check(tree)
        if check is not None:
            check(tree)

    candidate = assemble(
        clone,
        stage_input.base_sha,
        checkpoints,
        required,
        message=f"{stage_input.request_key}: {title}",
        at=at,
        check_tree=check_result,
    )
    keep(clone, f"refs/aegisflow/{stage_input.request_id}/candidate", candidate.head_sha)
    return candidate
