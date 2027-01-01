"""Cấu hình Codex trong vùng điều khiển cô lập."""

import json
import os
import subprocess
import tempfile
from functools import lru_cache
from pathlib import Path
from typing import TYPE_CHECKING, Literal
from urllib.parse import urlsplit

from aegisflow.runtime.codex_events import codex_refusal
from aegisflow.usage.parser import codex_usage

if TYPE_CHECKING:
    from aegisflow.runtime.controller import CliSession

_DISABLED = tuple(
    sorted(
        """
shell_tool unified_exec unified_exec_tty view_image image_generation browser_use
browser_use_external browser_use_full_cdp_access in_app_browser computer_use
multi_agent multi_agent_v2 apps hooks plugins plugin_sharing remote_plugin
memories external_agent_memory_import skill_search skill_mcp_dependency_install
shell_snapshot code_mode_host_grpc goals sleep_tool tool_suggest incremental_tools
incremental_tools_legacy incremental_tools_legacy_gcp deferred_tool_world_state
workspace_dependencies in_app_local_automation in_app_chat in_app_voice in_app_dictation
in_app_updates browser_annotation_api api_key_model_discovery api_key_cyber_access_programs
cli_daybreak daemon_auto_start
""".split()
    )
)


# Danh mục model bật các công cụ này bất kể `--disable`, nên phải bỏ ngay trong danh mục.
_MODEL_TOOLS_OFF = {
    "multi_agent_version": None,
    "multi_agent_reasoning_effort": None,
    "apply_patch_tool_type": None,
    "experimental_supported_tools": [],
}


@lru_cache(maxsize=4)
def _bundled_models(path: str, sha256: str) -> tuple[dict, ...]:
    """Đọc danh mục nằm sẵn trong CLI đã kiểm hash; không gọi mạng, không thấy đăng nhập của ai."""
    with tempfile.TemporaryDirectory(prefix="codex-models-") as home:
        result = subprocess.run(
            [path, "debug", "models", "--bundled"],
            env={"PATH": os.defpath, "HOME": home, "CODEX_HOME": home},
            capture_output=True,
            timeout=30,
            check=True,
        )
    models = json.loads(result.stdout)["models"]
    if not models:
        raise ValueError("codex_models")
    return tuple(
        {**model, **{key: value for key, value in _MODEL_TOOLS_OFF.items() if key in model}}
        for model in models
    )


def model_catalog(path: str, sha256: str, model: str) -> dict:
    models = _bundled_models(path, sha256)
    # Model lạ thì CLI tự dùng cấu hình chung, không có công cụ riêng; danh mục vẫn phải có ít nhất một model.
    return {"models": [item for item in models if item["slug"] == model] or list(models)}


def _native(path: Path) -> bool:
    try:
        with path.open("rb") as file:
            return file.read(4) == b"\x7fELF"
    except OSError:
        return False


def find_codex_binary(path: Path) -> Path:
    path = path.resolve()
    if _native(path):
        return path
    if path.name == "codex.js" and path.parent.name == "bin":
        candidates = list(
            (path.parent.parent / "node_modules" / "@openai" / "codex-linux-x64" / "vendor").glob(
                "*/bin/codex"
            )
        )
        if len(candidates) == 1 and _native(candidates[0]):
            return candidates[0].resolve()
    raise ValueError("codex_binary")


class CodexDriver:
    cli = "codex"
    model_hosts: tuple[str, ...] = ("api.openai.com",)
    tool_check: Literal["claude_init", "none"] = "none"

    def hosts(self, credential: Literal["api_key", "chatgpt", "claude_login"]) -> tuple[str, ...]:
        return ("chatgpt.com", "auth.openai.com") if credential == "chatgpt" else self.model_hosts

    def api_paths(self, prefix: str) -> tuple[tuple[str, str], ...]:
        return (("POST", prefix + "/responses"),)

    def session_config(self, session: "CliSession") -> dict:
        env = {
            "PATH": "/usr/local/bin:/usr/bin:/bin",
            "HOME": "/home/agent",
            "CODEX_HOME": "/home/agent/codex",
            "TZ": "UTC",
            "NO_PROXY": "127.0.0.1",
            "no_proxy": "127.0.0.1",
        }
        for name in ("HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "http_proxy", "https_proxy", "all_proxy"):
            env[name] = session.proxy_url
        if session.relay_url:
            host = urlsplit(session.relay_url).hostname
            if host:
                env["NO_PROXY"] += "," + host
                env["no_proxy"] = env["NO_PROXY"]
        if session.operation == "list_models":
            if session.credential != "chatgpt":
                raise ValueError("list_unsupported")
            return {
                "argv": ["/opt/cli/cli", "debug", "models"],
                "env": env,
                "cwd": "/home/agent",
                "create_dir": env["CODEX_HOME"],
                "prompt": "",
                "secret_env": None,
                "expected_tools": (),
                "tool_check": "none",
                "broker_token_file": "/run/aegis/broker.json",
                "relay_port": 9988,
                "login_file": "/home/agent/codex/auth.json",
                "timeout_s": session.timeout_s,
                "grace_s": 2,
                "max_bytes": 2 * 1024 * 1024,
                "header": {
                    "attempt_id": session.attempt_id,
                    "generation": session.generation,
                    "policy_epoch": session.policy_epoch,
                    "controller_id": session.run_path.parent.name,
                },
            }
        argv = [
            "/opt/cli/cli",
            "exec",
            "--json",
            "--ephemeral",
            "--ignore-user-config",
            "--ignore-rules",
            "--strict-config",
            "--sandbox",
            "read-only",
            "--skip-git-repo-check",
        ]
        for feature in _DISABLED:
            argv += ["--disable", feature]
        config = {
            "model": session.model,
            "mcp_servers.broker.url": "http://127.0.0.1:9988/mcp",
            "mcp_servers.broker.bearer_token_env_var": "AEGIS_BROKER_TOKEN",
            "mcp_servers.broker.required": True,
            "mcp_servers.broker.tool_timeout_sec": 660,
            "web_search": "disabled",
            "tools.experimental_request_user_input.enabled": False,
            "analytics.enabled": False,
            "feedback.enabled": False,
            "check_for_update_on_startup": False,
            "skills.bundled.enabled": False,
            "skills.include_instructions": False,
            "project_doc_max_bytes": 0,
            "model_catalog_json": "/run/aegis/models.json",
            # Hai đoạn này tả hộp của CLI (chỉ đọc), làm model tưởng không được sửa mã qua broker.
            "include_permissions_instructions": False,
            "include_environment_context": False,
        }
        effort = getattr(session, "effort", None)
        if effort is not None:
            config["model_reasoning_effort"] = effort
        for tool in session.tools:
            if not tool.startswith("mcp__broker__") or tool.removeprefix("mcp__broker__") not in {
                "read_file",
                "write_file",
                "run_command",
                "submit_output",
                "code_map",
            }:
                raise ValueError("unknown_tool")
            config[f"mcp_servers.broker.tools.{tool.removeprefix('mcp__broker__')}.approval_mode"] = "approve"
        chatgpt = getattr(session, "credential", "api_key") == "chatgpt"
        if chatgpt:
            config["forced_login_method"] = "chatgpt"
        if chatgpt and session.relay_url:
            env["CODEX_REFRESH_TOKEN_URL_OVERRIDE"] = session.relay_url.rstrip("/") + "/oauth/token"
        if session.relay_url:
            config.update(
                {
                    "model_provider": "aegis",
                    "model_providers.aegis.name": "Aegis",
                    "model_providers.aegis.base_url": session.relay_url.rstrip("/")
                    + ("/v1" if chatgpt else ""),
                    **(
                        {"model_providers.aegis.env_key": "AEGIS_MODEL_KEY"}
                        if not chatgpt
                        else {"model_providers.aegis.requires_openai_auth": True}
                    ),
                    "model_providers.aegis.wire_api": "responses",
                    "model_providers.aegis.supports_websockets": False,
                    "model_providers.aegis.request_max_retries": 3,
                    "model_providers.aegis.stream_max_retries": 3,
                }
            )
        else:
            # Codex cấm ghi đè nhà cung cấp `openai`; không ghi base_url thì nó tự chọn theo cách đăng nhập.
            config.update(
                {
                    "model_provider": "aegis",
                    "model_providers.aegis.name": "Aegis",
                    "model_providers.aegis.requires_openai_auth": True,
                    "model_providers.aegis.wire_api": "responses",
                    "model_providers.aegis.supports_websockets": False,
                    "model_providers.aegis.request_max_retries": 3,
                    "model_providers.aegis.stream_max_retries": 3,
                }
            )
        for key, value in config.items():
            argv += ["-c", key + "=" + json.dumps(value)]
        argv += ["-"]
        result = {
            "argv": argv,
            "env": env,
            "cwd": "/home/agent",
            "create_dir": env["CODEX_HOME"],  # Codex dừng ngay nếu thư mục này chưa có
            "prompt": session.prompt,
            "secret_env": None if chatgpt else "AEGIS_MODEL_KEY" if session.relay_url else "CODEX_API_KEY",
            "expected_tools": session.tools,
            "tool_check": self.tool_check,
            "broker_token_file": "/run/aegis/broker.json",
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

        if chatgpt:
            result["login_file"] = "/home/agent/codex/auth.json"
        return result

    def files(self, session: "CliSession", broker_token: str) -> dict[str, dict]:
        result = {"broker.json": {"token": broker_token}}
        if session.operation != "list_models":
            result["models.json"] = model_catalog(session.binary.path, session.binary.sha256, session.model)
        return result

    def refusal(self, stdout: bytes):
        return codex_refusal(stdout)

    def adapter_version(self, version: str) -> str:
        return "codex/" + version

    def usage(self, adapter_version: str, stdout: str, home: Path):
        return codex_usage(adapter_version, stdout)
