from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import delete, insert, select

from aegisflow.db import tables as t
from aegisflow.db.engine import etag_of
from aegisflow.orchestration.health import beat
from aegisflow.runtime.gates import profile_reasons
from tests.api.test_agent_activation import ready as ready
from tests.orchestration.conftest import expanded_stage


def test_runtime_requires_session(client):
    assert client.get("/api/v1/runtime").status_code == 401


def test_runtime_profiles_without_rows(client, signed_in):
    response = client.get("/api/v1/runtime")
    assert response.status_code == 200
    body = response.json()
    certifiable = {"claude-linux", "codex-linux"}
    profiles = [item for item in body["profiles"] if item["id"] in certifiable]
    assert len(profiles) == 2
    for profile in profiles:
        assert profile["status"] == "blocked"
        assert profile["lockReasons"] == ["not_certified", "probe_stale"]
        assert profile["installedVersion"] is None
    others = [item for item in body["profiles"] if item["id"] not in certifiable]
    assert others and all(item["lockReasons"] == ["not_supported"] for item in others)
    assert body["slots"] == {"inUse": None, "limit": 3}


def test_revoked_account_and_stale_probe_are_read_only(client, signed_in, engine):
    now = datetime.now(UTC)
    with engine.begin() as conn:
        conn.execute(
            insert(t.runtime_account).values(
                id="a", provider="claude", label="Test", status="revoked", revoked_at=now
            )
        )
        conn.execute(
            insert(t.runtime_probe).values(
                profile_id="claude-linux",
                path_found=True,
                checked_at=now - timedelta(minutes=31),
                reason="binary_changed",
            )
        )
        before = conn.execute(select(t.runtime_probe)).all()
    response = client.get("/api/v1/runtime")
    assert response.status_code == 200
    result = response.json()
    profile = next(item for item in result["profiles"] if item["id"] == "claude-linux")
    assert profile["lockReasons"] == ["not_certified", "probe_stale"]
    assert result["accounts"][0]["status"] == "revoked"
    assert result["accounts"][0]["revokedAt"] is not None
    assert "epoch" not in response.text and "data_dir" not in response.text and "token" not in response.text
    with engine.connect() as conn:
        assert conn.execute(select(t.runtime_probe)).all() == before


def test_shared_reasons_keep_order():
    profile = {"report": None, "report_digest": None, "certified_at": None, "status": "disabled"}
    assert profile_reasons(profile, paused=True) == ("service_paused", "not_certified", "disabled")
    profile["status"] = "certified"
    assert profile_reasons(profile) == ("not_certified", "not_enabled")
    profile.update(report={}, report_digest="digest", certified_at="date", status="enabled")
    assert profile_reasons(profile) == ()


def add_profile(conn, status="enabled"):
    conn.execute(
        insert(t.runtime_profile).values(
            id="claude-linux",
            cli="claude",
            cli_version="2.1.332",
            os="linux",
            backend="docker",
            binary_sha256="a" * 64,
            status=status,
            report={},
            report_digest="b" * 64,
            certified_at=datetime.now(UTC),
        )
    )


@pytest.mark.parametrize(
    ("status", "version", "reason", "expected"),
    [
        ("enabled", "2.1.332", None, []),
        ("enabled", "2.1.333", None, ["cli_version_unknown"]),
        ("enabled", "99.0.0", None, ["cli_version_unknown"]),
        ("enabled", None, "binary_changed", ["binary_changed"]),
        ("enabled", None, "not_found", ["not_found"]),
        ("enabled", None, "binary_unsafe", ["binary_unsafe"]),
        ("enabled", None, "version_failed", ["version_failed"]),
        ("enabled", None, "not_configured", ["not_configured"]),
        ("disabled", "2.1.332", None, ["disabled"]),
        ("certified", "2.1.332", None, ["not_enabled"]),
        ("certified", None, "binary_changed", ["not_enabled", "binary_changed"]),
    ],
)
def test_every_lock_reason_is_visible(client, signed_in, engine, db, status, version, reason, expected):
    with engine.begin() as conn:
        add_profile(conn, status)
        conn.execute(
            insert(t.runtime_probe).values(
                profile_id="claude-linux",
                path_found=True,
                version=version,
                reason=reason,
                checked_at=datetime.now(UTC),
            )
        )
        conn.execute(delete(t.service_state))
        conn.execute(insert(t.service_state).values(paused=status == "disabled"))
    profile = client.get("/api/v1/runtime").json()["profiles"][0]
    assert profile["id"] == "claude-linux"
    paused = ["service_paused"] if status == "disabled" else []
    assert profile["lockReasons"] == paused + expected


def test_slots_are_known_only_while_a_worker_lives(client, signed_in, engine):
    assert client.get("/api/v1/runtime").json()["slots"]["inUse"] is None
    with engine.begin() as conn:
        beat(conn, "w")
    assert client.get("/api/v1/runtime").json()["slots"]["inUse"] == 0


def test_runtime_exposes_routes_and_unknown_quota(client, signed_in):
    body = client.get("/api/v1/runtime").json()
    assert body["routes"]
    assert body["roles"] == []
    assert all(route["cli"] and route["model"] for route in body["routes"])
    assert {item["cli"] for item in body["quota"]} >= {"claude", "codex"}
    assert all(item["state"] == "unknown" for item in body["quota"])
    assert all(
        "account" in item and "reason" in item and "fallbackCli" not in item for item in body["routes"]
    )


def test_runtime_account_usage_and_last_run_are_loaded_for_multiple_accounts(
    client, app, signed_in, engine, member_project, seed_gate
):
    from sqlalchemy import update

    project = member_project("runtime accounts")
    seed_gate(project)
    now = datetime.now(UTC)
    with engine.begin() as conn:
        conn.execute(
            insert(t.runtime_account).values(
                id="configured-codex", provider="openai", label="Configured", status="active"
            )
        )
        conn.execute(
            insert(t.runtime_account).values(
                id="unused-codex", provider="openai", label="Unused", status="active"
            )
        )
        conn.execute(
            insert(t.runtime_profile).values(
                id="codex-linux",
                cli="codex",
                cli_version="test",
                os="linux",
                backend="test",
                binary_sha256="a" * 64,
                status="enabled",
                report={},
                report_digest="b" * 64,
                certified_at=now,
                enabled_at=now,
            )
        )
        attempt = conn.execute(select(t.attempt).where(t.attempt.c.project_id == project).limit(1)).one()
        conn.execute(update(t.attempt).where(t.attempt.c.id == attempt.id).values(ended_at=now))
        conn.execute(
            insert(t.runtime_attempt).values(
                project_id=project,
                attempt_id=attempt.id,
                profile_id="codex-linux",
                account_id="configured-codex",
                container_name="runtime-account-last-run",
                extinction="confirmed",
                closed_at=now,
            )
        )
    app.state.settings = app.state.settings.model_copy(update={"codex_account": "configured-codex"})
    body = client.get("/api/v1/runtime").json()
    configured = next(account for account in body["accounts"] if account["id"] == "configured-codex")
    unused = next(account for account in body["accounts"] if account["id"] == "unused-codex")
    assert configured["usedBy"] == ["codex"] and configured["lastRunAt"] is not None
    assert unused["usedBy"] == [] and unused["lastRunAt"] is None


@pytest.mark.parametrize(
    ("exhausted", "succeeded", "expected"),
    [
        (None, None, "unknown"),
        (timedelta(hours=6), None, "unknown"),
        (timedelta(hours=6, microseconds=-1), None, "exhausted"),
        (None, timedelta(hours=6), "unknown"),
        (None, timedelta(hours=6, microseconds=-1), "ok"),
        (timedelta(minutes=2), timedelta(minutes=1), "ok"),
        (timedelta(minutes=1), timedelta(minutes=2), "exhausted"),
    ],
)
def test_quota_age_and_latest_event(exhausted, succeeded, expected):
    from aegisflow.api.runtime_views import quota_state

    now = datetime.now(UTC)
    assert (
        quota_state(now, now - exhausted if exhausted else None, now - succeeded if succeeded else None)
        == expected
    )


def test_quota_ignores_running_attempt(client, signed_in, member_project, seed_gate, engine):
    from sqlalchemy import update

    project = member_project("Quota")
    seed_gate(project)
    with engine.begin() as conn:
        conn.execute(
            update(t.attempt)
            .where(t.attempt.c.project_id == project)
            .values(cli="codex", error_kind="quota", ended_at=None)
        )
    row = next(item for item in client.get("/api/v1/runtime").json()["quota"] if item["cli"] == "codex")
    assert row["state"] == "unknown"
    assert row["lastExhaustedAt"] is None


def test_quota_reports_ended_attempts(client, signed_in, member_project, seed_gate, engine):
    from sqlalchemy import func, update

    project = member_project("Quota history")
    seed_gate(project)
    with engine.begin() as conn:
        conn.execute(
            update(t.attempt)
            .where(t.attempt.c.project_id == project)
            .values(cli="codex", error_kind="quota", ended_at=func.clock_timestamp())
        )
    result = next(item for item in client.get("/api/v1/runtime").json()["quota"] if item["cli"] == "codex")
    assert result["state"] == "exhausted"
    assert result["lastExhaustedAt"] is not None
    with engine.begin() as conn:
        conn.execute(update(t.attempt).where(t.attempt.c.project_id == project).values(error_kind=None))
        # Lượt bị hủy cũng không có lỗi, nhưng không phải là chạy xong.
        conn.execute(
            update(t.stage_run).where(t.stage_run.c.project_id == project).values(status="cancelled")
        )
    result = next(item for item in client.get("/api/v1/runtime").json()["quota"] if item["cli"] == "codex")
    assert result["state"] == "unknown" and result["lastSucceededAt"] is None

    with engine.begin() as conn:
        conn.execute(
            update(t.stage_run).where(t.stage_run.c.project_id == project).values(status="succeeded")
        )
    result = next(item for item in client.get("/api/v1/runtime").json()["quota"] if item["cli"] == "codex")
    assert result["state"] == "ok"
    assert result["lastSucceededAt"] is not None


def _certified_report(cli="claude"):
    from aegisflow.runtime.conformance import CASES, CODEX_CASES, EXCEPTIONS, build_report

    profile_id = f"{cli}-linux"
    cases = [
        {"id": case_id, "status": "pass", "reason": "passed"}
        for case_id in (CODEX_CASES if cli == "codex" else CASES)
    ]
    report = build_report(
        cases,
        available=True,
        profile={
            "id": profile_id,
            "cli": cli,
            "version": "2.1.332" if cli == "claude" else "0.64.0",
            "os": "linux",
            "backend": "docker",
            "binary_sha256": "a" * 64,
        },
    )
    if cli == "codex":
        report["exceptions"] = list(EXCEPTIONS[profile_id])
    return report


def test_runtime_profile_view_exposes_report_recheck_and_running_count(client, signed_in, engine):
    now = datetime.now(UTC)
    report = _certified_report()
    with engine.begin() as conn:
        conn.execute(
            insert(t.runtime_profile).values(
                id="claude-linux",
                cli="claude",
                cli_version="2.1.332",
                os="linux",
                backend="docker",
                binary_sha256="a" * 64,
                status="certified",
                report=report,
                report_digest=report["digest"],
                certified_at=now,
            )
        )
        conn.execute(
            insert(t.runtime_probe).values(
                profile_id="claude-linux",
                path_found=True,
                sha256="c" * 64,
                version="2.1.333",
                checked_at=now,
            )
        )
    profile = next(
        item for item in client.get("/api/v1/runtime").json()["profiles"] if item["id"] == "claude-linux"
    )
    assert profile["recheckNeeded"] is True
    assert profile["runningStages"] == 0
    assert profile["report"]["status"] == "certified"
    assert profile["report"]["version"] == "2.1.332"
    assert profile["report"]["cases"][0] == {
        "name": "secrets-not-in-sandbox",
        "result": "pass",
        "reasonCode": "passed",
    }
    assert profile["etag"] == etag_of("claude-linux", profile["revision"])


def test_runtime_profile_enable_disable_use_revision_idempotency_and_actor_audit(
    client, signed_in, engine, owner
):
    now = datetime.now(UTC)
    report = _certified_report()
    with engine.begin() as conn:
        conn.execute(
            insert(t.runtime_profile).values(
                id="claude-linux",
                cli="claude",
                cli_version="2.1.332",
                os="linux",
                backend="docker",
                binary_sha256="a" * 64,
                status="certified",
                report=report,
                report_digest=report["digest"],
                certified_at=now,
            )
        )
        conn.execute(
            insert(t.runtime_probe).values(
                profile_id="claude-linux",
                path_found=True,
                sha256="a" * 64,
                version="2.1.332",
                checked_at=now,
            )
        )
    path = "/api/v1/runtime/profiles/claude-linux"
    headers = signed_in | {"If-Match": etag_of("claude-linux", 1), "Idempotency-Key": "runtime-enable"}
    enabled = client.post(
        path + "/enable", json={"revision": 1, "acceptTerms": True, "acceptExceptions": []}, headers=headers
    )
    assert enabled.status_code == 200
    assert enabled.json()["value"]["revision"] == 2
    replay = client.post(
        path + "/enable", json={"revision": 1, "acceptTerms": True, "acceptExceptions": []}, headers=headers
    )
    assert replay.status_code == 200 and replay.json() == enabled.json()
    conflict = client.post(
        path + "/enable", json={"revision": 1, "acceptTerms": False, "acceptExceptions": []}, headers=headers
    )
    assert conflict.status_code == 409 and conflict.json()["code"] == "idempotency_conflict"
    with engine.connect() as conn:
        assert (
            conn.scalar(select(t.runtime_profile.c.status).where(t.runtime_profile.c.id == "claude-linux"))
            == "enabled"
        )
        audit = (
            conn.execute(select(t.audit_log).where(t.audit_log.c.action == "runtime.enable")).mappings().one()
        )
        assert audit["actor_id"] == owner
    disabled = client.post(
        path + "/disable",
        json={"revision": 2},
        headers=signed_in | {"If-Match": etag_of("claude-linux", 2), "Idempotency-Key": "runtime-disable"},
    )
    assert disabled.status_code == 200
    assert disabled.json()["value"]["revision"] == 3
    with engine.connect() as conn:
        assert (
            conn.scalar(select(t.runtime_profile.c.status).where(t.runtime_profile.c.id == "claude-linux"))
            == "disabled"
        )


@pytest.mark.parametrize(
    ("profile_status", "probe_version", "accept_terms", "accept_exceptions", "expected"),
    [
        ("blocked", "2.1.332", True, [], "profile_not_certified"),
        ("certified", "2.1.332", False, [], "terms_not_accepted"),
        ("certified", "2.1.333", True, [], "version_changed"),
        ("certified", "2.1.332", True, ["unlisted"], "exceptions_not_accepted"),
    ],
)
def test_runtime_profile_enable_refusals_are_explicit(
    client, signed_in, engine, profile_status, probe_version, accept_terms, accept_exceptions, expected
):
    now = datetime.now(UTC)
    report = _certified_report()
    with engine.begin() as conn:
        conn.execute(
            insert(t.runtime_profile).values(
                id="claude-linux",
                cli="claude",
                cli_version="2.1.332",
                os="linux",
                backend="docker",
                binary_sha256="a" * 64,
                status=profile_status,
                report=report if profile_status != "blocked" else None,
                report_digest=report["digest"] if profile_status != "blocked" else None,
                certified_at=now if profile_status != "blocked" else None,
            )
        )
        conn.execute(
            insert(t.runtime_probe).values(
                profile_id="claude-linux",
                path_found=True,
                sha256="a" * 64,
                version=probe_version,
                checked_at=now,
            )
        )
    response = client.post(
        "/api/v1/runtime/profiles/claude-linux/enable",
        json={"revision": 1, "acceptTerms": accept_terms, "acceptExceptions": accept_exceptions},
        headers=signed_in | {"If-Match": etag_of("claude-linux", 1), "Idempotency-Key": "runtime-refusal"},
    )
    assert response.status_code == 422
    assert response.json()["reasons"] == [expected]
    with engine.connect() as conn:
        assert (
            conn.scalar(select(t.runtime_profile.c.status).where(t.runtime_profile.c.id == "claude-linux"))
            == profile_status
        )


def test_runtime_profile_concurrent_enables_serialize_by_revision(client, signed_in, engine):
    from concurrent.futures import ThreadPoolExecutor

    now = datetime.now(UTC)
    report = _certified_report()
    with engine.begin() as conn:
        conn.execute(
            insert(t.runtime_profile).values(
                id="claude-linux",
                cli="claude",
                cli_version="2.1.332",
                os="linux",
                backend="docker",
                binary_sha256="a" * 64,
                status="certified",
                report=report,
                report_digest=report["digest"],
                certified_at=now,
            )
        )
        conn.execute(
            insert(t.runtime_probe).values(
                profile_id="claude-linux",
                path_found=True,
                sha256="a" * 64,
                version="2.1.332",
                checked_at=now,
            )
        )

    def enable(key):
        return client.post(
            "/api/v1/runtime/profiles/claude-linux/enable",
            json={"revision": 1, "acceptTerms": True, "acceptExceptions": []},
            headers=signed_in | {"If-Match": etag_of("claude-linux", 1), "Idempotency-Key": key},
        )

    with ThreadPoolExecutor(max_workers=2) as executor:
        responses = tuple(executor.map(enable, ("enable-race-one", "enable-race-two")))
    assert sorted(response.status_code for response in responses) == [200, 412]


def test_runtime_profile_enable_requires_current_revision(client, signed_in, engine):
    with engine.begin() as conn:
        conn.execute(
            insert(t.runtime_profile).values(
                id="claude-linux",
                cli="claude",
                cli_version="2.1.332",
                os="linux",
                backend="docker",
                binary_sha256="a" * 64,
                status="blocked",
            )
        )
    response = client.post(
        "/api/v1/runtime/profiles/claude-linux/enable",
        json={"revision": 1, "acceptTerms": True, "acceptExceptions": []},
        headers=signed_in | {"Idempotency-Key": "runtime-no-match"},
    )
    assert response.status_code == 428


def test_runtime_profile_routes_deny_non_owner(client, signed_in, app, owner):
    from aegisflow.api.security import require_actor
    from aegisflow.api.sessions import Actor

    app.dependency_overrides[require_actor] = lambda: Actor(id=owner, kind="manager")
    response = client.post(
        "/api/v1/runtime/profiles/claude-linux/disable",
        json={"revision": 1},
        headers=signed_in | {"If-Match": etag_of("claude-linux", 1), "Idempotency-Key": "runtime-manager"},
    )
    assert response.status_code == 404


def test_runtime_is_owner_only(client, app, signed_in):
    from aegisflow.api.security import require_actor
    from aegisflow.api.sessions import Actor

    app.dependency_overrides[require_actor] = lambda: Actor(id="manager", kind="manager")
    try:
        assert client.get("/api/v1/runtime").status_code == 404
    finally:
        app.dependency_overrides.clear()


def test_runtime_reports_empty_running_list(client, signed_in):
    body = client.get("/api/v1/runtime").json()
    assert body["running"] == []
    assert body["runningTotal"] == 0


def test_running_attempts_are_ordered_capped_and_counted(
    client, signed_in, engine, member_project, seed_gate
):
    projects = [member_project("First"), member_project("Second")]
    for project in projects:
        seed_gate(project)
    now = datetime.now(UTC)
    with engine.begin() as conn:
        for index in range(52):
            project = projects[index % 2]
            original = conn.execute(select(t.attempt).where(t.attempt.c.project_id == project)).first()
            assert original is not None
            conn.execute(
                insert(t.attempt).values(
                    project_id=project,
                    id=f"open-{index}",
                    stage_run_id=original.stage_run_id,
                    request_id=original.request_id,
                    generation=100 + index,
                    policy_epoch=1,
                    started_at=now + timedelta(seconds=index),
                    cli="claude",
                    model="example",
                )
            )
    body = client.get("/api/v1/runtime").json()
    assert body["runningTotal"] == 52
    assert len(body["running"]) == 50
    assert {row["projectId"] for row in body["running"]} == set(projects)
    assert [row["startedAt"] for row in body["running"]] == sorted(
        row["startedAt"] for row in body["running"]
    )
    assert all(
        set(row)
        == {
            "projectId",
            "projectName",
            "requestKey",
            "stageId",
            "taskKey",
            "cli",
            "model",
            "accountLabel",
            "startedAt",
            "heartbeatAt",
        }
        for row in body["running"]
    )


def test_real_runtime_route_uses_active_account(client, app, signed_in, engine):
    from tests.api.test_gate_scope import profile

    profile(engine, "claude")
    now = datetime.now(UTC)
    app.state.settings = app.state.settings.model_copy(update={"execution": "claude"})
    model = app.state.settings.model_for("claude", "strong")
    with engine.begin() as conn:
        conn.execute(
            insert(t.runtime_account).values(
                id="route-test", provider="anthropic", label="Route", status="active"
            )
        )
        conn.execute(
            insert(t.runtime_account_model).values(
                allowed=True,
                account_id="route-test",
                model=model,
                status="available",
                source="fake",
                checked_at=now,
            )
        )
    registry = app.state.registry
    stage, _ = expanded_stage("planner", registry=registry)
    route = next(r for r in client.get("/api/v1/runtime").json()["routes"] if r["id"] == stage)
    assert route["cli"] == "claude"
    assert route["account"]["label"] == "Route"


def test_real_runtime_uses_codex_model_without_binary_path(client, app, signed_in, engine):
    from tests.api.test_gate_scope import profile

    profile(engine, "codex")
    app.state.settings = app.state.settings.model_copy(
        update={"execution": "claude", "codex_path": None, "codex_model_strong": "fake-strong"}
    )
    with engine.begin() as conn:
        conn.execute(
            insert(t.runtime_account).values(
                id="codex-route", provider="openai", label="Codex", status="active"
            )
        )
        conn.execute(
            insert(t.runtime_account_model).values(
                allowed=True,
                account_id="codex-route",
                model="fake-strong",
                status="available",
                source="fake",
                checked_at=datetime.now(UTC),
            )
        )
    stage, _ = expanded_stage("planner", registry=app.state.registry)
    route = next(r for r in client.get("/api/v1/runtime").json()["routes"] if r["id"] == stage)
    assert route["cli"] == "codex"
    assert route["account"]["label"] == "Codex"


def test_roles_report_account_selection_and_quota(client, app, signed_in, engine):
    from datetime import timedelta

    from tests.api.test_gate_scope import profile

    profile(engine, "claude")
    now = datetime.now(UTC)
    due = now + timedelta(hours=1)
    app.state.settings = app.state.settings.model_copy(update={"execution": "claude"})
    strong = app.state.settings.model_for("claude", "strong")
    cheap = app.state.settings.model_for("claude", "cheap")
    with engine.begin() as conn:
        for name, position, exhausted in (("first", 0, True), ("second", 1, False)):
            conn.execute(
                insert(t.runtime_account).values(
                    id=name,
                    provider="anthropic",
                    label=name,
                    status="active",
                    position=position,
                    quota_exhausted_at=now if exhausted else None,
                    next_try_at=due if exhausted else None,
                )
            )
            conn.execute(
                insert(t.runtime_account_model).values(
                    allowed=True,
                    account_id=name,
                    model=cheap,
                    status="available",
                    source="fake",
                    checked_at=now,
                )
            )
        if strong != cheap:
            conn.execute(
                insert(t.runtime_account_model).values(
                    allowed=True,
                    account_id="first",
                    model=strong,
                    status="available",
                    source="fake",
                    checked_at=now,
                )
            )
    roles = {row["role"]: row for row in client.get("/api/v1/runtime").json()["roles"]}
    analyst = roles["analyst"]["choices"][0]
    assert analyst["account"] == {"id": "second", "label": "second"}
    assert analyst["skipped"][0] == {
        "account": {"id": "first", "label": "first"},
        "cli": "claude",
        "code": "quota",
    }
    assert [item["tier"] for item in roles["developer"]["choices"]] == ["cheap", "strong"]
    assert roles["developer"]["order"][0] == "codex"
    with engine.begin() as conn:
        conn.execute(
            t.runtime_account.update()
            .where(t.runtime_account.c.id == "second")
            .values(
                quota_exhausted_at=now,
                next_try_at=due,
            )
        )
    analyst = next(row for row in client.get("/api/v1/runtime").json()["roles"] if row["role"] == "analyst")[
        "choices"
    ][0]
    assert analyst["reason"] == "quota" and analyst["nextTryAt"] is not None
    assert any(item["cli"] == "codex" and item["code"] == "cli_not_allowed" for item in analyst["skipped"])
    if strong != cheap:
        planner = next(
            row for row in client.get("/api/v1/runtime").json()["roles"] if row["role"] == "planner"
        )["choices"][0]
        assert any(item["code"] == "model_not_checked" for item in planner["skipped"])


def test_roles_follow_approved_version_and_rollback(client, signed_in, app, engine, ready):
    from tests.api.test_agent_activation import activate, registry_command

    _, base = ready
    app.state.settings = app.state.settings.model_copy(update={"execution": "claude"})
    before = client.get("/api/v1/runtime").json()
    old = {row["role"]: row for row in before["roles"]}
    role = "planner"
    order = list(reversed(old[role]["order"]))
    tier = "cheap" if old[role]["level"] != "cheap" else "strong"
    stage = next(k for k, s in app.state.registry.stages.items() if s.kind == "llm" and s.role == role)
    assert registry_command(client, signed_in, "use-installed", confirmUnevaluated=True).status_code == 200
    created = client.post(
        "/api/v1/agent-drafts",
        json={"stageId": stage, "changes": {"cli_order": {role: order}, "model_tier": {role: tier}}},
        headers=signed_in | {"Idempotency-Key": "runtime-create"},
    )
    assert created.status_code == 200
    url = "/api/v1/agent-drafts/" + created.json()["value"]["id"]
    draft = client.get(url)
    assert (
        client.post(
            url + "/check",
            json={"revision": draft.json()["revision"]},
            headers=signed_in | {"Idempotency-Key": "runtime-check", "If-Match": draft.headers["etag"]},
        ).status_code
        == 200
    )
    draft = client.get(url)
    assert activate(client, signed_in, url, draft, pointer=1).status_code == 200
    result = client.get("/api/v1/runtime").json()
    current = {row["role"]: row for row in result["roles"]}
    assert result["rolesProblem"] is None
    assert current[role]["order"] == order and current[role]["level"] == tier
    assert {k: v for k, v in current.items() if k != role} == {k: v for k, v in old.items() if k != role}
    assert registry_command(client, signed_in, "rollback", 2, version=base.version).status_code == 200
    assert client.get("/api/v1/runtime").json()["roles"] == before["roles"]


def test_roles_snapshot_error_preserves_accounts(client, signed_in, app, engine, ready, owner):

    _, base = ready
    app.state.settings = app.state.settings.model_copy(update={"execution": "claude"})
    with engine.begin() as conn:
        conn.execute(
            insert(t.runtime_account).values(
                id="route-account", provider="anthropic", label="Account", status="active"
            )
        )
        conn.execute(
            insert(t.agent_snapshot).values(
                version="f" * 64,
                base_version=base.version,
                content={},
                content_digest="a" * 64,
                subject={},
                origin="edited",
            )
        )
        conn.execute(
            insert(t.evaluation_version).values(
                scope="global",
                revision=1,
                subject_version="f" * 64,
                subject={},
                action="activate",
                profile="test",
                reason="test",
                actor_id=owner,
                command_key="runtime",
            )
        )
    body = client.get("/api/v1/runtime").json()
    assert body["roles"] == [] and body["rolesProblem"] == "snapshot_corrupt"
    assert body["accounts"][0]["label"] == "Account"


def test_roles_without_bundle_use_installed_registry(client, signed_in, app):
    app.state.agent_bundle = None
    app.state.settings = app.state.settings.model_copy(update={"execution": "claude"})
    body = client.get("/api/v1/runtime").json()
    assert body["rolesProblem"] is None
    assert {r["role"]: r["order"] for r in body["roles"]} == {
        role: list(rule.cli) for role, rule in app.state.registry.route_rules.roles.items()
    }
