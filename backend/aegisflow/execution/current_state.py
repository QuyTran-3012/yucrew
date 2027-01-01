"""Kiểm cây kết quả theo trần máy chủ, không lấy quyền từ kế hoạch AI."""

from __future__ import annotations

from collections.abc import Callable
from hashlib import sha256
from pathlib import Path
from typing import TYPE_CHECKING

from sqlalchemy import Engine, select

from aegisflow.context.source_tree import SourceTree
from aegisflow.contracts.artifacts import ArtifactError
from aegisflow.contracts.base import Contract, GitSha, canonical_json
from aegisflow.db import tables as t
from aegisflow.delivery.git import apply_patch, run_git
from aegisflow.execution.adapter import StageInput
from aegisflow.quality.current_state import (
    MAX_DOCUMENT_BYTES,
    CurrentStateError,
    GitTree,
    Targets,
    check_citations,
    check_variants,
    check_write_scope,
)

if TYPE_CHECKING:
    from aegisflow.api.artifacts import PreparedArtifact


class Ceiling(Contract):
    base_sha: GitSha
    targets: Targets


def load(engine: Engine, project: str, request: str) -> Ceiling | None:
    with engine.connect() as conn:
        value = conn.scalar(
            select(t.request.c.current_state_ceiling).where(
                t.request.c.project_id == project, t.request.c.id == request
            )
        )
    return Ceiling.model_validate(value) if value is not None else None


def check_digest(ceiling: Ceiling, item: PreparedArtifact) -> str:
    return sha256(
        canonical_json(
            {"ceiling": ceiling.model_dump(mode="json"), "artifact": item.ref.model_dump(mode="json")}
        )
    ).hexdigest()


def tree_check(clone: Path, base_sha: str, ceiling: Ceiling | None) -> Callable[[str], None] | None:
    if ceiling is None:
        return None
    previous = GitTree(repo=clone, commit=ceiling.base_sha)

    def check(revision: str) -> None:
        nonlocal previous
        try:
            if base_sha != ceiling.base_sha:
                raise CurrentStateError("citation_commit_mismatch")
            after = GitTree(repo=clone, commit=revision, kind="tree")
            check_write_scope(
                GitTree(repo=clone, commit=ceiling.base_sha),
                after,
                ceiling.targets,
            )
            # Cấm xóa cả tài liệu do checkpoint trước vừa tạo trong cùng yêu cầu.
            check_write_scope(previous, after, ceiling.targets)
            result = SourceTree(clone, revision, object_kind="tree")
            paths = {entry.path for entry in result.paths()}
            for path in ceiling.targets.write:
                if path in paths:
                    text = result.read(path, MAX_DOCUMENT_BYTES).decode("utf-8")
                    check_citations(text, clone, ceiling.base_sha)
                    check_variants(text)
            previous = after
        except CurrentStateError as error:
            raise ArtifactError(error.code) from None

    return check


def check_outputs(engine, store, data: StageInput, outputs, data_dir: Path):
    from aegisflow.execution.stage_context import find_clone
    from aegisflow.execution.task_source import load_task_source

    if not any(item.ref.kind == "diff" for item in outputs):
        return outputs
    ceiling = load(engine, data.project_id, data.request_id)
    if ceiling is None:
        return outputs
    with engine.connect() as conn:
        clone = find_clone(conn, data.project_id, data.request_id, data_dir)
    if clone is None:
        raise ArtifactError("repository_base_unreadable")
    source = load_task_source(engine, store, clone=clone, stage_input=data) if data.task_key else None
    start = source.start_sha if source else data.base_sha
    check = tree_check(clone, data.base_sha, ceiling)
    assert check is not None
    check(run_git(clone, "rev-parse", start + "^{tree}").decode("ascii").strip())
    checked = []
    for item in outputs:
        if item.ref.kind == "diff":
            check(apply_patch(clone, start, item.data))
            item = item.model_copy(update={"current_state_check_digest": check_digest(ceiling, item)})
        checked.append(item)
    return tuple(checked)
