import re
from datetime import datetime
from enum import StrEnum
from typing import Self

from pydantic import field_validator, model_validator

from aegisflow.contracts.base import Contract, Counter, Flag, GitSha, Id, Revision


class RepositoryStatus(StrEnum):
    REGISTERED = "registered"
    CHECKING = "checking"
    PERMISSION_DENIED = "permission_denied"
    CLONING = "cloning"
    CLONE_FAILED = "clone_failed"
    READY = "ready"
    SYNCING = "syncing"
    SYNC_FAILED = "sync_failed"
    DISABLED = "disabled"
    ARCHIVED = "archived"


class RepositoryAction(StrEnum):
    CHECK_ACCESS = "check-access"
    CLONE = "clone"
    SYNC = "sync"
    DISABLE = "disable"
    ENABLE = "enable"
    ARCHIVE = "archive"


class OperationStatus(StrEnum):
    RUNNING = "running"
    SUCCEEDED = "succeeded"
    FAILED = "failed"
    UNKNOWN = "unknown"


class RepositoryPermissions(Contract):
    can_read: Flag | None = None
    can_push: Flag | None = None
    can_open_pr: Flag | None = None


class RepositoryBinding(Contract):
    repository_id: Id
    project_id: Id
    github_repo_id: Revision | None = None
    url: str
    default_branch: Id
    profile_ref: Id
    permissions: RepositoryPermissions
    permission_revision: Revision
    epoch: Counter
    revision: Revision
    status: RepositoryStatus
    remote_sha: GitSha | None = None
    checked_at: datetime | None = None
    check_source: Id | None = None
    error_code: Id | None = None

    @field_validator("url")
    @classmethod
    def validate_url(cls, value: str) -> str:
        # Callers must not log errors() with input included.
        match = re.fullmatch(
            r"(?:https://github\.com/|git@github\.com:|ssh://git@github\.com/)([A-Za-z0-9_.-]+)/([A-Za-z0-9_.-]+)",
            value,
            re.ASCII,
        )
        if not match:
            raise ValueError("invalid GitHub repository URL")
        owner, repo = match.groups()
        if repo.endswith(".git"):
            repo = repo[:-4]
            value = value[:-4]
        if owner in (".", "..") or repo in ("", ".", ".."):
            raise ValueError("invalid GitHub repository URL")
        return value

    @property
    def identity(self) -> str:
        return (
            self.url.replace("git@github.com:", "git@github.com/").rsplit("/", 2)[-2].lower()
            + "/"
            + self.url.rsplit("/", 1)[-1].lower()
        )

    @model_validator(mode="after")
    def validate_ready(self) -> Self:
        if self.status == RepositoryStatus.READY and (
            self.github_repo_id is None
            or self.remote_sha is None
            or self.checked_at is None
            or self.permissions.can_read is not True
        ):
            raise ValueError("ready repository requires verified identity and read access")
        return self


class RepositoryOperation(Contract):
    operation_id: Id
    repository_id: Id
    project_id: Id
    action: RepositoryAction
    status: OperationStatus
    epoch: Counter
    error_code: Id | None = None
    trace_id: Id | None = None
