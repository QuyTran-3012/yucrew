"""Cấu hình và phân tích riêng cho Claude CLI."""

import json
from pathlib import Path
from typing import TYPE_CHECKING, Literal
from urllib.parse import urlsplit

from aegisflow.runtime.refusal import Refusal, reset_time
from aegisflow.usage.parser import RunUsage, claude_usage

if TYPE_CHECKING:
    from aegisflow.runtime.controller import CliSession


class ClaudeDriver:
    cli = "claude"
    model_hosts: tuple[str, ...] = ("api.anthropic.com",)
    tool_check: Literal["claude_init", "none"] = "claude_init"

    def hosts(self, credential: Literal["api_key", "chatgpt", "claude_login"]) -> tuple[str, ...]:
        return (
            ("api.anthropic.com", "platform.claude.com") if credential == "claude_login" else self.model_hosts
        )

    def api_paths(self, prefix: str) -> tuple[tuple[str, str], ...]:
        version = "" if prefix.endswith("/v1") else "/v1"
        return (("POST", prefix + version + "/messages?beta=true"),)

    def session_config(self, session: "CliSession") -> dict:
        env = {
            "PATH": "/usr/local/bin:/usr/bin:/bin",
            "HOME": "/home/agent",
            "CLAUDE_CONFIG_DIR": "/home/agent/config",
            "CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC": "1",
            # Mặc định CLI thử lại 10 lần, giữ sandbox nhiều phút khi hết hạn mức.
            "CLAUDE_CODE_MAX_RETRIES": "3",
            "DISABLE_AUTOUPDATER": "1",
            "DISABLE_TELEMETRY": "1",
            "DISABLE_ERROR_REPORTING": "1",
            "ENABLE_TOOL_SEARCH": "false",
            "MCP_TIMEOUT": "30000",
            # Broker cho một lệnh chạy tối đa 600 giây; CLI phải chờ lâu hơn thế.
            "MCP_TOOL_TIMEOUT": "660000",
            "NO_PROXY": "127.0.0.1",
            "no_proxy": "127.0.0.1",
        }
        if session.credential == "claude_login":
            env["CLAUDE_SECURESTORAGE_CONFIG_DIR"] = "/login"
        if session.output_tokens is not None:
            env["CLAUDE_CODE_MAX_OUTPUT_TOKENS"] = str(session.output_tokens)
        for name in ("HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "http_proxy", "https_proxy", "all_proxy"):
            env[name] = session.proxy_url
        if session.relay_url is not None:
            env["ANTHROPIC_BASE_URL"] = session.relay_url
            host = urlsplit(session.relay_url).hostname
            if host:
                env["NO_PROXY"] += "," + host
                env["no_proxy"] = env["NO_PROXY"]
        argv = [
            "/opt/cli/cli",
            "-p",
            "--output-format",
            "stream-json",
            "--verbose",
            "--tools",
            "",
            "--strict-mcp-config",
            "--mcp-config",
            "/run/aegis/mcp.json",
            "--allowedTools",
            "mcp__broker__*",
            "--setting-sources",
            "",
            "--model",
            session.model,
        ]
        effort = getattr(session, "effort", None)
        if effort is not None:
            argv += ["--effort", effort]
        return {
            "argv": argv,
            "env": env,
            "cwd": "/home/agent",
            "prompt": session.prompt,
            "secret_env": None if session.credential == "claude_login" else "ANTHROPIC_API_KEY",
            "expected_tools": session.tools,
            "tool_check": self.tool_check,
            "relay_port": 9988,
            "timeout_s": session.timeout_s,
            "grace_s": 2,
            "max_bytes": 16 * 1024 * 1024,
            "header": {
                "attempt_id": session.attempt_id,
                "generation": session.generation,
                "policy_epoch": session.policy_epoch,
                "controller_id": session.run_path.parent.name,
            },
        }

    def files(self, session: "CliSession", broker_token: str) -> dict[str, dict]:
        return {
            "mcp.json": {
                "mcpServers": {
                    "broker": {
                        "type": "http",
                        "url": "http://127.0.0.1:9988/mcp",
                        "headers": {"Authorization": "Bearer " + broker_token},
                    }
                }
            }
        }

    def refusal(self, stdout: bytes) -> Refusal | None:
        plain_auth = False
        last_limit = None
        last_result = None
        for line in stdout.splitlines():
            try:
                event = json.loads(line)
            except (ValueError, UnicodeDecodeError):
                plain_auth |= line.strip().lower().startswith(b"not logged in")
                continue
            if not isinstance(event, dict):
                continue
            if event.get("type") == "rate_limit_event":
                last_limit = event.get("rate_limit_info")
            elif event.get("type") == "result":
                last_result = event
        if plain_auth:
            return Refusal(kind="auth", source="claude_auth")
        if not last_result or last_result.get("is_error") is not True:
            return None
        status = last_result.get("api_error_status")
        message = last_result.get("result")
        if status in (401, 403) or (isinstance(message, str) and "not logged in" in message.lower()):
            return Refusal(kind="auth", source="claude_auth")
        if status == 404:
            return Refusal(kind="model", source="claude_model")
        if status == 429:
            if (
                isinstance(last_limit, dict)
                and last_limit.get("status") == "rejected"
                and last_limit.get("isUsingOverage") is False
            ):
                return Refusal(
                    kind="quota", source="claude_rate_limit", resets_at=reset_time(last_limit.get("resetsAt"))
                )
            return Refusal(kind="rate_limit", source="claude_429")
        return None

    def adapter_version(self, version: str) -> str:
        return "claude/" + version

    def usage(self, adapter_version: str, stdout: str, home: Path) -> RunUsage:
        from aegisflow.runtime.run_usage import session_lines

        return claude_usage(adapter_version, stdout, session_lines(home))
