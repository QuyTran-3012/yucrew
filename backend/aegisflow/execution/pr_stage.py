"""Mở PR nháp từ bằng chứng đã nhận."""

from collections.abc import Callable
from pathlib import Path

from sqlalchemy import Engine, Row, func, select, update

from aegisflow.api.blobs import BlobStore
from aegisflow.contracts.artifacts import (
    Acceptance,
    ArtifactError,
    Evidence,
    PullRequestRef,
    Security,
    Verify,
)
from aegisflow.contracts.base import canonical_json
from aegisflow.contracts.entities import ErrorKind
from aegisflow.db import tables as t
from aegisflow.delivery.candidate import DeliveryRejected
from aegisflow.delivery.credentials import CredentialRejected, credential_ref, token_file
from aegisflow.delivery.draft_pr import (
    BaseMoved,
    DeliveryStopped,
    DeliveryUnknown,
    DraftIntent,
    ensure_draft,
)
from aegisflow.delivery.git import GitFailed, run_git
from aegisflow.delivery.github_api import GitHubClient
from aegisflow.delivery.pr_text import pull_text
from aegisflow.delivery.transport import Remote, Transport
from aegisflow.execution.adapter import AdapterStopped, StageInput, StageResult
from aegisflow.execution.stage_context import lease_of
from aegisflow.execution.task_source import load_candidate
from aegisflow.orchestration.claim import fence
from aegisflow.orchestration.commit import BASE_MOVED
from aegisflow.orchestration.outputs import file_name
from aegisflow.quality.artifact_rows import artifact_rows


def delivery_error_kind(error: DeliveryStopped | DeliveryUnknown) -> ErrorKind:
    return {
        "stale_revision": ErrorKind.STALE_REVISION,
        BASE_MOVED: ErrorKind.STALE_REVISION,
        "auth_failed": ErrorKind.AUTH,
        "repository_busy": ErrorKind.TIMEOUT,
        "rate_limited": ErrorKind.TIMEOUT,
    }.get(error.code, ErrorKind.RECONCILIATION_REQUIRED)


def _store_tip(engine: Engine, binding: Row, tip: str) -> bool:
    """Ghi đầu nhánh vừa thấy, chỉ khi repository vẫn đúng lần gắn đã đọc."""
    table = t.repository_binding
    with engine.begin() as conn:
        updated = conn.execute(
            update(table)
            .where(
                table.c.project_id == binding.project_id,
                table.c.id == binding.id,
                table.c.epoch == binding.epoch,
                table.c.status == "ready",
                table.c.archived_at.is_(None),
            )
            .values(remote_sha=tip, remote_fetched_at=func.clock_timestamp())
        )
        if updated.rowcount == 1 and tip != binding.remote_sha:
            from aegisflow.orchestration.code_graph import queue

            queue(conn, binding.project_id, binding.id, tip, "base_moved")
    return updated.rowcount == 1


def run_open_pr(
    engine: Engine,
    *,
    data_dir: Path,
    clone: Path,
    stage_input: StageInput,
    output_dir: Path,
    transport_for: Callable[[Path], Transport],
    github_for: Callable[[Path], GitHubClient],
    stop: Callable[[], bool],
) -> StageResult:
    with engine.connect() as conn:
        binding = conn.execute(
            select(t.repository_binding).where(
                t.repository_binding.c.project_id == stage_input.project_id,
                t.repository_binding.c.archived_at.is_(None),
            )
        ).first()
        request = conn.execute(
            select(t.request).where(
                t.request.c.project_id == stage_input.project_id,
                t.request.c.id == stage_input.request_id,
            )
        ).first()
        if (
            binding is None
            or request is None
            or binding.status != "ready"
            or binding.github_repo_id is None
            or not binding.permissions.get("can_push")
            or not binding.permissions.get("can_open_pr")
        ):
            return StageResult(model_called=False, error_kind=ErrorKind.AUTH)
        rows = list(artifact_rows(conn, request, ("acceptance", "verify", "security")))
    try:
        evidence = Evidence.model_validate_json(stage_input.artifacts["evidence"].content)
        security_row = next(row for row in rows if row.kind == "security" and row.id == evidence.security_id)
        security = Security.model_validate(security_row.content)
        verify_row = next(row for row in rows if row.kind == "verify" and row.id == evidence.verify_id)
        acceptance_row = next(row for row in reversed(rows) if row.kind == "acceptance")
        verify = Verify.model_validate(verify_row.content)
        acceptance = Acceptance.model_validate(acceptance_row.content)
    except (KeyError, ValueError, StopIteration):
        return StageResult(model_called=False, error_kind=ErrorKind.ARTIFACT_INVALID)
    if (
        stage_input.head_sha is None
        or evidence.head_sha != stage_input.head_sha
        or verify.head_sha != stage_input.head_sha
        or evidence.base_sha != stage_input.base_sha
        or request.head_sha != stage_input.head_sha
    ):
        return StageResult(model_called=False, error_kind=ErrorKind.STALE_REVISION)
    try:
        candidate = load_candidate(engine, BlobStore(data_dir), clone=clone, stage_input=stage_input)
        if candidate.head_sha != stage_input.head_sha:
            return StageResult(model_called=False, error_kind=ErrorKind.STALE_REVISION)
    except (ArtifactError, DeliveryRejected, GitFailed):
        return StageResult(model_called=False, error_kind=ErrorKind.STALE_REVISION)
    try:
        parents = (
            run_git(clone, "rev-list", "--parents", "-n", "1", stage_input.head_sha, "--")
            .decode("ascii")
            .split()
        )
        if parents != [stage_input.head_sha, stage_input.base_sha]:
            return StageResult(model_called=False, error_kind=ErrorKind.STALE_REVISION)
    except GitFailed:
        return StageResult(model_called=False, error_kind=ErrorKind.STALE_REVISION)
    if stop():
        raise AdapterStopped()
    try:
        token = token_file(data_dir, credential_ref(stage_input.project_id, binding.profile_ref))
        remote = Remote.from_identity(binding.identity)
        text = pull_text(
            request_key=request.key,
            title=request.title,
            acceptance=acceptance,
            evidence=evidence,
            verify=verify,
            security=security,
            base_sha=stage_input.base_sha,
            head_sha=stage_input.head_sha,
        )
        intent = DraftIntent(
            project_id=stage_input.project_id,
            request_id=stage_input.request_id,
            repository_id=binding.id,
            github_repo_id=binding.github_repo_id,
            owner=remote.owner,
            name=remote.name,
            branch="aegisflow/" + request.key,
            base_branch=binding.default_branch,
            base_sha=stage_input.base_sha,
            head_sha=stage_input.head_sha,
            title=text.title,
            body=text.body,
        )
        receipt = ensure_draft(
            engine,
            intent,
            repo=clone,
            transport=transport_for(token),
            github=github_for(token),
            allowed=lambda conn: not stop() and fence(conn, lease_of(stage_input)) is not None,
        )
        artifact = PullRequestRef(
            repo=remote.slug,
            branch=intent.branch,
            base_sha=intent.base_sha,
            head_sha=intent.head_sha,
            evidence_digest=stage_input.artifacts["evidence"].sha256,  # cửa PR so với hash của file
            url=receipt.url,
            number=receipt.number,
        )
        (output_dir / file_name("pr")).write_bytes(canonical_json(artifact.model_dump(mode="json")))
        return StageResult(model_called=False, head_sha=stage_input.head_sha)
    except CredentialRejected:
        return StageResult(model_called=False, error_kind=ErrorKind.AUTH)
    except BaseMoved as error:
        # Không ghi được thì không có gì để chờ: lượt dừng như mọi `stale_revision` khác.
        stored = _store_tip(engine, binding, error.tip)
        return StageResult(
            model_called=False,
            error_kind=delivery_error_kind(error),
            block_reason=error.code if stored else None,
        )
    except (DeliveryStopped, DeliveryUnknown) as error:
        return StageResult(model_called=False, error_kind=delivery_error_kind(error))
