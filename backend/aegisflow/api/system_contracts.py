"""Hợp đồng trang hệ thống."""

from datetime import datetime
from typing import Literal

from pydantic import ConfigDict, Field
from pydantic.alias_generators import to_camel

from aegisflow.contracts.base import Contract
from aegisflow.ops.services import ServiceId


class SystemContract(Contract):
    model_config = ConfigDict(alias_generator=to_camel, populate_by_name=True)


class SystemLastExit(SystemContract):
    at: datetime
    code: int | None


class SystemPending(SystemContract):
    id: str
    action: Literal["restart", "stop", "start"]
    state: Literal["waiting", "running"]
    waits_for: int


class SystemService(SystemContract):
    id: ServiceId
    state: Literal["running", "starting", "stopping", "stopped", "failed", "missing"]
    since: datetime | None
    restarts: int | None
    image: str | None
    version: str | None
    cpu_percent: float | None
    memory_bytes: int | None
    last_exit: SystemLastExit | None
    actions: tuple[Literal["logs", "restart", "stop", "start"], ...]
    pending: SystemPending | None


class AgentBox(SystemContract):
    run_id: str
    request_id: str
    request_key: str
    project_id: str
    stage_id: str
    task_key: str | None
    account_label: str | None
    model: str | None
    since: datetime


class SystemInstall(SystemContract):
    kind: Literal["compose", "host"]
    can_manage: bool


class SystemStorage(SystemContract):
    images_bytes: int | None
    data_bytes: int | None
    cleanable_bytes: int | None
    free_bytes: int | None = None
    backup_estimate_bytes: int | None = None


class SystemRestoreReview(SystemContract):
    requests_with_open_pull_requests: int
    requests_with_unfinished_github_operations: int


class SystemBackup(SystemContract):
    name: str
    created_at: datetime | None
    size_bytes: int | None
    schema_revision: str | None
    product_version: str | None
    result: Literal["ok", "failed", "unchecked"]
    checked_at: datetime | None
    reason: str | None


class SystemTool(SystemContract):
    id: Literal["codex", "claude", "gitleaks", "semgrep", "browser"]
    version: str | None
    state: Literal["ready", "missing", "outdated"]


class SystemView(SystemContract):
    checked_at: datetime | None
    stale: bool
    install: SystemInstall
    services: tuple[SystemService, ...]
    boxes: tuple[AgentBox, ...]
    box_limit: int
    storage: SystemStorage | None
    backups: tuple[SystemBackup, ...]
    paused: bool
    pause_reason: str | None
    restored_at: datetime | None
    restore_review: SystemRestoreReview
    tools: tuple[SystemTool, ...]
    revision: int
    etag: str


class SystemCommandRequest(SystemContract):
    mode: Literal["wait", "now"]


class SystemCertifyRequest(SystemContract):
    cli: Literal["claude", "codex"]


class SystemCommandReceipt(SystemContract):
    command_id: str


class SystemCommandStatus(SystemContract):
    state: Literal["waiting", "running", "done", "failed", "expired"]
    code: str | None
    progress: "SystemCommandProgress | None"
    report: dict[str, object] | None


class SystemCommandProgress(SystemContract):
    done: int
    total: int


class SystemLogLine(SystemContract):
    at: datetime | None
    stream: Literal["stdout", "stderr"]
    text: str


class SystemLogs(SystemContract):
    lines: tuple[SystemLogLine, ...]
    cut: bool


class SystemCleanupItem(SystemContract):
    id: str
    kind: Literal["container", "image", "network"]
    name: str
    bytes: int | None
    created_at: datetime | None


class SystemCleanupList(SystemContract):
    digest: str
    items: tuple[SystemCleanupItem, ...]


class SystemCleanupRequest(SystemContract):
    digest: str
    ids: tuple[str, ...]


class SystemResumeRequest(SystemContract):
    data_checked: bool = Field(strict=True)
    github_checked: bool = Field(strict=True)
    accounts_checked: bool = Field(strict=True)


class SystemResumeReceipt(SystemContract):
    resumed: bool
