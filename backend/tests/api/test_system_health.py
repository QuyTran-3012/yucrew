from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import insert, select, update

from aegisflow.db import tables as t
from tests.api.test_bootstrap_link import finished as finished


def test_system_health_lists_groups_and_scopes_projects(client, signed_in, member_project, make_project):
    visible = member_project("Visible health")
    hidden = make_project("Hidden health")
    response = client.get("/api/v1/system-health")
    assert response.status_code == 200
    body = response.json()
    assert body["checkedAt"]
    assert {group["id"] for group in body["groups"]} == {
        "workflow",
        "approvals",
        "cost",
        "github",
        "templates",
        "cli",
        "sandbox",
        "rules_skills",
        "evaluation",
        "knowledge",
        "quality",
    }
    assert hidden not in response.text
    assert client.get("/api/v1/system-health", params={"projectId": hidden}).status_code == 404
    assert client.get("/api/v1/system-health", params={"projectId": visible}).status_code == 200


def test_failed_group_is_isolated_and_does_not_expose_exception(
    client, signed_in, member_project, monkeypatch, caplog
):
    from aegisflow.api import system_health

    member_project("Health")
    original = system_health.GROUPS

    def fail(*args):
        raise RuntimeError("sk-" + "secret")

    monkeypatch.setattr(system_health, "GROUPS", (("workflow", "system", "/requests", fail), *original[1:]))
    response = client.get("/api/v1/system-health")
    assert response.status_code == 200
    groups = {row["id"]: row for row in response.json()["groups"]}
    assert groups["workflow"]["state"] == "no_data"
    assert groups["workflow"]["reasonCode"] == "source_unavailable"
    assert groups["approvals"]["state"] == "ok"
    assert "sk-" + "secret" not in response.text + caplog.text
    assert "RuntimeError" in caplog.text
    order = {"down": 0, "attention": 1, "no_data": 2, "ok": 3}
    states = [order[row["state"]] for row in response.json()["groups"]]
    assert states == sorted(states)


def test_cost_matches_portfolio(client, signed_in, member_project):
    project = member_project("Cost health")
    portfolio = client.get("/api/v1/portfolio").json()["projects"][0]
    response = client.get("/api/v1/system-health", params={"projectId": project})
    cost = next(group for group in response.json()["groups"] if group["id"] == "cost")
    assert cost["params"]["percent"] == portfolio["tokensToday"] * 100 / portfolio["dailyLimit"]


def test_limits_follow_live_budget_policy(client, signed_in, member_project, engine, owner):
    from sqlalchemy import insert

    from aegisflow.db import tables

    project = member_project("Budget health")
    with engine.begin() as conn:
        conn.execute(
            insert(tables.budget_policy).values(
                project_id=project,
                revision=1,
                day_tokens=12345,
                alert_percent=73,
                reason="test",
                actor_id=owner,
            )
        )
    body = client.get("/api/v1/system-health", params={"projectId": project}).json()
    assert body["limits"]["projectDayTokensMin"] == 12345
    assert body["limits"]["projectDayTokensMax"] == 12345


def test_health_openapi_has_typed_response(client):
    schema = client.app.openapi()
    response = schema["paths"]["/api/v1/system-health"]["get"]["responses"]["200"]
    assert response["content"]["application/json"]["schema"]["$ref"].endswith("/SystemHealth")


def test_cost_does_not_build_portfolio(client, signed_in, member_project, monkeypatch):
    from aegisflow.api import portfolio

    project = member_project("Scoped cost")

    def fail(*args):
        raise AssertionError("portfolio snapshot used")

    monkeypatch.setattr(portfolio, "_snapshot", fail)
    response = client.get("/api/v1/system-health", params={"projectId": project})
    group = next(row for row in response.json()["groups"] if row["id"] == "cost")
    assert group["reasonCode"] != "source_unavailable"


@pytest.mark.parametrize(
    "case,expected",
    [
        ("none", "no_binding"),
        ("ok", "ready"),
        ("last_failed", "operation_failed"),
        ("error", "operation_failed"),
        ("three_failed", "operations_failed"),
        ("archived", "no_binding"),
    ],
)
def test_github_cases(client, signed_in, member_project, bind_repository, engine, case, expected):
    project = member_project("Git health")
    now = datetime.now(UTC)
    if case != "none":
        repo = bind_repository(project)
        with engine.begin() as conn:
            conn.execute(
                update(t.repository_binding)
                .where(t.repository_binding.c.project_id == project)
                .values(
                    checked_at=now,
                    error_code="failed" if case == "error" else None,
                    archived_at=now if case == "archived" else None,
                )
            )
            for i in range(3 if case == "three_failed" else (1 if case == "last_failed" else 0)):
                conn.execute(
                    insert(t.repository_operation).values(
                        project_id=project,
                        id=str(i),
                        repository_id=repo,
                        action="sync",
                        status="failed",
                        epoch=0,
                        finished_at=now - timedelta(seconds=i),
                    )
                )
    group = next(
        g
        for g in client.get("/api/v1/system-health", params={"projectId": project}).json()["groups"]
        if g["id"] == "github"
    )
    assert group["reasonCode"] == expected
    if case == "ok":
        assert datetime.fromisoformat(group["params"]["lastCheckedAt"].replace("Z", "+00:00")) == now


@pytest.mark.parametrize("case,expected", [("none", 0), ("open", 2), ("closed", 0)])
def test_approval_cases(client, signed_in, member_project, seed_gate, engine, case, expected):
    project = member_project("Approval health")
    if case != "none":
        seed_gate(project)
        if case == "open":
            seed_gate(project)
        else:
            with engine.begin() as conn:
                conn.execute(
                    update(t.request).where(t.request.c.project_id == project).values(status="cancelled")
                )
    group = next(
        g
        for g in client.get("/api/v1/system-health", params={"projectId": project}).json()["groups"]
        if g["id"] == "approvals"
    )
    assert group["params"].get("count", 0) == expected
    if expected:
        with engine.connect() as conn:
            from sqlalchemy import func

            oldest = conn.scalar(select(func.min(t.gate.c.opened_at)).where(t.gate.c.project_id == project))
        assert datetime.fromisoformat(group["params"]["oldestAt"].replace("Z", "+00:00")) == oldest


def test_decided_gate_of_a_failed_request_is_not_waiting(
    client, signed_in, member_project, seed_gate, engine, owner
):
    project = member_project("Decided gate")
    gate = seed_gate(project)
    with engine.begin() as conn:
        row = conn.execute(select(t.gate).where(t.gate.c.gate_run_id == gate.gate_run_id)).one()
        conn.execute(
            insert(t.approval).values(
                project_id=project,
                id="approval",
                request_id=row.request_id,
                gate_run_id=row.gate_run_id,
                gate=row.kind,
                target_id=row.request_id,
                revision=1,
                digest=gate.digest,
                decision="approved",
                actor_id=owner,
            )
        )
        conn.execute(update(t.request).where(t.request.c.project_id == project).values(status="failed"))
    groups = client.get("/api/v1/system-health", params={"projectId": project}).json()["groups"]
    assert next(g for g in groups if g["id"] == "approvals")["reasonCode"] == "none"
    snapshot = client.get(f"/api/v1/projects/{project}/snapshot").json()
    assert [g["state"] for g in snapshot["gates"]] == ["decided"]


def test_decisions_are_recent_scoped_and_exclude_routes(
    client, signed_in, member_project, make_project, make_request, engine
):
    project, other = member_project("Decisions"), make_project("Hidden decisions")
    request, other_request = make_request(project), make_request(other)
    now = datetime.now(UTC)
    with engine.begin() as conn:
        for i in range(7):
            conn.execute(
                insert(t.manager_decision).values(
                    project_id=project,
                    request_id=request,
                    id=str(i),
                    code=str(i),
                    cause="test",
                    action="test",
                    remaining_retries=0,
                    at=now + timedelta(seconds=i),
                )
            )
        for pid, rid, cause in ((project, request, "route"), (other, other_request, "test")):
            conn.execute(
                insert(t.manager_decision).values(
                    project_id=pid,
                    request_id=rid,
                    id="extra",
                    code="extra",
                    cause=cause,
                    action="test",
                    remaining_retries=0,
                    at=now + timedelta(seconds=20),
                )
            )
    response = client.get("/api/v1/system-health").json()
    assert [row["code"] for row in response["decisions"]] == ["6", "5", "4", "3", "2"]


@pytest.mark.parametrize(
    "status,expected",
    [("none", "no_operation"), ("confirmed", "ready"), ("failed", "failed"), ("unknown", "unknown")],
)
def test_template_cases(client, signed_in, engine, request, status, expected):
    if status != "none":
        request.getfixturevalue("finished")
        with engine.begin() as conn:
            conn.execute(
                update(t.bootstrap_operation)
                .where(t.bootstrap_operation.c.kind == "create_seed")
                .values(status=status, created_at=datetime.now(UTC) + timedelta(seconds=1))
            )
    group = next(g for g in client.get("/api/v1/system-health").json()["groups"] if g["id"] == "templates")
    assert group["reasonCode"] == expected


@pytest.mark.parametrize(
    "case,expected",
    [
        ("never", "worker_never"),
        ("lost", "worker_lost"),
        ("paused", "paused"),
        ("unclaimed", "unclaimed"),
        ("ok", "ready"),
    ],
)
def test_workflow_cases(client, signed_in, member_project, make_request, engine, case, expected):
    from pathlib import Path

    from aegisflow.orchestration.registry import load_registry

    project = member_project("Workflow")
    now = datetime.now(UTC)
    with engine.begin() as conn:
        if case != "never":
            seen = now - timedelta(days=1) if case == "lost" else now
            conn.execute(insert(t.worker_heartbeat).values(worker_id="worker", started_at=seen, seen_at=seen))
        if case == "paused":
            conn.execute(insert(t.service_state).values(paused=True))
    if case == "unclaimed":
        rid = make_request(project, status="running")
        registry = load_registry(Path(__file__).resolve().parents[3])
        stage = registry.workflows["small-change"].planning[0]
        with engine.begin() as conn:
            conn.execute(
                insert(t.stage_run).values(
                    project_id=project,
                    request_id=rid,
                    id="queued",
                    stage_id=stage,
                    scope="request",
                    revision=1,
                    status="queued",
                    queued_at=now - timedelta(days=1),
                )
            )
    group = next(g for g in client.get("/api/v1/system-health").json()["groups"] if g["id"] == "workflow")
    assert group["reasonCode"] == expected


@pytest.mark.parametrize(
    "case,expected",
    [
        ("under", "within_limit"),
        ("warning", "near_limit"),
        ("limit", "limit_reached"),
        ("unknown", "usage_unknown"),
        ("no_limit", "no_limit"),
    ],
)
def test_cost_cases(client, signed_in, member_project, seed_gate, engine, owner, app, case, expected):
    from sqlalchemy import select

    from tests.api.test_portfolio import _usage

    project = member_project("Cost cases")
    if case == "no_limit":
        app.state.budget_policy = app.state.budget_policy.model_copy(update={"project_day_tokens": None})
    else:
        gate = seed_gate(project)
        with engine.begin() as conn:
            now = conn.scalar(select(__import__("sqlalchemy").func.now()))
            attempt = conn.execute(select(t.attempt).where(t.attempt.c.request_id == gate.request_id)).first()
            conn.execute(
                insert(t.budget_policy).values(
                    project_id=project,
                    revision=1,
                    day_tokens=100,
                    alert_percent=80,
                    actor_id=owner,
                    reason="test",
                )
            )
            if case == "unknown":
                conn.execute(
                    insert(t.reservation).values(
                        project_id=project,
                        id="missing",
                        request_id=gate.request_id,
                        attempt_id=attempt.id,
                        reserved_tokens=20,
                        spent_tokens=0,
                        status="settled",
                        settled_at=now,
                    )
                )
            else:
                _usage(conn, project, attempt.id, now, {"under": 79, "warning": 80, "limit": 100}[case], 0)
    group = next(
        g
        for g in client.get("/api/v1/system-health", params={"projectId": project}).json()["groups"]
        if g["id"] == "cost"
    )
    assert group["reasonCode"] == expected


def test_mixed_group_order(client, signed_in, member_project, bind_repository, engine):
    project = member_project("Mixed health")
    bind_repository(project)
    old = datetime.now(UTC) - timedelta(days=1)
    with engine.begin() as conn:
        conn.execute(insert(t.worker_heartbeat).values(worker_id="lost", started_at=old, seen_at=old))
        conn.execute(
            update(t.repository_binding)
            .where(t.repository_binding.c.project_id == project)
            .values(error_code="failed")
        )
    groups = client.get("/api/v1/system-health").json()["groups"]
    assert [(g["id"], g["state"]) for g in groups] == [
        ("workflow", "down"),
        ("github", "attention"),
        ("templates", "no_data"),
        ("cli", "no_data"),
        ("sandbox", "no_data"),
        ("evaluation", "no_data"),
        ("knowledge", "no_data"),
        ("quality", "no_data"),
        ("approvals", "ok"),
        ("cost", "ok"),
        ("rules_skills", "ok"),
    ]


def test_new_groups_report_missing_data(client, signed_in, member_project, app):
    member_project("Missing health sources")
    app.state.context_config = None
    groups = {g["id"]: g for g in client.get("/api/v1/system-health").json()["groups"]}
    assert groups["rules_skills"]["reasonCode"] == "not_configured"
    assert groups["evaluation"]["state"] == "no_data"
    assert groups["knowledge"]["state"] == "no_data"
    assert groups["quality"]["state"] == "no_data"


@pytest.mark.parametrize(
    "case,state,reason",
    [
        ("silent", "no_data", "worker_silent"),
        ("ready", "ok", "ready"),
        ("incident", "down", "disk_low"),
    ],
)
def test_sandbox_states(client, signed_in, member_project, engine, case, state, reason):
    member_project("Sandbox health")
    now = datetime.now(UTC)
    with engine.begin() as conn:
        if case != "silent":
            conn.execute(insert(t.worker_heartbeat).values(worker_id="live", started_at=now, seen_at=now))
        if case == "incident":
            conn.execute(insert(t.incident).values(id="disk-incident", kind="disk_low", subject="disk"))
    group = next(g for g in client.get("/api/v1/system-health").json()["groups"] if g["id"] == "sandbox")
    assert (group["state"], group["reasonCode"]) == (state, reason)
    assert group["params"]["used"] == 0


@pytest.mark.parametrize(
    "available,state,reason",
    [
        (True, "ok", "ready"),
        (False, "attention", "skill_unavailable"),
    ],
)
def test_rules_skills_availability(client, signed_in, member_project, app, available, state, reason):
    member_project("Skill health")
    config = app.state.context_config
    assert config.skills
    app.state.context_config = config.model_copy(
        update={"skills": tuple(skill.model_copy(update={"available": available}) for skill in config.skills)}
    )
    group = next(g for g in client.get("/api/v1/system-health").json()["groups"] if g["id"] == "rules_skills")
    assert (group["state"], group["reasonCode"]) == (state, reason)
    assert group["params"]["unavailable"] == (0 if available else len(config.skills))


def test_health_query_count_independent_of_project_count(client, signed_in, member_project, engine):
    from sqlalchemy import event

    member_project("Query count one")
    queries = []

    def count_queries(conn, cursor, statement, parameters, context, executemany):
        queries.append(1)

    event.listen(engine, "before_cursor_execute", count_queries)
    try:
        assert client.get("/api/v1/system-health").status_code == 200
        one = len(queries)
        for index in range(4):
            member_project(f"Query count {index + 2}")
        queries.clear()
        assert client.get("/api/v1/system-health").status_code == 200
        assert len(queries) == one
    finally:
        event.remove(engine, "before_cursor_execute", count_queries)


@pytest.mark.parametrize(
    "verdict,state", [("passed", "ok"), ("failed", "attention"), ("blocked", "attention")]
)
def test_evaluation_latest_verdict(client, signed_in, member_project, engine, app, verdict, state):
    member_project("Evaluation health")
    version = app.state.subject.version
    now = datetime.now(UTC)
    with engine.begin() as conn:
        conn.execute(
            insert(t.evaluation_run).values(
                id="a" * 64,
                case_id="case",
                case_version="one",
                case_digest="b" * 64,
                split="train",
                subject_version=version,
                subject={},
                evidence_kind="contract",
                verdict=verdict,
                recorded_at=now,
            )
        )
    group = next(g for g in client.get("/api/v1/system-health").json()["groups"] if g["id"] == "evaluation")
    assert group["state"] == state
    assert group["reasonCode"] == ("passed" if verdict == "passed" else "evaluation_failed")


@pytest.mark.parametrize("error,state", [(None, "ok"), ("test_fail", "ok"), ("crash", "attention")])
def test_quality_counts_infrastructure_errors(
    client, signed_in, member_project, seed_gate, engine, app, error, state
):
    from sqlalchemy import select

    from aegisflow.api.fleet import _role

    project = member_project("Quality health")
    gate = seed_gate(project)
    stage = next(key for key in app.state.registry.stages if _role(app.state.registry, key) == "verification")
    with engine.begin() as conn:
        attempt = conn.execute(select(t.attempt).where(t.attempt.c.request_id == gate.request_id)).first()
        conn.execute(
            update(t.stage_run)
            .where(t.stage_run.c.project_id == project, t.stage_run.c.id == attempt.stage_run_id)
            .values(stage_id=stage)
        )
        conn.execute(
            update(t.attempt)
            .where(t.attempt.c.project_id == project, t.attempt.c.id == attempt.id)
            .values(ended_at=datetime.now(UTC), error_kind=error)
        )
    group = next(g for g in client.get("/api/v1/system-health").json()["groups"] if g["id"] == "quality")
    assert group["state"] == state
    assert group["params"]["count"] == 1


@pytest.mark.parametrize(
    "case,state,reason",
    [
        ("none", "no_data", "no_enabled_cli"),
        ("no_account", "down", "cli_unusable"),
        ("signin", "down", "cli_unusable"),
        ("ready", "ok", "ready"),
    ],
)
def test_cli_account_states(client, signed_in, member_project, engine, case, state, reason):
    member_project("CLI health")
    now = datetime.now(UTC)
    with engine.begin() as conn:
        conn.execute(insert(t.worker_heartbeat).values(worker_id="live", started_at=now, seen_at=now))
        if case != "none":
            conn.execute(
                insert(t.runtime_profile).values(
                    id="profile",
                    cli="claude",
                    cli_version="test",
                    os="linux",
                    backend="test",
                    binary_sha256="a" * 64,
                    status="enabled",
                    report={},
                    report_digest="b" * 64,
                    certified_at=now,
                )
            )
        if case in ("signin", "ready"):
            conn.execute(
                insert(t.runtime_account).values(
                    id="account",
                    provider="anthropic",
                    label="private label",
                    status="active",
                    needs_signin_at=now if case == "signin" else None,
                    needs_signin_code="auth" if case == "signin" else None,
                )
            )
    group = next(g for g in client.get("/api/v1/system-health").json()["groups"] if g["id"] == "cli")
    assert (group["state"], group["reasonCode"]) == (state, reason)
    if case == "ready":
        assert group["params"]["count"] == 1


@pytest.mark.parametrize(
    "learned,state,reason", [(False, "attention", "learning_overdue"), (True, "ok", "ready")]
)
def test_knowledge_overdue_merge(
    client, signed_in, member_project, make_request, engine, learned, state, reason
):
    project = member_project("Knowledge health")
    request = make_request(project)
    sha = "a" * 40
    with engine.begin() as conn:
        conn.execute(
            update(t.request)
            .where(t.request.c.project_id == project, t.request.c.id == request)
            .values(
                merge={
                    "state": "merged",
                    "sha": sha,
                    "checked_at": (datetime.now(UTC) - timedelta(days=2)).isoformat(),
                }
            )
        )
        if learned:
            conn.execute(
                insert(t.knowledge_learn_run).values(
                    project_id=project, request_id=request, merge_sha=sha, analyser_version="test"
                )
            )
    group = next(g for g in client.get("/api/v1/system-health").json()["groups"] if g["id"] == "knowledge")
    assert (group["state"], group["reasonCode"]) == (state, reason)
    if not learned:
        assert group["params"]["count"] == 1


def test_manager_does_not_see_account_label(client, signed_in, member_project, engine, owner, app):
    from aegisflow.api.security import require_actor
    from aegisflow.api.sessions import Actor

    member_project("Manager account health")
    now = datetime.now(UTC)
    with engine.begin() as conn:
        conn.execute(insert(t.worker_heartbeat).values(worker_id="live", started_at=now, seen_at=now))
        conn.execute(
            insert(t.runtime_profile).values(
                id="profile",
                cli="claude",
                cli_version="test",
                os="linux",
                backend="test",
                binary_sha256="a" * 64,
                status="enabled",
                report={},
                report_digest="b" * 64,
                certified_at=now,
            )
        )
        conn.execute(
            insert(t.runtime_account).values(
                id="account", provider="anthropic", label="private label", status="active"
            )
        )
    app.dependency_overrides[require_actor] = lambda: Actor(id=owner, kind="manager")
    try:
        response = client.get("/api/v1/system-health")
        assert response.status_code == 200
        assert "private label" not in response.text
        group = next(g for g in response.json()["groups"] if g["id"] == "cli")
        assert group["state"] == "ok"
    finally:
        app.dependency_overrides.pop(require_actor, None)


def test_quality_only_latest_attempt_per_request(client, signed_in, member_project, seed_gate, engine, app):
    from sqlalchemy import select

    from aegisflow.api.fleet import _role

    project = member_project("Latest quality")
    gate = seed_gate(project)
    stages = [key for key in app.state.registry.stages if _role(app.state.registry, key) == "verification"]
    now = datetime.now(UTC)
    with engine.begin() as conn:
        attempt = conn.execute(select(t.attempt).where(t.attempt.c.request_id == gate.request_id)).first()
        conn.execute(
            update(t.stage_run)
            .where(t.stage_run.c.project_id == project, t.stage_run.c.id == attempt.stage_run_id)
            .values(stage_id=stages[0])
        )
        conn.execute(
            update(t.attempt)
            .where(t.attempt.c.project_id == project, t.attempt.c.id == attempt.id)
            .values(
                started_at=now - timedelta(minutes=2), ended_at=now - timedelta(minutes=1), error_kind="crash"
            )
        )
        conn.execute(
            insert(t.stage_run).values(
                project_id=project,
                request_id=gate.request_id,
                id="quality-next",
                stage_id=stages[1],
                scope="request",
                revision=1,
                status="succeeded",
            )
        )
        conn.execute(
            insert(t.attempt).values(
                project_id=project,
                request_id=gate.request_id,
                stage_run_id="quality-next",
                id="quality-next",
                generation=1,
                policy_epoch=0,
                started_at=now,
                ended_at=now,
            )
        )
    group = next(g for g in client.get("/api/v1/system-health").json()["groups"] if g["id"] == "quality")
    assert (group["state"], group["params"]["count"]) == ("ok", 1)
