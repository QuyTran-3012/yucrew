"""Giao diện cho CLI được chứng nhận."""

from collections.abc import Mapping
from pathlib import Path
from typing import TYPE_CHECKING, Literal, Protocol

from aegisflow.runtime.refusal import Refusal
from aegisflow.usage.parser import RunUsage

if TYPE_CHECKING:
    from aegisflow.runtime.controller import CliSession


class CliDriver(Protocol):
    cli: str
    model_hosts: tuple[str, ...]
    # Cách supervisor kiểm danh sách công cụ lúc chạy; được ghi vào session.json.
    tool_check: Literal["claude_init", "none"]

    def hosts(self, credential: Literal["api_key", "chatgpt", "claude_login"]) -> tuple[str, ...]: ...
    def api_paths(self, prefix: str) -> tuple[tuple[str, str], ...]: ...
    def session_config(self, session: "CliSession") -> dict: ...
    def files(self, session: "CliSession", broker_token: str) -> Mapping[str, dict]: ...
    def refusal(self, stdout: bytes) -> Refusal | None: ...
    def adapter_version(self, version: str) -> str: ...
    def usage(self, adapter_version: str, stdout: str, home: Path) -> RunUsage: ...


def driver_for(cli: str) -> CliDriver:
    if cli == "claude":
        from aegisflow.runtime.claude_driver import ClaudeDriver

        return ClaudeDriver()
    if cli == "codex":
        from aegisflow.runtime.codex_driver import CodexDriver

        return CodexDriver()
    raise ValueError("unknown_cli")
