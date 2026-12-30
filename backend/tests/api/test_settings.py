import uuid
from pathlib import Path

import pytest

from aegisflow.evaluation.subject import PRODUCT_ROOT
from aegisflow.settings import Settings

BASE = {"YUCREW_DATABASE_URL": "postgresql+psycopg://u@127.0.0.1:5435/a", "YUCREW_DATA_DIR": "/srv/a"}


def test_defaults():
    settings = Settings.from_env(BASE)
    assert settings.database_url == BASE["YUCREW_DATABASE_URL"]
    assert settings.console_origin == "https://console.yucrew.localhost:8443"
    assert settings.bind_host == "127.0.0.1"
    assert settings.bind_port == 8100
    assert settings.data_dir == Path("/srv/a")
    assert settings.key_file is None
    assert settings.github == "simulated"


def test_every_variable_overrides_its_default():
    settings = Settings.from_env(
        BASE
        | {
            "YUCREW_CONSOLE_ORIGIN": "https://other.localhost",
            "YUCREW_BIND_HOST": "::1",
            "YUCREW_BIND_PORT": "9000",
            "YUCREW_KEY_FILE": "/srv/key",
        }
    )
    assert (settings.console_origin, settings.bind_host, settings.bind_port, settings.key_file) == (
        "https://other.localhost",
        "::1",
        9000,
        Path("/srv/key"),
    )


@pytest.mark.parametrize("host", ["0.0.0.0", "::", "192.168.1.5", "example.com"])
def test_rejects_non_loopback_bind(host):
    with pytest.raises(ValueError, match="bind_host_not_loopback"):
        Settings.from_env(BASE | {"YUCREW_BIND_HOST": host})


@pytest.mark.parametrize("missing", ["YUCREW_DATABASE_URL", "YUCREW_DATA_DIR"])
def test_required_variables(missing):
    with pytest.raises(ValueError, match=f"{missing.removeprefix('YUCREW_').lower()}_required"):
        Settings.from_env({name: value for name, value in BASE.items() if name != missing})


@pytest.mark.parametrize("port", ["", "abc", "0", "65536"])
def test_invalid_port(port):
    with pytest.raises(ValueError, match="bind_port"):
        Settings.from_env(BASE | {"YUCREW_BIND_PORT": port})


def test_repr_and_str_hide_the_database_password():
    password = uuid.uuid4().hex
    url = f"postgresql+psycopg://u:{password}@127.0.0.1:5435/a"
    settings = Settings.from_env(BASE | {"YUCREW_DATABASE_URL": url})
    assert settings.database_url == url
    assert password not in repr(settings) and password not in str(settings)


def test_empty_key_file_is_none():
    assert Settings.from_env(BASE | {"YUCREW_KEY_FILE": ""}).key_file is None


@pytest.mark.parametrize(
    "values",
    [
        {"YUCREW_CODEX_ACCOUNT": "openai"},
        {"YUCREW_CODEX_ACCOUNT": "openai", "YUCREW_CODEX_PATH": "/usr/bin/codex"},
        {
            "YUCREW_CODEX_ACCOUNT": "openai",
            "YUCREW_CODEX_PATH": "/usr/bin/codex",
            "YUCREW_CODEX_MODEL_CHEAP": "gpt-mini",
        },
    ],
)
def test_legacy_codex_account_does_not_require_path_or_models(values):
    assert Settings.from_env(BASE | values).codex_account == "openai"


def test_codex_settings_and_model_selection():
    settings = Settings.from_env(
        BASE
        | {
            "YUCREW_CODEX_PATH": "/usr/bin/codex",
            "YUCREW_CODEX_ACCOUNT": "openai",
            "YUCREW_CODEX_MODEL_CHEAP": "gpt-mini",
            "YUCREW_CODEX_MODEL_STRONG": "gpt-pro",
        }
    )
    assert settings.codex_path == Path("/usr/bin/codex")
    without_account = Settings.from_env(
        BASE | {"YUCREW_CODEX_PATH": "/usr/bin/codex", "YUCREW_CODEX_MODEL_CHEAP": "gpt-mini"}
    )
    assert without_account.model_for("codex", "cheap") == "gpt-mini"
    assert settings.model_for("codex", "strong") == "gpt-pro"
    assert settings.model_for("codex", "cheap") == "gpt-mini"
    assert settings.model_for("claude", "other") == settings.claude_model_cheap
    unconfigured = Settings.from_env(BASE)
    with pytest.raises(ValueError, match="cli_not_configured"):
        unconfigured.model_for("codex", "cheap")


def test_empty_codex_values_are_none():
    settings = Settings.from_env(
        BASE
        | {
            "YUCREW_CODEX_PATH": "",
            "YUCREW_CODEX_ACCOUNT": "",
            "YUCREW_CODEX_MODEL_CHEAP": "",
            "YUCREW_CODEX_MODEL_STRONG": "",
        }
    )
    assert (settings.codex_path, settings.codex_account) == (None, None)


@pytest.mark.parametrize("name", ["YUCREW_DATABASE_URL", "YUCREW_DATA_DIR"])
def test_empty_required_values_are_rejected(name):
    with pytest.raises(ValueError, match="_required"):
        Settings.from_env(BASE | {name: ""})


@pytest.mark.parametrize("origin", ["https://console.localhost", "https://127.0.0.1:8443", "https://[::1]:1"])
def test_valid_console_origins(origin):
    assert Settings.from_env(BASE | {"YUCREW_CONSOLE_ORIGIN": origin}).console_origin == origin


@pytest.mark.parametrize(
    "origin",
    [
        "",
        "console.localhost",
        "http://console.localhost",
        "https://",
        "https://:8443",
        "https://host:",
        "https://host:0",
        "https://host:65536",
        "https://host:abc",
        "https://host/",
        "https://host/path",
        "https://host?q=1",
        "https://host?",
        "https://host#f",
        "https://user@host",
        "https://ho st",
        "https://[nope]",
        "https://host\n",
        # Trình duyệt không bao giờ gửi các dạng này trong header Origin.
        "HTTPS://console.localhost",
        "https://Console.localhost",
        "https://console.localhost:443",
        "https://console.localhost:08443",
        "https://[0:0:0:0:0:0:0:1]:8443",
        "https://[::A]",
        "https://127.1",
        "https://127.0.0.01",
        "https://0x7f.0.0.1",
    ],
)
def test_invalid_console_origins(origin):
    with pytest.raises(ValueError, match="console_origin_invalid"):
        Settings.from_env(BASE | {"YUCREW_CONSOLE_ORIGIN": origin})


def test_budget_settings_and_validation():
    from aegisflow.usage.policy import BudgetPolicy

    assert Settings.from_env(BASE).budget_policy() == BudgetPolicy()
    policy = Settings.from_env(
        BASE
        | {
            "YUCREW_TIMEZONE": "UTC",
            "YUCREW_PROJECT_DAY_TOKENS": "123",
            "YUCREW_GLOBAL_DAY_TOKENS": "456",
        }
    ).budget_policy()
    assert (policy.timezone, policy.project_day_tokens, policy.global_day_tokens) == ("UTC", 123, 456)
    for name, value in (("TIMEZONE", "bad/zone"), ("PROJECT_DAY_TOKENS", "0"), ("GLOBAL_DAY_TOKENS", "x")):
        with pytest.raises(ValueError):
            Settings.from_env(BASE | {f"YUCREW_{name}": value})


def test_execution_settings_defaults_and_roots():
    settings = Settings.from_env(BASE)
    assert settings.execution == "simulated"
    assert settings.claude_account is None
    assert settings.claude_model_cheap == "claude-haiku-5-5"
    assert settings.claude_model_strong == "claude-sonnet-5-6"
    assert settings.parsed_skill_roots() == {"builtin": PRODUCT_ROOT / "skills/builtin"}
    settings = Settings.from_env(
        BASE
        | {
            "YUCREW_EXECUTION": "claude",
            "YUCREW_SKILL_ROOTS": "one=/tmp/one:two=/tmp/two",
        }
    )
    assert settings.parsed_skill_roots() == {
        "one": Path("/tmp/one"),
        "two": Path("/tmp/two"),
        "builtin": PRODUCT_ROOT / "skills/builtin",
    }
    moved = Settings.from_env(BASE | {"YUCREW_SKILL_ROOTS": "builtin=/tmp/other"})
    assert moved.parsed_skill_roots() == {"builtin": Path("/tmp/other")}


def test_github_setting_can_enable_real_repositories():
    assert Settings.from_env(BASE | {"YUCREW_GITHUB": "real"}).github == "real"


@pytest.mark.parametrize(
    "values",
    [
        {"YUCREW_EXECUTION": "other"},
        {"YUCREW_SKILL_ROOTS": "one=relative"},
        {"YUCREW_SKILL_ROOTS": "one=/tmp/a:one=/tmp/b"},
        {"YUCREW_SKILL_ROOTS": "=/tmp/a"},
        {"YUCREW_CLAUDE_MODEL_CHEAP": ""},
    ],
)
def test_invalid_execution_settings(values):
    with pytest.raises(ValueError):
        Settings.from_env(BASE | values)


@pytest.mark.parametrize("name", ["GITLEAKS_PATH", "SEMGREP_VENV"])
def test_scanner_paths_are_optional_absolute(name):
    field = name.lower()
    assert getattr(Settings.from_env(BASE), field) is None
    assert getattr(Settings.from_env(BASE | {f"YUCREW_{name}": ""}), field) is None
    assert getattr(Settings.from_env(BASE | {f"YUCREW_{name}": "/tmp/scanner"}), field) == Path(
        "/tmp/scanner"
    )
    with pytest.raises(ValueError):
        Settings.from_env(BASE | {f"YUCREW_{name}": "relative"})


def test_merge_setting_requires_real_github():
    assert Settings.from_env(BASE).merge == "off"
    assert Settings.from_env(BASE | {"YUCREW_GITHUB": "real", "YUCREW_MERGE": "on"}).merge == "on"
    with pytest.raises(ValueError, match="merge_requires_real_github"):
        Settings.from_env(BASE | {"YUCREW_MERGE": "on"})
    with pytest.raises(ValueError):
        Settings.from_env(BASE | {"YUCREW_MERGE": "invalid"})


def test_knowledge_is_off_unless_switched_on():
    assert Settings.from_env(BASE).knowledge == "off"
    assert Settings.from_env(BASE | {"YUCREW_KNOWLEDGE": "on"}).knowledge == "on"
    with pytest.raises(ValueError):
        Settings.from_env(BASE | {"YUCREW_KNOWLEDGE": "yes"})


BROWSER_ENV = {
    "YUCREW_BROWSER_CHROME": "/tools/chrome",
    "YUCREW_BROWSER_NODE": "/tools/node",
    "YUCREW_BROWSER_PLAYWRIGHT": "/tools/playwright",
    "YUCREW_BROWSER_AXE": "/tools/axe",
    "YUCREW_BROWSER_FONTS": "/fonts/one:/fonts/two",
}


def test_browser_tools_none_and_empty():
    assert Settings.from_env(BASE).browser_tools() is None
    settings = Settings.from_env(BASE | dict.fromkeys(BROWSER_ENV, ""))
    assert settings.browser_tools() is None


def test_browser_tools_all():
    from aegisflow.design.browser_image import BrowserTools

    tools = Settings.from_env(BASE | BROWSER_ENV).browser_tools()
    assert tools == BrowserTools(
        chrome=Path("/tools/chrome"),
        node=Path("/tools/node"),
        playwright=Path("/tools/playwright"),
        axe=Path("/tools/axe"),
        fonts=(Path("/fonts/one"), Path("/fonts/two")),
    )


@pytest.mark.parametrize("missing", BROWSER_ENV)
@pytest.mark.parametrize("value", [None, ""])
def test_browser_tools_incomplete(missing, value):
    env = BASE | BROWSER_ENV
    if value is None:
        del env[missing]
    else:
        env[missing] = value
    with pytest.raises(ValueError, match="browser_tools_incomplete"):
        Settings.from_env(env)


@pytest.mark.parametrize("name", BROWSER_ENV)
def test_browser_tools_reject_relative(name):
    with pytest.raises(ValueError, match="browser_path_not_absolute"):
        Settings.from_env(BASE | BROWSER_ENV | {name: "relative"})


def test_browser_fonts_reject_empty_segment():
    with pytest.raises(ValueError, match="browser_path_not_absolute"):
        Settings.from_env(BASE | BROWSER_ENV | {"YUCREW_BROWSER_FONTS": "/fonts/one:"})
