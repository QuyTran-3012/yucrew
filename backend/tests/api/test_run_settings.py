from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime
from threading import Barrier

import pytest
from sqlalchemy import JSON, insert, select, update

from aegisflow.db import tables as t


def change(client, headers, key, value, *, reset=False, snapshot=None, command=None, confirmed=True):
    url = f"/api/v1/settings/{key}"
    current = snapshot or client.get(url)
    revision = current.json()["revision"]
    return client.post(
        url + ("/default" if reset else ""),
        json={"revision": revision}
        | ({} if reset else {"value": value, "realExecutionConfirmed": confirmed}),
        headers=headers
        | {"If-Match": current.headers["etag"], "Idempotency-Key": command or f"{key}-{revision}"},
    )


def ready(engine, make_project):
    from aegisflow.runtime.conformance import CASES, build_report

    now = datetime.now(UTC)
    profile = dict(
        id="claude-linux",
        cli="claude",
        version="2.1.332",
        os="linux",
        backend="docker",
        binary_sha256="a" * 64,
    )
    report = build_report([{"id": key, "status": "pass"} for key in CASES], available=True, profile=profile)
    project = make_project("settings")
    with engine.begin() as conn:
        conn.execute(
            insert(t.runtime_profile).values(
                id=profile["id"],
                cli="claude",
                cli_version=profile["version"],
                os="linux",
                backend="docker",
                binary_sha256=profile["binary_sha256"],
                status="enabled",
                report=report,
                report_digest=report["digest"],
                certified_at=now,
                enabled_at=now,
            )
        )
        conn.execute(
            insert(t.runtime_account).values(
                id="usable", provider="anthropic", kind="api_key", label="usable", status="active"
            )
        )
        conn.execute(
            insert(t.repository_profile).values(
                project_id=project,
                ref="repo",
                token_stored=True,
                token_stored_at=now,
                token_checked_at=now,
                token_result="checked",
                can_read=True,
                can_push=True,
                can_open_pr=True,
            )
        )
        conn.execute(insert(t.audit_log).values(action="backup.rehearsed", detail={}))
        conn.execute(insert(t.audit_log).values(action="github.bootstrap.token.set", detail={}))


def test_modes_share_revision_audit_applied_and_reset(client, signed_in, engine, tmp_path, make_project):
    ready(engine, make_project)
    for revision, (key, value) in enumerate(
        (
            ("execution", "claude"),
            ("github", "real"),
            ("dependencies", "on"),
            ("bootstrap", "on"),
            ("merge", "on"),
        ),
        1,
    ):
        response = change(client, signed_in, key, value)
        assert response.status_code == 200, response.text
        assert response.json()["value"]["revision"] == revision
        assert client.get("/api/v1/settings/dependencies").json()["revision"] == revision
    data = client.get("/api/v1/settings").json()
    assert data["runRevision"] == 5
    for key in ("execution", "github", "dependencies", "bootstrap", "merge"):
        detail = data["settingDetails"][key]
        assert detail["source"] == "owner"
        assert all(need["met"] for need in detail["requirements"])
        assert [service["service"] for service in detail["applied"]] == ["api", "worker", "preview"]
        assert all(not service["current"] and service["revision"] is None for service in detail["applied"])
        assert detail["changes"][0]["toValue"] in ("on", "real", "claude")
        assert detail["changes"][0]["who"]
        assert detail["changes"][0]["when"]
    from aegisflow.effective_settings import mark_applied

    with engine.begin() as conn:
        mark_applied(conn, "worker", 5)
        mark_applied(conn, "worker", 4)
    applied = client.get("/api/v1/settings/merge").json()["applied"]
    assert applied[1]["current"] is True and applied[1]["revision"] == 5
    assert change(client, signed_in, "merge", None, reset=True).status_code == 200
    assert client.get("/api/v1/settings/merge").json()["source"] == "default"
    assert client.get("/api/v1/settings/merge").json()["applied"][1]["current"] is False
    assert change(client, signed_in, "bootstrap", "off").status_code == 200
    assert change(client, signed_in, "github", "simulated").status_code == 200
    assert change(client, signed_in, "execution", "simulated").status_code == 200


@pytest.mark.parametrize(
    ("key", "value", "code"),
    (
        ("execution", "claude", "cli_not_ready"),
        ("github", "real", "repository_token_missing"),
        ("merge", "on", "merge_requires_real_github"),
        ("bootstrap", "on", "bootstrap_requires_real_github"),
    ),
)
def test_enable_requires_evidence(client, signed_in, engine, key, value, code):
    response = change(client, signed_in, key, value)
    assert response.status_code == 409
    assert response.json()["code"] == code
    with engine.connect() as conn:
        assert conn.scalar(select(t.safe_setting.c.key).where(t.safe_setting.c.key == key)) is None


@pytest.mark.parametrize(
    ("table", "values", "code"),
    (
        ("runtime_profile", {"status": "disabled"}, "cli_not_ready"),
        ("runtime_profile", {"report_digest": "b" * 64}, "cli_not_ready"),
        ("runtime_profile", {"cli_version": "changed"}, "cli_not_ready"),
        ("runtime_account", {"enabled": False}, "account_not_usable"),
        (
            "runtime_account",
            {"needs_signin_at": datetime.now(UTC), "needs_signin_code": "login_required"},
            "account_not_usable",
        ),
        ("runtime_account", {"provider": "openai", "kind": "api_key"}, "account_not_usable"),
    ),
)
def test_execution_needs_matching_usable_account_and_valid_report(
    client, signed_in, engine, tmp_path, make_project, table, values, code
):
    ready(engine, make_project)
    with engine.begin() as conn:
        conn.execute(update(getattr(t, table)).values(**values))
    response = change(client, signed_in, "execution", "claude")
    assert response.status_code == 409
    assert response.json()["code"] == code


def test_restore_and_creation_token_are_required(client, signed_in, engine, tmp_path, make_project):
    from sqlalchemy import delete

    ready(engine, make_project)
    assert change(client, signed_in, "github", "real").status_code == 200
    with engine.begin() as conn:
        conn.execute(delete(t.audit_log).where(t.audit_log.c.action == "backup.rehearsed"))
    with engine.begin() as conn:
        conn.execute(insert(t.audit_log).values(action="github.bootstrap.token.remove", detail={}))
    for key, code in (("merge", "restore_not_rehearsed"), ("bootstrap", "creation_token_missing")):
        result = change(client, signed_in, key, "on")
        assert result.status_code == 409
        assert result.json()["code"] == code
        assert change(client, signed_in, key, "off").status_code == 200


@pytest.mark.parametrize("dependent", ("merge", "bootstrap"))
@pytest.mark.parametrize("reset", (False, True))
def test_cannot_remove_github_dependency(client, signed_in, engine, tmp_path, make_project, dependent, reset):
    ready(engine, make_project)
    assert change(client, signed_in, "github", "real").status_code == 200
    assert change(client, signed_in, dependent, "on").status_code == 200
    result = change(client, signed_in, "github", "simulated", reset=reset)
    assert result.status_code == 409
    assert result.json()["code"] == f"{dependent}_requires_real_github"
    assert client.get(f"/api/v1/settings/{dependent}").json()["value"] == "on"


def test_cross_key_concurrency_stale_and_owner(client, signed_in, app):
    from aegisflow.api.security import require_actor
    from aegisflow.api.sessions import Actor

    keys = ("execution", "dependencies")
    snapshots = {key: client.get(f"/api/v1/settings/{key}") for key in keys}
    assert all(response.status_code == 200 for response in snapshots.values())
    barrier = Barrier(2, timeout=10)

    def post(key):
        barrier.wait()
        return change(
            client, signed_in, key, "simulated" if key == "execution" else "on", snapshot=snapshots[key]
        ).status_code

    with ThreadPoolExecutor(max_workers=2) as pool:
        assert sorted(pool.map(post, keys)) == [200, 412]
    assert (
        change(
            client, signed_in, "execution", "simulated", snapshot=snapshots["execution"], command="stale"
        ).status_code
        == 412
    )
    app.dependency_overrides[require_actor] = lambda: Actor(id="manager", kind="manager")
    try:
        for key in (*keys, "github", "merge", "bootstrap"):
            assert client.get(f"/api/v1/settings/{key}").status_code == 404
            assert (
                client.post(
                    f"/api/v1/settings/{key}", json={"value": "off", "revision": 0}, headers=signed_in
                ).status_code
                == 404
            )
    finally:
        app.dependency_overrides.pop(require_actor)


def test_environment_dependency_refusal_and_invalid_stored_fallback(client, signed_in, app, engine):
    app.state.settings = app.state.settings.model_copy(update={"github": "real", "merge": "on"})
    response = change(client, signed_in, "github", "simulated")
    assert response.status_code == 409
    assert response.json()["code"] == "merge_requires_real_github"
    with engine.begin() as conn:
        conn.execute(
            insert(t.safe_setting).values(key="github", value="simulated", revision=1, changed_by="owner")
        )
    data = client.get("/api/v1/settings").json()
    assert (data["execution"], data["github"], data["merge"], data["bootstrap"]) == (
        "simulated",
        "simulated",
        False,
        False,
    )
    assert data["settingDetails"]["merge"]["reason"] == "stored_settings_invalid"


def test_no_run_rows_preserves_environment(db, settings):
    from aegisflow.effective_settings import effective
    from aegisflow.settings import Settings

    configured = Settings.model_validate(
        settings.model_dump()
        | {"execution": "claude", "github": "real", "merge": "on", "bootstrap": "on", "dependencies": "on"}
    )
    current = effective(db, configured)
    for key in ("execution", "github", "merge", "bootstrap", "dependencies"):
        assert getattr(current, key) == getattr(configured, key)
    with pytest.raises(ValueError, match="merge_requires_real_github"):
        Settings.model_validate(settings.model_dump() | {"merge": "on"})


def test_both_dependents_are_named(client, signed_in, engine, tmp_path, make_project):
    ready(engine, make_project)
    for key, value in (("github", "real"), ("merge", "on"), ("bootstrap", "on")):
        assert change(client, signed_in, key, value).status_code == 200
    result = change(client, signed_in, "github", "simulated")
    assert result.status_code == 409
    assert result.json()["dependents"] == ["merge", "bootstrap"]
    assert client.get("/api/v1/settings/github").json()["value"] == "real"


@pytest.mark.parametrize("value", (None, True, 0, "invalid", {"unexpected": "value"}))
def test_invalid_run_values_and_corrupt_rows_are_safe(client, signed_in, engine, value):
    url = "/api/v1/settings/execution"
    result = change(client, signed_in, "execution", value)
    assert result.status_code == 422
    assert result.json()["code"] == "invalid_setting"
    with engine.begin() as conn:
        conn.execute(
            insert(t.safe_setting).values(
                key="execution", value=JSON.NULL if value is None else value, revision=1, changed_by="owner"
            )
        )
    detail = client.get(url).json()
    assert detail["value"] == "simulated"
    assert detail["reason"] == "stored_settings_invalid"
    assert change(client, signed_in, "execution", "simulated", command="repair-invalid").status_code == 200
    assert client.get(url).json()["reason"] is None


def test_run_setting_replay_reset_environment_and_receipt_validation(client, signed_in, engine, app):
    from aegisflow.effective_settings import mark_applied

    app.state.settings = app.state.settings.model_copy(update={"dependencies": "on"})
    url = "/api/v1/settings/dependencies"
    initial = client.get(url)
    result = change(client, signed_in, "dependencies", "off", snapshot=initial)
    assert result.status_code == 200
    assert change(client, signed_in, "dependencies", "off", snapshot=initial).json() == result.json()
    conflict = change(client, signed_in, "dependencies", "on", snapshot=initial)
    assert conflict.status_code == 409 and conflict.json()["code"] == "idempotency_conflict"
    assert change(client, signed_in, "dependencies", None, reset=True).status_code == 200
    detail = client.get(url).json()
    assert detail["source"] == "environment" and detail["value"] == "on" and detail["revision"] == 2
    assert detail["changes"][0]["fromValue"] == "off"
    assert detail["changes"][0]["toValue"] == "on"
    with engine.begin() as conn:
        for service, revision in (("unknown", 1), ("api", -1), ("api", True), ("api", 3)):
            with pytest.raises(ValueError):
                mark_applied(conn, service, revision)
        mark_applied(conn, "api", 0)
    assert client.get(url).json()["applied"][0]["revision"] == 0


def test_recent_changes_query_has_bounded_plan(engine, db, tmp_path):
    from sqlalchemy import text

    from aegisflow.api.settings_views import _run_changes_query

    query = _run_changes_query().compile(dialect=engine.dialect, compile_kwargs={"literal_binds": True})
    from aegisflow.effective_settings import RUN_KEYS, RUN_VALUES

    with engine.begin() as conn:
        conn.execute(
            insert(t.audit_log),
            tuple(
                {
                    "action": "settings.changed",
                    "detail": {
                        "key": key,
                        "revision": revision,
                        "from_value": RUN_VALUES[key][0],
                        "to_value": RUN_VALUES[key][1],
                    },
                }
                for key in RUN_KEYS
                for revision in range(1, 13)
            ),
        )
        assert len(conn.execute(_run_changes_query()).all()) == 50
        plan = tuple(conn.scalars(text("EXPLAIN (ANALYZE, BUFFERS, FORMAT TEXT) " + str(query))))
    assert any("WindowAgg" in line for line in plan)
    assert any("Execution Time" in line for line in plan)
    (tmp_path / "run-settings-query-plan.txt").write_text("\n".join(plan))


def test_run_write_keeps_existing_dependency_snapshot_lock(engine, db):
    from sqlalchemy import func

    from aegisflow.api.commands import lock_key
    from aegisflow.api.settings_views import _lock_setting

    with engine.begin() as conn:
        _lock_setting(conn, "dependencies", exclusive=True)
        with engine.begin() as other:
            assert not other.scalar(
                select(
                    func.pg_try_advisory_xact_lock_shared(lock_key("settings", "", "setting", "dependencies"))
                )
            )


def test_bootstrap_uses_storage_metadata_without_reading_worker_files(
    client, signed_in, engine, app, monkeypatch
):
    from pathlib import Path

    app.state.settings = app.state.settings.model_copy(update={"github": "real"})
    with engine.begin() as conn:
        conn.execute(insert(t.audit_log).values(action="github.bootstrap.token.set", detail={}))

    def forbidden_stat(path):
        raise AssertionError("API must use storage metadata")

    monkeypatch.setattr(Path, "is_file", forbidden_stat)
    assert change(client, signed_in, "bootstrap", "on").status_code == 200
    assert change(client, signed_in, "bootstrap", "off").status_code == 200
    with engine.begin() as conn:
        conn.execute(insert(t.audit_log).values(action="github.bootstrap.token.remove", detail={}))
    response = change(client, signed_in, "bootstrap", "on")
    assert response.status_code == 409
    assert response.json()["code"] == "creation_token_missing"


@pytest.mark.parametrize("field,value", (("version", "changed"), ("sha256", "b" * 64), ("path_found", False)))
def test_known_binary_changes_invalidate_execution_report(
    client, signed_in, engine, make_project, field, value
):
    ready(engine, make_project)
    probe = {
        "profile_id": "claude-linux",
        "path_found": True,
        "sha256": "a" * 64,
        "version": "2.1.332",
        "checked_at": datetime.now(UTC),
    }
    probe[field] = value
    with engine.begin() as conn:
        conn.execute(insert(t.runtime_probe).values(**probe))
    response = change(client, signed_in, "execution", "claude")
    assert response.status_code == 409
    assert response.json()["code"] == "cli_not_ready"


@pytest.mark.parametrize(
    ("values", "status"),
    (
        ({"token_result": "simulated"}, 200),
        ({"token_result": "not_checked", "token_checked_at": None}, 200),
        ({"token_stored": False, "token_stored_at": None, "token_result": "removed"}, 409),
        ({"can_push": False}, 409),
    ),
)
def test_real_github_opens_from_a_token_stored_while_simulated(
    client, signed_in, engine, make_project, values, status
):
    ready(engine, make_project)
    with engine.begin() as conn:
        conn.execute(update(t.repository_profile).values(**values))
    response = change(client, signed_in, "github", "real")
    assert response.status_code == status, response.text


def test_real_execution_requires_explicit_confirmation(client, signed_in, engine, make_project):
    ready(engine, make_project)
    response = change(client, signed_in, "execution", "claude", confirmed=False)
    assert response.status_code == 409
    assert response.json()["code"] == "real_execution_confirmation_required"
    assert change(client, signed_in, "execution", "claude", command="confirmed").status_code == 200
    with engine.connect() as conn:
        row = (
            conn.execute(select(t.audit_log).where(t.audit_log.c.action == "settings.changed"))
            .mappings()
            .one()
        )
        assert row["detail"]["real_execution_confirmed"] is True
        assert row["actor_id"] is not None
        assert row["at"] is not None


def test_reset_cannot_enable_real_execution_without_confirmation(client, signed_in, app, engine):
    app.state.settings = app.state.settings.model_copy(update={"execution": "claude"})
    with engine.begin() as conn:
        conn.execute(
            insert(t.safe_setting).values(key="execution", value="simulated", revision=1, changed_by="owner")
        )
    result = change(client, signed_in, "execution", None, reset=True)
    assert result.status_code == 409
    assert result.json()["code"] == "real_execution_confirmation_required"
    assert client.get("/api/v1/settings/execution").json()["value"] == "simulated"
