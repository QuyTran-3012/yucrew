"""Chuẩn bị checkpoint dùng lại ngoài giao dịch giữ khóa."""

import logging
from hashlib import sha256
from pathlib import Path
from tempfile import TemporaryDirectory
from uuid import uuid4

from sqlalchemy import select

from aegisflow.api.artifacts import ArtifactScope, PreparedArtifact
from aegisflow.contracts.artifacts import Handoff
from aegisflow.contracts.base import Contract
from aegisflow.db import tables as t
from aegisflow.delivery.scope import TaskGrant, compare_trees
from aegisflow.execution.adapter import StageInput
from aegisflow.execution.stage_context import find_clone
from aegisflow.execution.task_source import load_task_source
from aegisflow.orchestration.outputs import file_name
from aegisflow.orchestration.repair import reuse_source

log = logging.getLogger(__name__)


class Reuse(Contract):
    request_revision: int
    run_revision: int
    grant_id: str
    source_ids: tuple[str, ...]
    previous_attempt_id: str
    attempt_id: str
    head_sha: str
    outputs: tuple[PreparedArtifact, ...]


def prepare_reuse(engine, store, registry, project_id, run_id, data_dir: Path) -> Reuse | None:
    try:
        return _prepare(engine, store, registry, project_id, run_id, data_dir)
    except Exception as error:
        # Dùng lại là tối ưu tùy chọn, lỗi quay về đường gọi model.
        log.warning("reuse_skipped %s", type(error).__name__)
        return None


def _prepare(engine, store, registry, project_id, run_id, data_dir):
    from aegisflow.orchestration.commit import prepare_outputs

    with engine.connect() as conn:
        run = conn.execute(
            select(t.stage_run).where(
                t.stage_run.c.project_id == project_id,
                t.stage_run.c.id == run_id,
                t.stage_run.c.status == "queued",
            )
        ).first()
        if run is None or conn.scalar(
            select(t.attempt.c.id)
            .where(t.attempt.c.project_id == project_id, t.attempt.c.stage_run_id == run_id)
            .limit(1)
        ):
            return None
        request = conn.execute(
            select(t.request).where(t.request.c.project_id == project_id, t.request.c.id == run.request_id)
        ).one()
        source = reuse_source(conn, request, run, registry)
        if source is None:
            return None
        grant, plan, key, diff, handoff = source
        clone = find_clone(conn, project_id, request.id, data_dir)
        if clone is None:
            return None
    task = next(task for task in plan.tasks if task.key == key)
    attempt_id = uuid4().hex
    data = StageInput(
        project_id=project_id,
        request_id=request.id,
        request_key=request.key,
        title=request.title,
        description=request.description,
        workflow=request.workflow,
        touches_ui=request.touches_ui,
        touches_backend=request.touches_backend,
        stage_id=run.stage_id,
        task_key=key,
        run_id=run_id,
        attempt_id=attempt_id,
        generation=1,
        policy_epoch=request.policy_epoch,
        plan_version=run.plan_version,
        base_sha=request.base_sha,
        head_sha=request.head_sha,
        snapshot_id=f"{request.id}-simulated",
        artifacts={},
    )
    contents = {}
    for row in (diff, handoff):
        with store.open(row.blob_sha256) as handle:
            content = handle.read()
        if sha256(content).hexdigest() != row.sha256 or row.sha256 != row.blob_sha256:
            return None
        contents[row.kind] = content
    source_tree = load_task_source(engine, store, clone=clone, stage_input=data)
    if source_tree is None or source_tree.seed_dropped or source_tree.seed != contents["diff"]:
        return None
    scope = compare_trees(
        clone,
        source_tree.start_sha,
        source_tree.work_sha,
        (TaskGrant(key=key, allowed_files=task.allowed_files),),
    )
    parsed = Handoff.model_validate_json(contents["handoff"])
    if (
        scope.outside
        or scope.forbidden
        or not scope.changes
        or parsed.task_key != key
        or set(parsed.changed_files) != {item.path for item in scope.changes}
    ):
        return None
    with TemporaryDirectory(prefix="aegisflow-reuse-") as directory:
        output = Path(directory)
        for kind, content in contents.items():
            (output / file_name(kind)).write_bytes(content)
        artifact_scope = ArtifactScope(
            output_dir=output,
            project_id=project_id,
            request_id=request.id,
            stage_run_id=run_id,
            attempt_id=attempt_id,
            task_id=run.task_id,
            kind="diff",
            base_sha=request.base_sha,
            head_sha=source_tree.work_sha,
            snapshot_id=data.snapshot_id,
        )
        prepared = prepare_outputs(
            store, artifact_scope, registry.stages[run.stage_id], request.workflow, output
        )
    from aegisflow.execution.current_state import check_outputs as check_current_state
    from aegisflow.execution.packages import check_outputs

    prepared = check_current_state(engine, store, data, prepared, data_dir)
    prepared = check_outputs(
        engine, store, data, prepared, data_dir, plan=plan, clone=clone, start_sha=source_tree.start_sha
    )
    return Reuse(
        request_revision=request.revision,
        run_revision=run.revision,
        grant_id=grant.id,
        source_ids=(diff.id, handoff.id),
        previous_attempt_id=diff.attempt_id,
        attempt_id=attempt_id,
        head_sha=source_tree.work_sha,
        outputs=prepared,
    )


def matches(conn, request, run, registry, reuse: Reuse, *, claiming: bool = False) -> bool:
    if claiming and (request.revision != reuse.request_revision or run.revision != reuse.run_revision):
        return False
    source = reuse_source(conn, request, run, registry)
    return (
        source is not None
        and source[0].id == reuse.grant_id
        and (source[3].id, source[4].id) == reuse.source_ids
    )
