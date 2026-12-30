"""Hợp đồng trang hệ thống."""

from datetime import datetime
from typing import Literal

from pydantic import ConfigDict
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
    tools: tuple[SystemTool, ...]
    revision: int
    etag: str


class SystemCommandRequest(SystemContract):
    mode: Literal["wait", "now"]


class SystemCommandReceipt(SystemContract):
    command_id: str


class SystemCommandStatus(SystemContract):
    state: Literal["waiting", "running", "done", "failed", "expired"]
    code: str | None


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
