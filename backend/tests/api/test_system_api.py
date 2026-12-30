"""API trang hệ thống."""


def test_host_system_view(client, signed_in):
    response = client.get("/api/v1/system", headers=signed_in)
    assert response.status_code == 200
    assert response.json()["install"] == {"kind": "host", "canManage": False}
    assert all(service["state"] == "missing" for service in response.json()["services"])


def test_host_commands_are_not_supported(client, signed_in):
    response = client.post("/api/v1/system/check", headers={**signed_in, "Idempotency-Key": "system-check"})
    assert response.status_code == 409
    assert response.json()["code"] == "not_supported"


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
