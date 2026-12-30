"""Giả lập kết quả Git không truy cập mạng."""

from collections.abc import Callable
from datetime import datetime
from hashlib import sha256

from sqlalchemy import Connection, Row, select

from aegisflow.api.repository_results import GitResult, complete_operation
from aegisflow.contracts.repositories import RepositoryPermissions
from aegisflow.db.tables import repository_binding, repository_profile


def fake_git(action: str, identity: str, default_branch: str) -> tuple[int, str]:
    digest = sha256(identity.encode()).hexdigest()
    return int(digest[:13], 16) + 1, digest[:40]


def handler(
    conn: Connection, item: Row, now: datetime, *, git: Callable[[str, str, str], tuple[int, str]] = fake_git
) -> None:
    row = conn.execute(
        select(
            repository_binding,
            repository_profile.c.can_read,
            repository_profile.c.can_push,
            repository_profile.c.can_open_pr,
        )
        .join(
            repository_profile,
            (repository_profile.c.project_id == repository_binding.c.project_id)
            & (repository_profile.c.ref == repository_binding.c.profile_ref),
        )
        .where(
            repository_binding.c.project_id == item.project_id,
            repository_binding.c.id == item.payload["repositoryId"],
        )
    ).one()
    github_id, sha = git(item.topic, row.identity, row.default_branch)
    permissions = RepositoryPermissions(
        can_read=row.can_read, can_push=row.can_push, can_open_pr=row.can_open_pr
    )
    result = GitResult(ok=True, github_repo_id=github_id, remote_sha=sha, permissions=permissions)
    complete_operation(conn, item.project_id, item.payload["operationId"], result, now=now, simulated=True)


def give_up(conn: Connection, item: Row, now: datetime) -> None:
    """Đóng operation của mục đã bỏ, để repository không kẹt ở trạng thái bận."""
    result = GitResult(ok=False, error_code="outbox_failed")
    complete_operation(conn, item.project_id, item.payload["operationId"], result, now=now, simulated=True)


TOPICS: tuple[str, ...] = ("repository.check_access", "repository.clone", "repository.sync")


def handlers():
    return dict.fromkeys(TOPICS, handler)


def give_up_handlers():
    return dict.fromkeys(TOPICS, give_up)
