"""Chọn đúng nguồn của cửa đang chờ và kiểm quyền lease preview."""

import hashlib
from datetime import datetime
from pathlib import Path
from typing import Literal

from sqlalchemy import Connection, Engine, exists, func, select

from aegisflow.api.blobs import BlobStore
from aegisflow.contracts.base import Contract
from aegisflow.db import tables as t
from aegisflow.design.errors import DesignRejected
from aegisflow.design.prototype import prototype_commit
from aegisflow.design.ui_config import load_ui
from aegisflow.execution.adapter import StageInput
from aegisflow.execution.task_source import load_candidate
from aegisflow.settings import Settings

ROOT = Path(__file__).resolve().parents[3]

OPEN = ("requested", "building", "ready")


class PreviewTarget(Contract):
    project_id: str
    request_id: str
    target: Literal["design", "candidate"]
    gate_run_id: str
    gate_revision: int
    request_revision: int
    commit_sha: str
    artifact_id: str
    source_digest: str
    mode: Literal["route", "storybook", "static_html"]


def preview_target(conn: Connection, project: str, request: str) -> PreviewTarget | str:
    """Không biết hoặc không còn cửa chờ thì từ chối."""
    current = conn.execute(
        select(t.request).where(
            t.request.c.project_id == project,
            t.request.c.id == request,
            t.request.c.status.in_(("waiting_approval", "pr_open")),
        )
    ).first()
    binding = conn.scalar(
        select(t.repository_binding.c.id).where(
            t.repository_binding.c.project_id == project,
            t.repository_binding.c.archived_at.is_(None),
            t.repository_binding.c.status == "ready",
        )
    )
    if current is None or binding is None:
        return "not_allowed"
    gates = conn.execute(
        select(t.gate)
        .join(
            t.stage_run,
            (t.stage_run.c.project_id == t.gate.c.project_id) & (t.stage_run.c.id == t.gate.c.gate_run_id),
        )
        .where(
            t.gate.c.project_id == project,
            t.gate.c.request_id == request,
            t.gate.c.kind.in_(("design", "pr")),
            t.gate.c.closed_at.is_(None),
            t.stage_run.c.status == "waiting_approval",
            t.stage_run.c.reason.is_distinct_from("superseded"),
            ~exists().where(
                t.approval.c.project_id == project, t.approval.c.gate_run_id == t.gate.c.gate_run_id
            ),
        )
    ).all()
    if len(gates) != 1:
        return "not_allowed"
    gate = gates[0]
    rows = conn.execute(
        select(t.artifact, t.stage_run.c.seq.label("run_seq"))
        .join(
            t.stage_run,
            (t.stage_run.c.project_id == t.artifact.c.project_id)
            & (t.stage_run.c.id == t.artifact.c.stage_run_id),
        )
        .where(
            t.artifact.c.project_id == project,
            t.artifact.c.request_id == request,
            t.artifact.c.kind.in_(("design_check", "browser_qa", "evidence", "prototype")),
            t.artifact.c.content.is_not(None),
            t.stage_run.c.status == "succeeded",
            t.stage_run.c.reason.is_distinct_from("superseded"),
        )
        .order_by(t.artifact.c.created_at, t.artifact.c.revision, t.artifact.c.id)
    ).all()
    latest = {row.kind: row for row in rows}
    check = latest.get("design_check" if gate.kind == "design" else "evidence")
    if check is None or check.sha256 != gate.digest:
        return "source_missing"
    if gate.kind == "pr":
        source_id = check.content.get("browser_qa_id")
        source = next((row for row in rows if row.kind == "browser_qa" and row.id == source_id), None)
        if source is None or source.head_sha != current.head_sha or check.head_sha != current.head_sha:
            return "source_missing"
    else:
        source = check
    if source.head_sha is None:
        return "source_missing"
    prototypes = [row for row in rows if row.kind == "prototype" and row.run_seq <= source.run_seq]
    prototype = prototypes[-1] if prototypes else None
    mode = prototype.content.get("mode") if prototype is not None else None
    if gate.kind == "pr":
        mode = "route"
    if mode not in ("route", "storybook", "static_html"):
        return "source_missing"
    return PreviewTarget(
        project_id=project,
        request_id=request,
        target="design" if gate.kind == "design" else "candidate",
        gate_run_id=gate.gate_run_id,
        gate_revision=gate.revision,
        request_revision=current.revision,
        commit_sha=source.head_sha,
        artifact_id=source.id,
        source_digest=source.sha256,
        mode=mode,
    )


def still_allowed(conn: Connection, preview, *, now: datetime | None = None) -> bool:
    """Cùng một phép chọn khi cấp và khi kiểm từng truy cập; không ghi database."""
    now = now or conn.scalar(select(func.clock_timestamp()))
    if preview.status not in OPEN or now >= preview.expires_at:
        return False
    current = preview_target(conn, preview.project_id, preview.request_id)
    return isinstance(current, PreviewTarget) and all(
        getattr(current, name) == getattr(preview, name) for name in PreviewTarget.model_fields
    )


def snapshot_source(conn: Connection, row):
    """Lấy metadata dựng lại; không đọc file hay chạy adapter trong giao dịch."""
    binding = conn.execute(
        select(t.repository_binding).where(
            t.repository_binding.c.project_id == row.project_id,
            t.repository_binding.c.archived_at.is_(None),
        )
    ).one()
    current = conn.execute(
        select(t.request).where(t.request.c.project_id == row.project_id, t.request.c.id == row.request_id)
    ).one()
    source = conn.execute(
        select(t.artifact, t.stage_run.c.plan_version, t.stage_run.c.seq.label("run_seq"))
        .join(
            t.stage_run,
            (t.stage_run.c.project_id == t.artifact.c.project_id)
            & (t.stage_run.c.id == t.artifact.c.stage_run_id),
        )
        .where(
            t.artifact.c.project_id == row.project_id,
            t.artifact.c.id == row.artifact_id,
            t.artifact.c.sha256 == row.source_digest,
        )
    ).one()
    prototypes = conn.execute(
        select(t.artifact)
        .join(
            t.stage_run,
            (t.stage_run.c.project_id == t.artifact.c.project_id)
            & (t.stage_run.c.id == t.artifact.c.stage_run_id),
        )
        .where(
            t.artifact.c.project_id == row.project_id,
            t.artifact.c.request_id == row.request_id,
            t.artifact.c.kind == "prototype",
            t.stage_run.c.seq <= source.run_seq,
            t.stage_run.c.reason.is_distinct_from("superseded"),
            t.stage_run.c.status == "succeeded",
        )
        .order_by(t.artifact.c.created_at.desc(), t.artifact.c.revision.desc(), t.artifact.c.id.desc())
        .limit(1)
    ).first()
    patch = None
    if row.target == "design" and prototypes is not None:
        patch = conn.execute(
            select(t.artifact)
            .where(
                t.artifact.c.project_id == row.project_id,
                t.artifact.c.request_id == row.request_id,
                t.artifact.c.kind == "patch",
                t.artifact.c.stage_run_id == prototypes.stage_run_id,
                t.artifact.c.sha256 == prototypes.content.get("patch_sha256"),
            )
            .order_by(t.artifact.c.created_at.desc())
            .limit(1)
        ).first()
    return binding, current, source, patch


def rebuild_source(engine: Engine, settings: Settings, row):
    """Dựng đúng commit đã kiểm, sau khi trả mọi khóa database."""
    with engine.connect() as conn:
        binding, current, source, patch = snapshot_source(conn, row)
    clone = (settings.data_dir / binding.clone_path).resolve()
    if not clone.is_relative_to((settings.data_dir / "clones").resolve()):
        raise DesignRejected("source_changed")
    config = load_ui(ROOT, binding.id)
    if config is None:
        raise DesignRejected("preview_disabled")
    if row.target == "design":
        if patch is None:
            raise DesignRejected("source_changed")
        with BlobStore(settings.data_dir).open(patch.blob_sha256) as handle:
            content = handle.read()
        if hashlib.sha256(content).hexdigest() != patch.sha256:
            raise DesignRejected("source_changed")
        sha, _ = prototype_commit(
            clone, source.base_sha, content, request_id=row.request_id, at=patch.created_at
        )
    else:
        stage_input = StageInput(
            project_id=row.project_id,
            request_id=row.request_id,
            plan_version=source.plan_version,
            base_sha=source.base_sha,
            title=current.title,
            request_key=current.key,
            description=current.description,
            workflow=current.workflow,
            touches_ui=current.touches_ui,
            touches_backend=current.touches_backend,
            stage_id=current.current_stage_id or source.stage_run_id,
            task_key=None,
            run_id=source.stage_run_id,
            attempt_id=source.attempt_id,
            generation=1,
            head_sha=source.head_sha,
            snapshot_id=source.snapshot_id,
            artifacts={},
        )
        sha = load_candidate(
            engine, BlobStore(settings.data_dir), clone=clone, stage_input=stage_input
        ).head_sha
    if sha != row.commit_sha:
        raise DesignRejected("source_changed")
    return clone, config, sha
