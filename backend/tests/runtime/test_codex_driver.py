import json
import os
import shutil
import subprocess
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from aegisflow.runtime import codex_driver
from aegisflow.runtime.codex_driver import CodexDriver, find_codex_binary


def session(relay_url=None) -> Any:
    return SimpleNamespace(
        operation="check",
        model="fake",
        relay_url=relay_url,
        proxy_url="http://proxy:1",
        tools=("mcp__broker__read_file",),
        prompt="hello",
        timeout_s=10,
        attempt_id="a",
        generation=1,
        policy_epoch=1,
        run_path=Path("/tmp/run"),
        binary=SimpleNamespace(path="/fake/codex", sha256="a" * 64),
    )


@pytest.fixture
def bundled(monkeypatch):
    models = (
        {
            "slug": "one",
            "tool_mode": "code_mode_only",
            "multi_agent_version": "v2",
            "apply_patch_tool_type": "freeform",
            "experimental_supported_tools": ["clock"],
        },
        {"slug": "two"},
    )
    monkeypatch.setattr(
        codex_driver.subprocess,
        "run",
        lambda *a, **k: SimpleNamespace(stdout=json.dumps({"models": models})),
    )
    codex_driver._bundled_models.cache_clear()
    yield
    codex_driver._bundled_models.cache_clear()


def test_catalog_drops_tools_the_flags_cannot_disable(bundled):
    assert codex_driver.model_catalog("/fake/codex", "a", "one") == {
        "models": [
            {
                "slug": "one",
                "tool_mode": "code_mode_only",
                "multi_agent_version": None,
                "apply_patch_tool_type": None,
                "experimental_supported_tools": [],
            }
        ]
    }
    unknown = codex_driver.model_catalog("/fake/codex", "a", "new")["models"]
    assert [item["slug"] for item in unknown] == ["one", "two"]
    assert unknown[0]["multi_agent_version"] is None


def test_session_is_isolated(bundled):
    driver = CodexDriver()
    for url in (None, "http://model:80"):
        config = driver.session_config(session(url))
        argv = config["argv"]
        assert argv[-1] == "-"
        assert "--strict-config" in argv
        assert "--ephemeral" in argv
        assert config["secret_env"] == ("AEGIS_MODEL_KEY" if url else "CODEX_API_KEY")
        assert 'bearer_token_env_var="AEGIS_BROKER_TOKEN"' in " ".join(argv)
        assert "tool_timeout_sec=660" in " ".join(argv)
        assert driver.files(session(url), "canary")["broker.json"]["token"] == "canary"
        assert "canary" not in str(argv)


def test_binary_rejects_non_binary(tmp_path):
    p = tmp_path / "codex"
    p.write_text("not a binary")
    with pytest.raises(ValueError, match="codex_binary"):
        find_codex_binary(p)


def test_unknown_tool_is_refused():
    value = session()
    value.tools = ("mcp__broker__unknown",)
    with pytest.raises(ValueError, match="unknown_tool"):
        CodexDriver().session_config(value)


def test_find_native_and_npm_binary(tmp_path):
    native = tmp_path / "native"
    native.write_bytes(b"\x7fELFfake")
    assert find_codex_binary(native) == native
    script = tmp_path / "package" / "bin" / "codex.js"
    script.parent.mkdir(parents=True)
    script.write_text("stub")
    candidate = script.parent.parent / "node_modules/@openai/codex-linux-x64/vendor/x/bin/codex"
    candidate.parent.mkdir(parents=True)
    candidate.write_bytes(b"\x7fELFfake")
    assert find_codex_binary(script) == candidate
    second = candidate.parents[2] / "y/bin/codex"
    second.parent.mkdir(parents=True)
    second.write_bytes(b"\x7fELFfake")
    with pytest.raises(ValueError, match="codex_binary"):
        find_codex_binary(script)
    candidate.unlink()
    second.unlink()
    with pytest.raises(ValueError, match="codex_binary"):
        find_codex_binary(script)


def test_session_config_literal_default():
    expected = {
        "argv": [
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
            "--disable",
            "api_key_cyber_access_programs",
            "--disable",
            "api_key_model_discovery",
            "--disable",
            "apps",
            "--disable",
            "browser_annotation_api",
            "--disable",
            "browser_use",
            "--disable",
            "browser_use_external",
            "--disable",
            "browser_use_full_cdp_access",
            "--disable",
            "cli_daybreak",
            "--disable",
            "code_mode_host_grpc",
            "--disable",
            "computer_use",
            "--disable",
            "daemon_auto_start",
            "--disable",
            "deferred_tool_world_state",
            "--disable",
            "external_agent_memory_import",
            "--disable",
            "goals",
            "--disable",
            "hooks",
            "--disable",
            "image_generation",
            "--disable",
            "in_app_browser",
            "--disable",
            "in_app_chat",
            "--disable",
            "in_app_dictation",
            "--disable",
            "in_app_local_automation",
            "--disable",
            "in_app_updates",
            "--disable",
            "in_app_voice",
            "--disable",
            "incremental_tools",
            "--disable",
            "incremental_tools_legacy",
            "--disable",
            "incremental_tools_legacy_gcp",
            "--disable",
            "memories",
            "--disable",
            "multi_agent",
            "--disable",
            "multi_agent_v2",
            "--disable",
            "plugin_sharing",
            "--disable",
            "plugins",
            "--disable",
            "remote_plugin",
            "--disable",
            "shell_snapshot",
            "--disable",
            "shell_tool",
            "--disable",
            "skill_mcp_dependency_install",
            "--disable",
            "skill_search",
            "--disable",
            "sleep_tool",
            "--disable",
            "tool_suggest",
            "--disable",
            "unified_exec",
            "--disable",
            "unified_exec_tty",
            "--disable",
            "view_image",
            "--disable",
            "workspace_dependencies",
            "-c",
            'model="fake"',
            "-c",
            'mcp_servers.broker.url="http://127.0.0.1:9988/mcp"',
            "-c",
            'mcp_servers.broker.bearer_token_env_var="AEGIS_BROKER_TOKEN"',
            "-c",
            "mcp_servers.broker.required=true",
            "-c",
            "mcp_servers.broker.tool_timeout_sec=660",
            "-c",
            'web_search="disabled"',
            "-c",
            "tools.experimental_request_user_input.enabled=false",
            "-c",
            "analytics.enabled=false",
            "-c",
            "feedback.enabled=false",
            "-c",
            "check_for_update_on_startup=false",
            "-c",
            "skills.bundled.enabled=false",
            "-c",
            "skills.include_instructions=false",
            "-c",
            "project_doc_max_bytes=0",
            "-c",
            'model_catalog_json="/run/aegis/models.json"',
            "-c",
            "include_permissions_instructions=false",
            "-c",
            "include_environment_context=false",
            "-c",
            'mcp_servers.broker.tools.read_file.approval_mode="approve"',
            "-c",
            'model_provider="aegis"',
            "-c",
            'model_providers.aegis.name="Aegis"',
            "-c",
            "model_providers.aegis.requires_openai_auth=true",
            "-c",
            'model_providers.aegis.wire_api="responses"',
            "-c",
            "model_providers.aegis.supports_websockets=false",
            "-c",
            "model_providers.aegis.request_max_retries=3",
            "-c",
            "model_providers.aegis.stream_max_retries=3",
            "-",
        ],
        "env": {
            "PATH": "/usr/local/bin:/usr/bin:/bin",
            "HOME": "/home/agent",
            "CODEX_HOME": "/home/agent/codex",
            "TZ": "UTC",
            "NO_PROXY": "127.0.0.1",
            "no_proxy": "127.0.0.1",
            "HTTP_PROXY": "http://proxy:1",
            "HTTPS_PROXY": "http://proxy:1",
            "ALL_PROXY": "http://proxy:1",
            "http_proxy": "http://proxy:1",
            "https_proxy": "http://proxy:1",
            "all_proxy": "http://proxy:1",
        },
        "cwd": "/home/agent",
        "create_dir": "/home/agent/codex",
        "prompt": "hello",
        "secret_env": "CODEX_API_KEY",
        "expected_tools": ("mcp__broker__read_file",),
        "tool_check": "none",
        "broker_token_file": "/run/aegis/broker.json",
        "relay_port": 9988,
        "timeout_s": 10,
        "grace_s": 2,
        "max_bytes": 16777216,
        "header": {"attempt_id": "a", "generation": 1, "policy_epoch": 1, "controller_id": "tmp"},
    }
    assert CodexDriver().session_config(session(None)) == expected


def test_session_config_literal_relay_url():
    expected = {
        "argv": [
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
            "--disable",
            "api_key_cyber_access_programs",
            "--disable",
            "api_key_model_discovery",
            "--disable",
            "apps",
            "--disable",
            "browser_annotation_api",
            "--disable",
            "browser_use",
            "--disable",
            "browser_use_external",
            "--disable",
            "browser_use_full_cdp_access",
            "--disable",
            "cli_daybreak",
            "--disable",
            "code_mode_host_grpc",
            "--disable",
            "computer_use",
            "--disable",
            "daemon_auto_start",
            "--disable",
            "deferred_tool_world_state",
            "--disable",
            "external_agent_memory_import",
            "--disable",
            "goals",
            "--disable",
            "hooks",
            "--disable",
            "image_generation",
            "--disable",
            "in_app_browser",
            "--disable",
            "in_app_chat",
            "--disable",
            "in_app_dictation",
            "--disable",
            "in_app_local_automation",
            "--disable",
            "in_app_updates",
            "--disable",
            "in_app_voice",
            "--disable",
            "incremental_tools",
            "--disable",
            "incremental_tools_legacy",
            "--disable",
            "incremental_tools_legacy_gcp",
            "--disable",
            "memories",
            "--disable",
            "multi_agent",
            "--disable",
            "multi_agent_v2",
            "--disable",
            "plugin_sharing",
            "--disable",
            "plugins",
            "--disable",
            "remote_plugin",
            "--disable",
            "shell_snapshot",
            "--disable",
            "shell_tool",
            "--disable",
            "skill_mcp_dependency_install",
            "--disable",
            "skill_search",
            "--disable",
            "sleep_tool",
            "--disable",
            "tool_suggest",
            "--disable",
            "unified_exec",
            "--disable",
            "unified_exec_tty",
            "--disable",
            "view_image",
            "--disable",
            "workspace_dependencies",
            "-c",
            'model="fake"',
            "-c",
            'mcp_servers.broker.url="http://127.0.0.1:9988/mcp"',
            "-c",
            'mcp_servers.broker.bearer_token_env_var="AEGIS_BROKER_TOKEN"',
            "-c",
            "mcp_servers.broker.required=true",
            "-c",
            "mcp_servers.broker.tool_timeout_sec=660",
            "-c",
            'web_search="disabled"',
            "-c",
            "tools.experimental_request_user_input.enabled=false",
            "-c",
            "analytics.enabled=false",
            "-c",
            "feedback.enabled=false",
            "-c",
            "check_for_update_on_startup=false",
            "-c",
            "skills.bundled.enabled=false",
            "-c",
            "skills.include_instructions=false",
            "-c",
            "project_doc_max_bytes=0",
            "-c",
            'model_catalog_json="/run/aegis/models.json"',
            "-c",
            "include_permissions_instructions=false",
            "-c",
            "include_environment_context=false",
            "-c",
            'mcp_servers.broker.tools.read_file.approval_mode="approve"',
            "-c",
            'model_provider="aegis"',
            "-c",
            'model_providers.aegis.name="Aegis"',
            "-c",
            'model_providers.aegis.base_url="http://model:80"',
            "-c",
            'model_providers.aegis.env_key="AEGIS_MODEL_KEY"',
            "-c",
            'model_providers.aegis.wire_api="responses"',
            "-c",
            "model_providers.aegis.supports_websockets=false",
            "-c",
            "model_providers.aegis.request_max_retries=3",
            "-c",
            "model_providers.aegis.stream_max_retries=3",
            "-",
        ],
        "env": {
            "PATH": "/usr/local/bin:/usr/bin:/bin",
            "HOME": "/home/agent",
            "CODEX_HOME": "/home/agent/codex",
            "TZ": "UTC",
            "NO_PROXY": "127.0.0.1,model",
            "no_proxy": "127.0.0.1,model",
            "HTTP_PROXY": "http://proxy:1",
            "HTTPS_PROXY": "http://proxy:1",
            "ALL_PROXY": "http://proxy:1",
            "http_proxy": "http://proxy:1",
            "https_proxy": "http://proxy:1",
            "all_proxy": "http://proxy:1",
        },
        "cwd": "/home/agent",
        "create_dir": "/home/agent/codex",
        "prompt": "hello",
        "secret_env": "AEGIS_MODEL_KEY",
        "expected_tools": ("mcp__broker__read_file",),
        "tool_check": "none",
        "broker_token_file": "/run/aegis/broker.json",
        "relay_port": 9988,
        "timeout_s": 10,
        "grace_s": 2,
        "max_bytes": 16777216,
        "header": {"attempt_id": "a", "generation": 1, "policy_epoch": 1, "controller_id": "tmp"},
    }
    assert CodexDriver().session_config(session("http://model:80")) == expected


def test_chatgpt_config_and_hosts():
    from aegisflow.runtime.claude_driver import ClaudeDriver

    value = session("http://model:80")
    value.credential = "chatgpt"
    config = CodexDriver().session_config(value)
    assert config["secret_env"] is None
    assert config["login_file"] == "/home/agent/codex/auth.json"
    assert config["env"]["CODEX_REFRESH_TOKEN_URL_OVERRIDE"] == "http://model:80/oauth/token"
    assert "model_providers.aegis.requires_openai_auth=true" in config["argv"]
    assert not any("env_key=" in arg for arg in config["argv"])
    assert 'forced_login_method="chatgpt"' in config["argv"]
    value.relay_url = None
    assert "CODEX_REFRESH_TOKEN_URL_OVERRIDE" not in CodexDriver().session_config(value)["env"]
    assert CodexDriver().hosts("chatgpt") == ("chatgpt.com", "auth.openai.com")
    assert CodexDriver().hosts("api_key") == CodexDriver.model_hosts
    assert ClaudeDriver().hosts("api_key") == ClaudeDriver.model_hosts


def test_effort_is_added_only_to_model_sessions():
    from aegisflow.runtime.claude_driver import ClaudeDriver

    value = session()
    value.credential = "api_key"
    value.output_tokens = None
    base = CodexDriver().session_config(value)
    assert "model_reasoning_effort" not in " ".join(base["argv"])
    value.effort = "medium"
    codex = CodexDriver().session_config(value)
    assert 'model_reasoning_effort="medium"' in " ".join(codex["argv"])
    claude = ClaudeDriver().session_config(value)
    argv = claude["argv"]
    index = argv.index("--model")
    assert argv[index : index + 4] == ["--model", "fake", "--effort", "medium"]
    value.operation = "list_models"
    value.credential = "chatgpt"
    listed = CodexDriver().session_config(value)
    assert "model_reasoning_effort" not in " ".join(listed["argv"])


def test_codex_provider_paths_are_exact():
    assert CodexDriver().api_paths("/v1") == (("POST", "/v1/responses"),)
    assert CodexDriver().api_paths("/gateway") == (("POST", "/gateway/responses"),)


@pytest.mark.parametrize("credential", ["chatgpt", "api_key"])
@pytest.mark.parametrize("relay", [None, "http://127.0.0.1:9"])
def test_installed_codex_accepts_the_config(tmp_path, credential, relay):
    """Máy chủ giả đi đường khác: chỉ CLI thật mới nói được cấu hình cho tài khoản thật có hợp lệ không."""
    source = os.environ.get("YUCREW_CONFORMANCE_CLI") or shutil.which("codex")
    if source is None:
        pytest.skip("Không có binary Codex")
    value = session(relay)
    value.credential = credential
    value.proxy_url = "http://127.0.0.1:9"
    native = find_codex_binary(Path(source))
    config = CodexDriver().session_config(value)
    models = tmp_path / "models.json"
    models.write_text(json.dumps(codex_driver.model_catalog(str(native), "test", "gpt-5.6-luna")))
    config["argv"] = [arg.replace("/run/aegis/models.json", str(models)) for arg in config["argv"]]
    result = subprocess.run(
        [str(native), *config["argv"][1:]],
        input=b"hello",
        env={**config["env"], "HOME": str(tmp_path), "CODEX_HOME": str(tmp_path), "AEGIS_BROKER_TOKEN": "x"},
        cwd=tmp_path,
        capture_output=True,
        timeout=30,
    )
    # Broker không chạy nên lượt này phải hỏng, nhưng hỏng ở broker chứ không ở cấu hình.
    assert result.returncode != 0
    assert b"loading config" not in result.stderr
    assert b"broker" in result.stderr + result.stdout


def test_code_map_is_an_approved_broker_tool(bundled):
    value = session()
    value.tools = (*value.tools, "mcp__broker__code_map")
    config = CodexDriver().session_config(value)
    assert 'mcp_servers.broker.tools.code_map.approval_mode="approve"' in " ".join(config["argv"])
