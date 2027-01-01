"""API trang hệ thống."""


def test_host_system_view(client, signed_in):
    response = client.get("/api/v1/system", headers=signed_in)
    assert response.status_code == 200
    assert response.json()["install"] == {"kind": "host", "canManage": False}
    assert all(service["state"] == "missing" for service in response.json()["services"])
    assert response.json()["paused"] is False


def test_host_commands_are_not_supported(client, signed_in):
    response = client.post("/api/v1/system/check", headers={**signed_in, "Idempotency-Key": "system-check"})
    assert response.status_code == 409
    assert response.json()["code"] == "not_supported"


def test_certify_is_owner_command_with_allowlisted_input_and_replay(client, signed_in, engine):
    from datetime import UTC, datetime

    from sqlalchemy import select

    from aegisflow.db.tables import system_command
    from aegisflow.ops.store import write_status

    with engine.begin() as conn:
        write_status(
            conn, {"install": {"kind": "compose", "canManage": True}, "services": []}, datetime.now(UTC)
        )
    headers = {**signed_in, "Idempotency-Key": "certify-claude"}
    first = client.post("/api/v1/system/certify", headers=headers, json={"cli": "claude"})
    assert first.status_code == 200
    assert (
        client.post("/api/v1/system/certify", headers=headers, json={"cli": "claude"}).json() == first.json()
    )
    second = client.post(
        "/api/v1/system/certify",
        headers={**headers, "Idempotency-Key": "certify-codex-while-running"},
        json={"cli": "codex"},
    )
    assert second.status_code == 409
    assert second.json()["code"] == "already_running"
    assert (
        client.post(
            "/api/v1/system/certify", headers={**headers, "Idempotency-Key": "bad-cli"}, json={"cli": "bash"}
        ).status_code
        == 422
    )
    assert (
        client.post(
            "/api/v1/system/certify",
            headers={**headers, "Idempotency-Key": "extra"},
            json={"cli": "codex", "args": ["x"]},
        ).status_code
        == 422
    )
    with engine.connect() as conn:
        command = conn.execute(select(system_command)).mappings().one()
    assert command["action"] == "certify"
    assert command["input"] == {"cli": "claude"}
    assert command["asked_by"]
    with engine.begin() as conn:
        from sqlalchemy import update

        conn.execute(
            update(system_command).where(system_command.c.id == command["id"]).values(state="running")
        )
        from aegisflow.ops.store import progress

        progress(conn, command["id"], 3, 13)
    status = client.get(f"/api/v1/system/commands/{command['id']}", headers=signed_in)
    assert status.json()["progress"] == {"done": 3, "total": 13}
    with engine.begin() as conn:
        conn.execute(
            update(system_command)
            .where(system_command.c.id == command["id"])
            .values(output={"report": {"status": "failed", "cases": [{"id": "egress-closed"}]}})
        )
    status = client.get(f"/api/v1/system/commands/{command['id']}", headers=signed_in)
    assert status.json()["report"] == {"status": "failed", "cases": [{"id": "egress-closed"}]}


def test_certify_requires_owner(client):
    response = client.post(
        "/api/v1/system/certify", headers={"Idempotency-Key": "certify-outsider"}, json={"cli": "claude"}
    )
    assert response.status_code == 401


def test_compose_command_and_pending(client, signed_in, engine):
    from datetime import UTC, datetime

    from aegisflow.ops.store import write_status

    with engine.begin() as conn:
        write_status(
            conn,
            {
                "install": {"kind": "compose", "canManage": True},
                "services": [{"id": "worker", "state": "running"}],
            },
            datetime.now(UTC),
        )
    view = client.get("/api/v1/system", headers=signed_in).json()
    headers = {**signed_in, "Idempotency-Key": "restart-worker", "If-Match": view["etag"]}
    first = client.post("/api/v1/system/services/worker/restart", headers=headers, json={"mode": "wait"})
    assert first.status_code == 200
    assert (
        client.post("/api/v1/system/services/worker/restart", headers=headers, json={"mode": "wait"}).json()
        == first.json()
    )
    view = client.get("/api/v1/system", headers=signed_in).json()
    worker = next(item for item in view["services"] if item["id"] == "worker")
    assert worker["pending"]["id"] == first.json()["commandId"]
    headers["Idempotency-Key"] = "restart-again"
    assert (
        client.post("/api/v1/system/services/worker/restart", headers=headers, json={"mode": "wait"}).json()[
            "code"
        ]
        == "already_running"
    )


def test_backup_actions_are_owner_commands_and_list_comes_from_status(client, signed_in, engine):
    from datetime import UTC, datetime

    from aegisflow.ops.store import write_status

    with engine.begin() as conn:
        write_status(
            conn,
            {
                "install": {"kind": "compose", "canManage": True},
                "services": [],
                "backup": {
                    "seenAt": datetime.now(UTC).isoformat(),
                    "busy": False,
                    "freeBytes": 1000,
                    "estimateBytes": 50,
                    "backups": [
                        {
                            "name": "aegisflow-20261231T010000Z",
                            "createdAt": datetime.now(UTC).isoformat(),
                            "sizeBytes": 123,
                            "schemaRevision": "0046",
                            "productVersion": "0.1.0",
                            "result": "ok",
                            "checkedAt": None,
                            "reason": None,
                        },
                        {
                            "name": "aegisflow-invalid-manifest",
                            "createdAt": None,
                            "sizeBytes": None,
                            "schemaRevision": None,
                            "productVersion": None,
                            "result": "failed",
                            "checkedAt": datetime.now(UTC).isoformat(),
                            "reason": "backup_check_failed",
                        },
                    ],
                },
                "storage": {
                    "imagesBytes": None,
                    "dataBytes": 50,
                    "cleanableBytes": None,
                    "freeBytes": 1000,
                    "backupEstimateBytes": 50,
                },
            },
            datetime.now(UTC),
        )
    view = client.get("/api/v1/system", headers=signed_in).json()
    assert view["backups"][0]["sizeBytes"] == 123
    assert view["backups"][1]["createdAt"] is None
    assert view["storage"]["freeBytes"] == 1000
    headers = {**signed_in, "Idempotency-Key": "backup-one", "If-Match": view["etag"]}
    first = client.post("/api/v1/system/backups", headers=headers)
    assert first.status_code == 200
    assert (
        client.post(
            "/api/v1/system/backups/check", headers={**headers, "Idempotency-Key": "backup-two"}
        ).json()["code"]
        == "already_running"
    )


def test_backup_command_refuses_stale_idle_timer(client, signed_in, engine):
    from datetime import UTC, datetime, timedelta

    from aegisflow.ops.store import write_status

    now = datetime.now(UTC)
    with engine.begin() as conn:
        write_status(
            conn,
            {
                "install": {"kind": "compose", "canManage": True},
                "services": [],
                "backup": {
                    "backups": [],
                    "freeBytes": None,
                    "estimateBytes": None,
                    "seenAt": (now - timedelta(minutes=3)).isoformat(),
                    "busy": False,
                },
            },
            now,
        )
    view = client.get("/api/v1/system", headers=signed_in).json()
    response = client.post(
        "/api/v1/system/backups",
        headers={**signed_in, "If-Match": view["etag"], "Idempotency-Key": "offline-backup"},
    )
    assert response.status_code == 409
    assert response.json()["code"] == "timer_offline"


def test_backup_routes_require_owner(client, signed_in, engine):
    from datetime import UTC, datetime

    from aegisflow.ops.store import write_status

    with engine.begin() as conn:
        write_status(conn, {"install": {"kind": "compose", "canManage": True}}, datetime.now(UTC))
    for path in ("/api/v1/system/backups", "/api/v1/system/backups/check", "/api/v1/system/resume"):
        response = client.post(path, headers={"Idempotency-Key": "outsider"}, json={})
        assert response.status_code == 403


def test_two_simultaneous_backup_requests_only_create_one_command(client, signed_in, engine):
    from concurrent.futures import ThreadPoolExecutor
    from datetime import UTC, datetime
    from threading import Barrier

    from sqlalchemy import func, select

    from aegisflow.db.tables import system_command
    from aegisflow.ops.store import write_status

    now = datetime.now(UTC)
    with engine.begin() as conn:
        write_status(
            conn,
            {
                "install": {"kind": "compose", "canManage": True},
                "backup": {"seenAt": now.isoformat(), "busy": False, "backups": []},
            },
            now,
        )
    view = client.get("/api/v1/system", headers=signed_in).json()
    barrier = Barrier(2)

    def ask(key):
        barrier.wait(timeout=5)
        return client.post(
            "/api/v1/system/backups",
            headers={**signed_in, "If-Match": view["etag"], "Idempotency-Key": key},
        )

    with ThreadPoolExecutor(max_workers=2) as pool:
        responses = list(pool.map(ask, ("backup-thread-one", "backup-thread-two")))
    assert sorted(response.status_code for response in responses) == [200, 409]
    assert sorted(response.json().get("code") for response in responses if response.status_code == 409) == [
        "already_running"
    ]
    with engine.connect() as conn:
        assert (
            conn.scalar(
                select(func.count()).select_from(system_command).where(system_command.c.action == "backup")
            )
            == 1
        )


def test_backup_command_asked_during_due_nightly_backup_stays_queued(
    client, signed_in, engine, settings, tmp_path
):
    from datetime import UTC, datetime

    from sqlalchemy import select

    from aegisflow.admin.backup import create_backup, list_backups
    from aegisflow.admin.timer import run_due
    from aegisflow.db.tables import system_command
    from aegisflow.ops.store import write_status

    scheduled_at = datetime(2026, 12, 29, 3, 15, tzinfo=UTC)
    now = datetime.now(UTC)
    target = tmp_path / "nightly-backups"
    with engine.begin() as conn:
        write_status(
            conn,
            {
                "install": {"kind": "compose", "canManage": True},
                "backup": {"seenAt": now.isoformat(), "busy": True, "backups": []},
            },
            now,
        )
    queued = []

    def scheduled(job):
        if job == "backup":
            view = client.get("/api/v1/system", headers=signed_in).json()
            queued.append(
                client.post(
                    "/api/v1/system/backups",
                    headers={
                        **signed_in,
                        "If-Match": view["etag"],
                        "Idempotency-Key": "during-nightly-backup",
                    },
                )
            )
            create_backup(settings, target)
        return True

    run_due(tmp_path / "timer-state", scheduled_at, scheduled)
    assert queued[0].status_code == 200
    assert len(list_backups(target)) == 1
    with engine.connect() as conn:
        command = conn.execute(select(system_command)).mappings().one()
    assert command["action"] == "backup"
    assert command["state"] == "waiting"


def test_restored_view_and_resume_require_all_confirmations_and_replay(
    client, signed_in, engine, make_project, settings
):
    from datetime import UTC, datetime

    from sqlalchemy import insert, select

    from aegisflow.db.tables import audit_log, external_operation, request, service_state
    from aegisflow.ops.store import write_status

    project_id = make_project("resume")
    audit_at = datetime.now(UTC)
    restored_at = datetime(2026, 12, 30, 3, 0, tzinfo=UTC)
    with engine.begin() as conn:
        write_status(conn, {"install": {"kind": "compose", "canManage": True}}, audit_at)
        conn.execute(insert(service_state).values(singleton=True, paused=True, pause_reason="restored"))
        conn.execute(
            insert(audit_log).values(
                actor_id=None,
                action="backup.restore",
                detail={"bundle": "aegisflow-20261230T030000Z"},
                at=audit_at,
            )
        )
        conn.execute(
            insert(request).values(
                project_id=project_id,
                id="request-resume",
                key="resume-one",
                title="Example",
                workflow="default",
                touches_ui=False,
                touches_backend=True,
                has_approved_baseline=False,
                draft=False,
                status="pr_open",
            )
        )
        conn.execute(
            insert(external_operation).values(
                id="operation-resume",
                project_id=project_id,
                request_id="request-resume",
                kind="pull_request",
                status="unknown",
            )
        )
    view = client.get("/api/v1/system", headers=signed_in).json()
    assert view["paused"] is True
    assert view["pauseReason"] == "restored"
    assert view["restoredAt"].replace("Z", "+00:00") == restored_at.isoformat()
    assert view["restoreReview"]["requestsWithOpenPullRequests"] == 1
    assert view["restoreReview"]["requestsWithUnfinishedGithubOperations"] == 1

    key_file = settings.data_dir.parent / "resume-key"
    key_file.write_text("fixture")
    client.app.state.settings = settings.model_copy(update={"key_file": key_file})
    headers = {**signed_in, "Idempotency-Key": "resume-once", "If-Match": view["etag"]}
    path = "/api/v1/system/resume"
    incomplete = client.post(
        path,
        headers=headers,
        json={"dataChecked": True, "githubChecked": True, "accountsChecked": False},
    )
    assert incomplete.status_code == 409
    assert incomplete.json()["code"] == "restore_checks_required"
    body = {"dataChecked": True, "githubChecked": True, "accountsChecked": True}
    first = client.post(path, headers=headers, json=body)
    assert first.status_code == 200
    assert client.post(path, headers=headers, json=body).json() == first.json()
    with engine.connect() as conn:
        command = conn.execute(
            select(audit_log.c.actor_id, audit_log.c.detail)
            .where(audit_log.c.action == "service.resume")
            .order_by(audit_log.c.at.desc())
            .limit(1)
        ).one()
        assert command.actor_id is not None
        assert command.detail["githubChecked"] is True
    after_resume = client.post(
        path,
        headers={**headers, "Idempotency-Key": "resume-again"},
        json=body,
    )
    assert after_resume.status_code == 409
    assert after_resume.json()["code"] == "not_supported"


def test_system_resume_refuses_non_restored_pause(client, signed_in, engine):
    from datetime import UTC, datetime

    from sqlalchemy import insert

    from aegisflow.db.tables import service_state
    from aegisflow.ops.store import write_status

    with engine.begin() as conn:
        write_status(conn, {"install": {"kind": "compose", "canManage": True}}, datetime.now(UTC))
        conn.execute(insert(service_state).values(singleton=True, paused=True, pause_reason="maintenance"))
    view = client.get("/api/v1/system", headers=signed_in).json()
    response = client.post(
        "/api/v1/system/resume",
        headers={**signed_in, "If-Match": view["etag"], "Idempotency-Key": "ordinary-resume"},
        json={"dataChecked": True, "githubChecked": True, "accountsChecked": True},
    )
    assert response.status_code == 409
    assert response.json()["code"] == "not_supported"


def test_system_resume_checks_real_blobs_and_key_then_resumes(client, signed_in, engine, settings):
    from datetime import UTC, datetime

    from sqlalchemy import insert

    from aegisflow.db import tables
    from aegisflow.ops.store import write_status

    now = datetime.now(UTC)
    with engine.begin() as conn:
        write_status(conn, {"install": {"kind": "compose", "canManage": True}}, now)
        conn.execute(
            insert(tables.service_state).values(singleton=True, paused=True, pause_reason="restored")
        )
        conn.execute(
            insert(tables.audit_log).values(
                actor_id=None,
                action="backup.restore",
                detail={"bundle": "aegisflow-20261230T030000Z"},
                at=now,
            )
        )
    view = client.get("/api/v1/system", headers=signed_in).json()
    body = {"dataChecked": True, "githubChecked": True, "accountsChecked": True}
    path = "/api/v1/system/resume"

    def resume(key, etag):
        return client.post(
            path,
            headers={**signed_in, "If-Match": etag, "Idempotency-Key": key},
            json=body,
        )

    key_refusal = resume("resume-key-missing", view["etag"])
    assert key_refusal.status_code == 409
    assert key_refusal.json()["code"] == "key_file_unreadable"

    key_file = settings.data_dir.parent / "resume-real-key"
    key_file.write_text("fixture")
    client.app.state.settings = settings.model_copy(update={"key_file": key_file})
    success = resume("resume-real-success", view["etag"])
    assert success.status_code == 200
    second = resume("resume-real-second", view["etag"])
    assert second.status_code == 409
    assert second.json()["code"] == "not_supported"


def test_system_resume_reports_missing_blob_from_real_service(
    client, signed_in, engine, make_project, seed_gate, add_artifact
):
    from datetime import UTC, datetime

    from sqlalchemy import insert

    from aegisflow.db import tables
    from aegisflow.ops.store import write_status

    seeded = seed_gate(make_project("resume-missing-blob"), kind="pr")
    missing_digest = "a" * 64
    add_artifact(
        seeded,
        "diff",
        None,
        blob_sha256=missing_digest,
        sha256=missing_digest,
        size_bytes=7,
    )
    now = datetime.now(UTC)
    with engine.begin() as conn:
        write_status(conn, {"install": {"kind": "compose", "canManage": True}}, now)
        conn.execute(
            insert(tables.service_state).values(singleton=True, paused=True, pause_reason="restored")
        )
        conn.execute(
            insert(tables.audit_log).values(
                actor_id=None,
                action="backup.restore",
                detail={"bundle": "aegisflow-20261230T030000Z"},
                at=now,
            )
        )
    view = client.get("/api/v1/system", headers=signed_in).json()
    response = client.post(
        "/api/v1/system/resume",
        headers={
            **signed_in,
            "If-Match": view["etag"],
            "Idempotency-Key": "resume-real-missing-blob",
        },
        json={"dataChecked": True, "githubChecked": True, "accountsChecked": True},
    )
    assert response.status_code == 409
    assert response.json()["code"] == "missing_blob"


def test_stale_manager_and_list_timeout(client, signed_in, engine, monkeypatch):
    from datetime import UTC, datetime, timedelta

    from aegisflow.api import system
    from aegisflow.ops.store import write_status

    with engine.begin() as conn:
        write_status(
            conn,
            {"install": {"kind": "compose", "canManage": True}},
            datetime.now(UTC) - timedelta(seconds=61),
        )
    response = client.post("/api/v1/system/check", headers={**signed_in, "Idempotency-Key": "stale-check"})
    assert response.status_code == 503
    assert response.json()["code"] == "manager_offline"
    with engine.begin() as conn:
        write_status(conn, {"install": {"kind": "compose", "canManage": True}}, datetime.now(UTC))
    monkeypatch.setattr(system, "WAIT_SECONDS", 0.01)
    response = client.get("/api/v1/system/cleanup", headers=signed_in)
    assert response.status_code == 503
    assert response.json()["code"] == "manager_offline"


def test_logs_are_masked_and_control_sequences_removed(client, signed_in, monkeypatch):
    from aegisflow.api import system

    secret = "sk-" + "a" * 48

    async def fake_list(*args):
        return {
            "lines": [{"at": None, "stream": "stdout", "text": "\x1b[31m" + secret + "\x00"}],
            "cut": False,
        }

    monkeypatch.setattr(system, "_list", fake_list)
    response = client.get("/api/v1/system/services/api/logs?lines=500", headers=signed_in)
    assert response.status_code == 200
    content = response.json()["lines"][0]["text"]
    assert secret not in content
    assert "\x1b" not in content and "\x00" not in content


def test_cleanup_list_reads_completed_command(client, signed_in, engine, monkeypatch):
    from datetime import UTC, datetime

    from aegisflow.api import system
    from aegisflow.ops.store import write_status

    with engine.begin() as conn:
        write_status(conn, {"install": {"kind": "compose", "canManage": True}}, datetime.now(UTC))
    monkeypatch.setattr(
        system,
        "_read_command",
        lambda engine, command_id: {"state": "done", "output": {"digest": "abc", "items": []}},
    )
    response = client.get("/api/v1/system/cleanup", headers=signed_in)
    assert response.status_code == 200
    assert response.json() == {"digest": "abc", "items": []}


def test_host_report_hides_compose_services(client, signed_in, engine):
    from datetime import UTC, datetime

    from aegisflow.ops.store import write_status

    with engine.begin() as conn:
        write_status(
            conn,
            {
                "install": {"kind": "host", "canManage": False},
                "services": [{"id": "api", "state": "running"}],
            },
            datetime.now(UTC),
        )
    response = client.get("/api/v1/system", headers=signed_in)
    assert all(item["state"] == "missing" for item in response.json()["services"])
