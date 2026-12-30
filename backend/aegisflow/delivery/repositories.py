"""Thực hiện thao tác repository ngoài giao dịch."""

import logging
import os
import re
import shutil
import time
from collections.abc import Callable
from datetime import UTC, datetime
from functools import partial
from pathlib import Path

from sqlalchemy import Engine, exists, select, update

from aegisflow.api.repository_results import GitResult, complete_operation
from aegisflow.contracts.repositories import RepositoryPermissions
from aegisflow.db.tables import (
    outbox,
    repository_binding,
    repository_operation,
    repository_profile,
    request,
    service_state,
)
from aegisflow.delivery.credentials import CredentialRejected, credential_ref, token_file
from aegisflow.delivery.git import GitFailed, run_git
from aegisflow.delivery.github_api import GitHubClient, GitHubFailed
from aegisflow.delivery.locks import repository_lock
from aegisflow.delivery.transport import Remote, Transport, TransportFailed
from aegisflow.execution.fake_repositories import TOPICS

logger = logging.getLogger(__name__)


# Mạng rớt vài giây là chuyện thường; chờ đủ để lần sau có cơ hội.
_RETRY_WAITS = (1.0, 3.0)


class _Stopped(Exception):
    pass


def _wait_retry(delay: float, stop: Callable[[], bool]) -> bool:
    deadline = time.monotonic() + delay
    while not stop():
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            return True
        time.sleep(min(remaining, 0.025))
    return False


def _retry_read[T](read: Callable[[], T], stop: Callable[[], bool]) -> T:
    for attempt in range(3):
        if stop():
            raise _Stopped()
        try:
            return read()
        except (GitHubFailed, TransportFailed) as error:
            if error.code != "network_failed" or attempt == 2:
                raise
            if not _wait_retry(_RETRY_WAITS[attempt], stop):
                raise _Stopped() from None
    raise AssertionError("unreachable")


def _clone(
    data_dir: Path, repository_id: str, operation_id: str, transport: Transport, remote: Remote, branch: str
) -> str:
    if not all(re.fullmatch(r"[A-Za-z0-9_-]+", value) for value in (repository_id, operation_id)):
        raise GitFailed("clone_invalid")
    root = data_dir / "clones"
    if root.is_symlink() or (root.exists() and not root.is_dir()):
        raise GitFailed("clone_invalid")
    root.mkdir(mode=0o700, parents=True, exist_ok=True)
    final = root / repository_id
    temporary = root / (".tmp-" + operation_id)
    if final.is_symlink() or (final.exists() and not final.is_dir()):
        raise GitFailed("clone_invalid")
    if final.is_dir():
        return transport.fetch(final, remote, branch, f"refs/aegisflow/remote/{branch}")
    if temporary.is_symlink() or (temporary.exists() and not temporary.is_dir()):
        raise GitFailed("clone_invalid")
    if temporary.exists():
        shutil.rmtree(temporary)
    temporary.mkdir(mode=0o700)
    run_git(temporary, "init", "--bare", "-q")
    sha = transport.fetch(temporary, remote, branch, f"refs/aegisflow/remote/{branch}")
    try:
        os.rename(temporary, final)
    except OSError:
        if final.is_symlink() or not final.is_dir():
            raise
        shutil.rmtree(temporary)
        return transport.fetch(final, remote, branch, f"refs/aegisflow/remote/{branch}")
    return sha


def run_repository_operation(
    engine: Engine,
    *,
    data_dir: Path,
    transport_for: Callable[[Path], Transport],
    github_for: Callable[[Path], GitHubClient],
    now: datetime | None = None,
    stop: Callable[[], bool] = lambda: False,
) -> bool:
    paused_request = exists(
        select(1).where(
            request.c.project_id == outbox.c.project_id,
            request.c.id == outbox.c.payload["request_id"].astext,
            request.c.status.in_(("paused", "blocked")),
        )
    )
    paused_service = exists(select(1).where(service_state.c.paused.is_(True)))
    with engine.connect() as conn:
        items = conn.execute(
            select(outbox)
            .where(
                outbox.c.done_at.is_(None),
                outbox.c.failed_at.is_(None),
                outbox.c.topic.in_(TOPICS),
                ~paused_request,
                ~paused_service,
            )
            .order_by(outbox.c.id)
        ).all()
    for item in items:
        with repository_lock(engine, item.payload["repositoryId"]) as acquired:
            if not acquired:
                continue
            with engine.connect() as conn:
                if conn.scalar(select(outbox.c.done_at).where(outbox.c.id == item.id)) is not None:
                    continue
                row = conn.execute(
                    select(
                        repository_binding,
                        repository_operation.c.status.label("operation_status"),
                        repository_operation.c.epoch.label("operation_epoch"),
                        repository_profile.c.can_read,
                        repository_profile.c.can_push,
                        repository_profile.c.can_open_pr,
                    )
                    .join(
                        repository_operation,
                        (repository_operation.c.project_id == repository_binding.c.project_id)
                        & (repository_operation.c.repository_id == repository_binding.c.id),
                    )
                    .join(
                        repository_profile,
                        (repository_profile.c.project_id == repository_binding.c.project_id)
                        & (repository_profile.c.ref == repository_binding.c.profile_ref),
                    )
                    .where(
                        repository_binding.c.project_id == item.project_id,
                        repository_binding.c.id == item.payload["repositoryId"],
                        repository_operation.c.id == item.payload["operationId"],
                    )
                ).one()
            result = GitResult(ok=False)
            if row.operation_status == "running" and row.operation_epoch == row.epoch:
                try:
                    try:
                        token = token_file(data_dir, credential_ref(item.project_id, row.profile_ref))
                    except CredentialRejected:
                        raise GitFailed("credential_missing") from None
                    remote = Remote.from_identity(row.identity)
                    github = github_for(token)
                    info = _retry_read(partial(github.repository, remote, network_read=True), stop)
                    permissions = RepositoryPermissions(
                        can_read=bool(row.can_read and info.can_read),
                        can_push=bool(row.can_push and info.can_push),
                        can_open_pr=bool(row.can_open_pr and info.can_open_pr),
                    )
                    sha = None
                    if (row.github_repo_id is None or row.github_repo_id == info.id) and permissions.can_read:
                        if item.topic in ("repository.clone", "repository.sync"):
                            transport = transport_for(token)
                            sha = _retry_read(
                                partial(
                                    _clone,
                                    data_dir,
                                    row.id,
                                    item.payload["operationId"],
                                    transport,
                                    remote,
                                    info.default_branch,
                                ),
                                stop,
                            )
                    result = GitResult(
                        ok=True, github_repo_id=info.id, remote_sha=sha, permissions=permissions
                    )
                except _Stopped:
                    return False
                except (GitHubFailed, TransportFailed, CredentialRejected, GitFailed) as exc:
                    result = GitResult(ok=False, error_code=exc.code)
                except Exception as exc:
                    logger.error("repository operation failed: %s", type(exc).__name__)
                    result = GitResult(ok=False, error_code="operation_crashed")
            with engine.begin() as conn:
                pending = conn.execute(select(outbox).where(outbox.c.id == item.id).with_for_update()).one()
                if pending.done_at is None:
                    at = now or datetime.now(UTC)
                    complete_operation(conn, item.project_id, item.payload["operationId"], result, now=at)
                    conn.execute(update(outbox).where(outbox.c.id == item.id).values(done_at=at))
            return True
    return False


def reconciliation_lookup(engine: Engine, *, data_dir: Path, operation):
    """Đối soát theo binding còn hoạt động của đúng project."""
    from aegisflow.delivery.draft_pr import lookup_operation

    metadata = operation.receipt or {}
    repository_id = metadata.get("repository_id")
    if not isinstance(repository_id, str) or not re.fullmatch(r"[A-Za-z0-9_-]+", repository_id):
        return "unknown", operation.receipt
    with engine.connect() as conn:
        row = conn.execute(
            select(repository_binding).where(
                repository_binding.c.project_id == getattr(operation, "project_id", None),
                repository_binding.c.id == repository_id,
                repository_binding.c.archived_at.is_(None),
                repository_binding.c.status == "ready",
            )
        ).first()
    if row is None:
        return "unknown", operation.receipt
    try:
        token = token_file(data_dir, credential_ref(row.project_id, row.profile_ref))
        clone = data_dir / "clones" / repository_id
        return lookup_operation(
            operation,
            repo_for=lambda _: clone,
            transport_for=lambda _: Transport(token),
            github_for=lambda _: GitHubClient(token),
        )
    except CredentialRejected:
        return "unknown", operation.receipt
