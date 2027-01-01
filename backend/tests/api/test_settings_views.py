from pathlib import Path

from aegisflow.settings import Settings


def test_impact_switch_defaults_environment_and_disclosure():
    from aegisflow.api.settings_views import DISCLOSED_FIELDS, _details

    settings = Settings(database_url="postgresql://localhost/aegisflow_test", data_dir=Path("/tmp"))
    assert settings.impact_check is True
    assert "impact_check" in DISCLOSED_FIELDS
    configured = Settings.from_env(
        {
            "YUCREW_DATABASE_URL": settings.database_url,
            "YUCREW_DATA_DIR": "/tmp",
            "YUCREW_IMPACT_CHECK": "false",
        }
    )
    assert configured.impact_check is False
    details = _details(configured, configured, {}, "off", configured.budget_policy(), False)
    assert details["impact_check"].value is False
    assert details["impact_check"].source == "environment"


def test_settings_are_explicit_and_hide_sensitive_values(client, app, signed_in):
    marker = "private" + "-marker"
    path = Path("/tmp") / marker
    app.state.settings = app.state.settings.model_copy(
        update={
            "database_url": marker,
            "data_dir": path,
            "console_origin": marker,
            "claude_account": marker,
            "codex_account": marker,
            "skill_roots": marker,
            **{
                name: path
                for name in (
                    "claude_path",
                    "codex_path",
                    "gitleaks_path",
                    "semgrep_venv",
                    "key_file",
                    "browser_chrome",
                    "browser_node",
                    "browser_playwright",
                    "browser_axe",
                )
            },
            "browser_fonts": str(path),
        }
    )
    response = client.get("/api/v1/settings")
    assert response.status_code == 200
    assert marker not in response.text
    assert response.json()["claudeConfigured"] is True


def test_knowledge_switch_is_shown(client, app, signed_in):
    assert client.get("/api/v1/settings").json()["knowledge"] is False
    app.state.settings = app.state.settings.model_copy(update={"knowledge": "on"})
    assert client.get("/api/v1/settings").json()["knowledge"] is True


def test_settings_fields_have_a_disclosure_decision():
    from aegisflow.api.settings_views import DISCLOSED_FIELDS, WITHHELD_FIELDS

    assert set(Settings.model_fields) == DISCLOSED_FIELDS | WITHHELD_FIELDS
    assert not DISCLOSED_FIELDS & WITHHELD_FIELDS


def test_manager_cannot_read_settings_or_runtime(client, app, signed_in):
    from aegisflow.api.security import require_actor
    from aegisflow.api.sessions import Actor

    app.dependency_overrides[require_actor] = lambda: Actor(id="manager", kind="manager")
    try:
        assert client.get("/api/v1/settings").status_code == 404
        assert client.get("/api/v1/runtime").status_code == 404
    finally:
        app.dependency_overrides.pop(require_actor, None)


def test_second_cli_configured_tracks_binary_path(client, app, signed_in):
    from pathlib import Path

    app.state.settings = app.state.settings.model_copy(
        update={"codex_account": None, "codex_path": Path("/usr/bin/codex")}
    )
    assert client.get("/api/v1/settings").json()["secondCliConfigured"] is True
    app.state.settings = app.state.settings.model_copy(update={"codex_account": "legacy", "codex_path": None})
    assert client.get("/api/v1/settings").json()["secondCliConfigured"] is False


def test_setting_details_show_source_defaults_locks_and_budget_policy(client, signed_in, app, engine):
    from sqlalchemy import insert

    from aegisflow.db import tables as t

    app.state.settings = app.state.settings.model_copy(update={"preview_install_id": None})
    with engine.begin() as conn:
        conn.execute(
            insert(t.budget_policy).values(
                project_id=None,
                revision=1,
                day_tokens=12345,
                alert_percent=80,
                actor_id=client.app.state.sessions.peek(client.cookies.get("__Host-aegisflow")).id,
                reason="limit",
            )
        )
    data = client.get("/api/v1/settings").json()
    assert data["settingDetails"]["code_map_prompt"]["value"] == "off"
    assert data["settingDetails"]["code_map_prompt"]["changeable"] is True
    assert data["settingDetails"]["code_map_prompt_tokens"]["value"] == 1500
    assert data["settingDetails"]["previews"]["reason"] == "not_configured"
    assert data["settingDetails"]["previews"]["value"] == "off"
    assert data["settingDetails"]["previews"]["changeable"] is False
    assert data["settingDetails"]["language"]["default"] is None
    assert data["settingDetails"]["language"]["source"] == "default"
    assert data["settingDetails"]["globalDayTokens"]["value"] == 12345
    assert data["settingDetails"]["globalDayTokens"]["changeAt"] == "/api/v1/budget-policy"
    assert data["globalDayTokens"] == 12345
    url = "/api/v1/settings/language"
    response = client.post(
        url,
        json={"value": "en", "revision": 0},
        headers=signed_in
        | {"Idempotency-Key": "language-details", "If-Match": client.get(url).headers["etag"]},
    )
    assert response.status_code == 200
    detail = client.get(url).json()
    assert (detail["value"], detail["source"], detail["default"], detail["changeable"]) == (
        "en",
        "owner",
        None,
        True,
    )


def test_details_distinguish_environment_from_default_even_when_equal(client, signed_in, app, settings):
    from aegisflow.settings import Settings

    values = {
        "database_url": settings.database_url,
        "data_dir": str(settings.data_dir),
        "timezone": "Asia/Ho_Chi_Minh",
    }
    app.state.settings = Settings.model_validate(values)
    data = client.get("/api/v1/settings").json()["settingDetails"]
    assert data["timezone"]["source"] == "environment"
    assert data["timezone"]["default"] == "Asia/Ho_Chi_Minh"
    assert data["dependencies"]["source"] == "default"


def test_usage_summary_shows_effective_timezone(client, signed_in, member_project):
    project = member_project("zone-usage")
    path = "/api/v1/settings/timezone"
    result = client.post(
        path,
        json={"value": "UTC", "revision": 0},
        headers=signed_in | {"Idempotency-Key": "usage-zone", "If-Match": client.get(path).headers["etag"]},
    )
    assert result.status_code == 200
    assert (
        client.get(f"/api/v1/projects/{project}/usage/summary", params={"by": "day"}).json()["timezone"]
        == "UTC"
    )


def test_read_only_configuration_details_do_not_expose_paths_or_secrets(client, signed_in):
    details = client.get("/api/v1/settings").json()["settingDetails"]
    assert details["execution"]["changeable"] is True
    assert details["execution"]["reason"] is None
    assert details["execution"]["requirements"] == [
        {"code": "cli_not_ready", "met": False},
        {"code": "account_not_usable", "met": False},
    ]
    assert details["github"]["value"] in ("real", "simulated")
    assert "data_dir" not in details and "database_url" not in details and "key_file" not in details
    assert details["projectDayTokens"]["changeAt"] == "/api/v1/projects/{project_id}/budget-policy"
