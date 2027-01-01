from datetime import UTC, datetime

from sqlalchemy import insert, select

from aegisflow.api.sessions import Actor
from aegisflow.db import tables as t


def _tools_report():
    return {
        "tools": [
            {"id": "codex", "version": "1", "state": "ready"},
            {"id": "claude", "version": "1", "state": "ready"},
            {"id": "gitleaks", "version": "1", "state": "ready"},
            {"id": "semgrep", "version": "1", "state": "ready"},
            {"id": "browser", "version": "1", "state": "ready"},
            {"id": "docker", "version": "1", "state": "ready"},
            {"id": "git", "version": "1", "state": "ready"},
        ],
        "storage": {"freeBytes": 10 * 1024**3},
    }


def test_first_run_steps_derive_from_live_rows(client, signed_in, engine, make_project, make_request):
    url = "/api/v1/first-run"
    response = client.get(url)
    assert response.status_code == 200
    assert [step["state"] for step in response.json()["steps"]] == [
        "current",
        "waiting",
        "waiting",
        "waiting",
        "waiting",
        "waiting",
    ]
    assert response.json()["recoveryReminder"] is True
    assert response.json()["dailyTokenLimit"] == 2_000_000

    project = make_project("first-run")
    make_request(project)
    with engine.begin() as conn:
        from aegisflow.ops.store import write_status

        checked = datetime.now(UTC)
        write_status(conn, _tools_report(), checked)
        conn.execute(
            insert(t.worker_heartbeat).values(
                worker_id="first-run-worker", started_at=checked, seen_at=checked
            )
        )
        conn.execute(
            insert(t.runtime_profile).values(
                id="first-run-cli",
                cli="claude",
                cli_version="1",
                os="linux",
                backend="host",
                binary_sha256="a" * 64,
                status="enabled",
                report={"ok": True},
                report_digest="b" * 64,
                certified_at=checked,
                enabled_at=checked,
            )
        )
        conn.execute(
            insert(t.runtime_account).values(
                id="first-run-account",
                provider="anthropic",
                label="account",
                status="active",
                enabled=True,
                needs_signin_at=None,
                credential_version="v1",
            )
        )
        conn.execute(insert(t.repository_profile).values(project_id=project, ref="default"))
        conn.execute(
            insert(t.repository_binding).values(
                project_id=project,
                id="first-run-repo",
                url="https://github.com/example/repo",
                identity="example/repo",
                default_branch="main",
                profile_ref="default",
                permissions={},
                permission_revision=1,
                epoch=0,
                revision=1,
                status="ready",
                remote_sha="c" * 40,
            )
        )
        conn.execute(
            insert(t.safe_setting).values(
                key="first_run",
                value={"mode": "real", "recovery_confirmed": True, "skipped_steps": [], "closed": False},
                revision=1,
                changed_by="owner",
            )
        )
    off = client.get(url).json()["steps"][2]
    assert (off["state"], off["reason"]) == ("current", "real_execution_off")
    with engine.begin() as conn:
        conn.execute(
            insert(t.safe_setting).values(key="execution", value="claude", revision=1, changed_by="owner")
        )
    sent = client.get(url)
    assert sent.status_code == 200
    assert [step["state"] for step in sent.json()["steps"]] == [
        "done",
        "done",
        "done",
        "done",
        "done",
        "done",
    ]
    assert sent.json()["closed"] is True


def test_first_run_done_falls_back_when_cli_is_disabled_or_repo_disconnected(
    client, signed_in, engine, make_project
):
    project = make_project("first-run-fallback")
    with engine.begin() as conn:
        conn.execute(
            insert(t.safe_setting).values(
                key="first_run",
                value={"mode": "real", "recovery_confirmed": True, "skipped_steps": [], "closed": False},
                revision=1,
                changed_by="owner",
            )
        )
        conn.execute(
            insert(t.runtime_profile).values(
                id="disabled-first-run-cli",
                cli="claude",
                cli_version="1",
                os="linux",
                backend="host",
                binary_sha256="a" * 64,
                status="enabled",
                report={"ok": True},
                report_digest="b" * 64,
                certified_at=datetime.now(UTC),
                enabled_at=datetime.now(UTC),
            )
        )
        conn.execute(
            insert(t.runtime_account).values(
                id="disabled-first-run-account",
                provider="anthropic",
                label="account",
                status="active",
                enabled=True,
                credential_version="v1",
            )
        )
        conn.execute(insert(t.repository_profile).values(project_id=project, ref="default"))
        conn.execute(
            insert(t.repository_binding).values(
                project_id=project,
                id="disconnected-first-run-repo",
                url="https://github.com/example/repo",
                identity="example/repo",
                default_branch="main",
                profile_ref="default",
                permissions={},
                permission_revision=1,
                epoch=0,
                revision=1,
                status="ready",
                remote_sha="c" * 40,
            )
        )
    steps = client.get("/api/v1/first-run", headers=signed_in).json()["steps"]
    assert steps[3]["state"] == "done"
    assert steps[4]["state"] == "done"
    with engine.begin() as conn:
        conn.execute(t.runtime_profile.update().values(status="disabled"))
        conn.execute(t.repository_binding.update().values(status="registered", remote_sha=None))
    steps = client.get("/api/v1/first-run", headers=signed_in).json()["steps"]
    assert steps[3]["state"] == "waiting"
    assert steps[3]["reason"] == "no_enabled_cli"
    assert steps[4]["state"] == "waiting"
    assert steps[4]["reason"] == "repository_not_connected"


def test_first_run_post_skip_resume_etag_replay_and_owner(client, signed_in, app):
    url = "/api/v1/first-run"
    initial = client.get(url)
    headers = signed_in | {"Idempotency-Key": "first-run-start", "If-Match": initial.headers["etag"]}
    body = {"revision": 0, "mode": "trial", "recoveryConfirmed": False, "skippedSteps": [1], "closed": False}
    skipped = client.post(url, json=body, headers=headers)
    assert skipped.status_code == 200
    assert skipped.json()["steps"][0]["state"] == "skipped"
    assert skipped.json()["steps"][0]["reason"] == "left_for_later"
    assert skipped.json()["recoveryReminder"] is True
    assert skipped.json()["steps"][3]["reason"] == "trial_mode"
    assert skipped.json()["steps"][4]["reason"] == "trial_mode"
    assert client.post(url, json=body, headers=headers).json() == skipped.json()
    assert client.post(url, json=body | {"mode": "real"}, headers=headers).status_code == 409
    assert (
        client.post(url, json=body, headers=headers | {"Idempotency-Key": "first-run-stale"}).status_code
        == 412
    )

    current = client.get(url)
    resumed = client.post(
        url,
        json={"revision": 1, "recoveryConfirmed": True, "skippedSteps": [], "closed": True},
        headers=signed_in | {"Idempotency-Key": "first-run-resume", "If-Match": current.headers["etag"]},
    )
    assert resumed.status_code == 200
    assert resumed.json()["recoveryReminder"] is False
    assert resumed.json()["closed"] is True
    with app.state.engine.connect() as conn:
        audit = conn.execute(
            select(t.audit_log.c.actor_id, t.audit_log.c.detail)
            .where(t.audit_log.c.action == "first_run.changed")
            .order_by(t.audit_log.c.id.desc())
            .limit(1)
        ).one()
        assert audit.actor_id == conn.scalar(select(t.owner_credential.c.actor_id))
        assert audit.detail["changed_fields"] == ["closed", "recoveryConfirmed", "skippedSteps"]

    current = client.get(url)
    real = client.post(
        url,
        json={"revision": 2, "mode": "real"},
        headers=signed_in | {"Idempotency-Key": "first-run-real", "If-Match": current.headers["etag"]},
    )
    assert real.status_code == 200
    with app.state.engine.connect() as conn:
        assert conn.scalar(select(t.safe_setting.c.key).where(t.safe_setting.c.key == "execution")) is None
        assert conn.scalar(select(t.safe_setting.c.key).where(t.safe_setting.c.key == "github")) is None

    from aegisflow.api.security import require_actor

    app.dependency_overrides[require_actor] = lambda: Actor(id="member", kind="manager")
    try:
        assert client.get(url).status_code == 404
        assert client.post(url, json=body, headers=headers).status_code == 404
    finally:
        app.dependency_overrides.pop(require_actor, None)


def test_first_run_stays_closed_after_a_request_was_sent(
    client, signed_in, engine, make_project, make_request
):
    project = make_project("first-run-closed")
    make_request(project)
    with engine.begin() as conn:
        conn.execute(
            insert(t.safe_setting).values(
                key="first_run",
                value={"mode": "trial", "recovery_confirmed": False, "skipped_steps": [], "closed": False},
                revision=1,
                changed_by="owner",
            )
        )
    response = client.get("/api/v1/first-run", headers=signed_in)
    assert response.status_code == 200, response.text
    assert response.json()["closed"] is True
    assert response.json()["steps"][5]["state"] == "done"
