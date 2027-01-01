from datetime import UTC, datetime, timedelta

from sqlalchemy import insert

from aegisflow.api.diagnostics import _error_code
from aegisflow.db import tables as t
from aegisflow.ops.store import write_status
from tests.secret_scan import database_rows


def test_diagnostics_is_owner_only_and_uncached(client, signed_in):
    response = client.get("/api/v1/diagnostics", headers=signed_in)
    assert response.status_code == 200
    assert response.headers["cache-control"] == "no-store"
    assert set(response.json()) == {"text", "createdAt"}

    client.cookies.clear()
    assert client.get("/api/v1/diagnostics").status_code == 401


def test_diagnostics_refuses_anyone_but_the_owner(app, client, signed_in):
    from aegisflow.api.security import require_actor
    from aegisflow.api.sessions import Actor

    app.dependency_overrides[require_actor] = lambda: Actor(id="someone", kind="manager")
    try:
        response = client.get("/api/v1/diagnostics", headers=signed_in)
    finally:
        app.dependency_overrides.clear()
    assert response.status_code == 404 and "text" not in response.json()


def test_diagnostics_empty_database_has_stable_localized_text(client, signed_in):
    vi = client.get("/api/v1/diagnostics?lang=vi", headers=signed_in)
    en = client.get("/api/v1/diagnostics?lang=en", headers=signed_in)
    assert vi.status_code == en.status_code == 200
    assert "Gói chẩn đoán YuCrew" in vi.json()["text"]
    assert "YuCrew diagnostic package" in en.json()["text"]
    assert "No data" in en.json()["text"]
    assert "Chưa có số liệu" in vi.json()["text"]
    assert len(vi.json()["text"].encode()) <= 64 * 1024
    assert len(en.json()["text"].encode()) <= 64 * 1024


def test_diagnostics_uses_allowlisted_operational_data_only(client, signed_in, engine, make_project):
    project_id = make_project("repo_private_bait")
    request_id = "request-private-bait"
    stage_id = "plan"
    now = datetime.now(UTC)
    with engine.begin() as conn:
        conn.execute(
            insert(t.request).values(
                project_id=project_id,
                id=request_id,
                key="request_private_bait",
                title="title_private_bait",
                description="description_private_bait",
                workflow="feature",
                status="failed",
            )
        )
        conn.execute(
            insert(t.stage_run).values(
                project_id=project_id,
                id="stage-private-bait",
                request_id=request_id,
                stage_id=stage_id,
                scope="request",
                revision=1,
                status="failed",
                queued_at=now,
            )
        )
        conn.execute(
            insert(t.attempt).values(
                project_id=project_id,
                id="attempt-private-bait",
                stage_run_id="stage-private-bait",
                request_id=request_id,
                holds_write=False,
                generation=1,
                policy_epoch=0,
                error_kind="timeout",
                started_at=now,
                ended_at=now,
                executor="simulated",
                outcome="failed",
            )
        )
        for number in range(2, 30):
            conn.execute(
                insert(t.attempt).values(
                    project_id=project_id,
                    id=f"attempt-again-{number}",
                    stage_run_id="stage-private-bait",
                    request_id=request_id,
                    holds_write=False,
                    generation=number,
                    policy_epoch=0,
                    error_kind="crash",
                    started_at=now + timedelta(seconds=number),
                    ended_at=now + timedelta(seconds=number),
                    executor="simulated",
                    outcome="failed",
                )
            )
        conn.execute(
            insert(t.runtime_account).values(
                id="account-private-bait",
                provider="anthropic",
                label="account_private_bait@example.invalid",
                status="active",
            )
        )
        conn.execute(
            insert(t.runtime_profile).values(
                id="profile-private-bait",
                cli="claude",
                cli_version="version_private_bait",
                os="os_private_bait",
                backend="backend_private_bait",
                binary_sha256="hash_private_bait",
                status="blocked",
                report={"text": "report_private_bait"},
            )
        )
        conn.execute(
            insert(t.manager_decision).values(
                project_id=project_id,
                id="decision-private-bait",
                request_id=request_id,
                code="repo_private_bait",
                at=now,
                cause="route",
                action="continue",
                remaining_retries=0,
                stage_run_id="stage-private-bait",
            )
        )
        write_status(
            conn,
            {
                "install": {"kind": "compose", "canManage": True},
                "dockerVersion": "docker_private_bait",
                "composeVersion": "compose_private_bait",
                "services": [{"id": "api", "state": "running", "lastSeenAt": now.isoformat()}],
            },
            now,
        )

    result = client.get("/api/v1/diagnostics", headers=signed_in)
    assert result.status_code == 200
    text = result.json()["text"]
    for bait in (
        "repo_private_bait",
        "request_private_bait",
        "title_private_bait",
        "description_private_bait",
        "account_private_bait",
        "version_private_bait",
        "report_private_bait",
        "docker_private_bait",
        "compose_private_bait",
        "repo_private_bait",
    ):
        assert bait not in text
    # Một lỗi lặp 28 lần chỉ chiếm một dòng, không đẩy lỗi khác ra khỏi gói.
    assert text.count("crash · plan · ") == 1 and " · 28;" in text
    assert text.count("timeout · plan · ") == 1
    assert "Dịch vụ (kiểm " in text and "api: running" in text
    assert "repo_private_bait" in database_rows(engine)


def test_diagnostics_service_without_report_is_not_known(client, signed_in, engine):
    with engine.begin() as conn:
        write_status(conn, {"install": {"kind": "compose", "canManage": True}}, datetime.now(UTC))
    text = client.get("/api/v1/diagnostics", headers=signed_in).json()["text"]
    assert "Chưa rõ" in text
    assert "Chưa rõ" in client.get("/api/v1/diagnostics?lang=vi", headers=signed_in).json()["text"]


def test_error_code_is_strictly_allowlisted():
    assert _error_code("timeout") == "timeout"
    assert _error_code("repo_private_bait") == "other"
    assert _error_code("RepoName") == "other"
    assert _error_code("repo/name") == "other"
    assert _error_code(None) == "other"
