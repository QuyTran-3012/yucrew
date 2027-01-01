import json
from pathlib import Path

import pytest

from aegisflow.api.decisions import _MERGE_CHECKS
from tests.api.test_requests import versioned as versioned
from tests.context.test_agent_versions import product as product


def test_projects_list_is_scoped(client, signed_in, member_project, make_project):
    member_project("Visible")
    make_project("Hidden")
    response = client.get("/api/v1/projects")
    assert response.status_code == 200
    assert [item["name"] for item in response.json()] == ["Visible"]


def test_request_base_fetch_evidence_is_project_scoped(
    client, signed_in, member_project, make_project, make_request
):
    from datetime import UTC, datetime

    project = member_project("Base evidence")
    make_request(
        project,
        base_sha="a" * 40,
        base_fetched_at=datetime(2026, 12, 29, tzinfo=UTC),
        base_refresh_error="network_failed",
    )
    hidden = make_project("Hidden base")
    make_request(hidden, base_sha="b" * 40, base_refresh_error="auth_failed")
    response = client.get(f"/api/v1/projects/{project}/snapshot")
    assert response.status_code == 200
    rows = response.json()["requests"]
    assert len(rows) == 1
    assert rows[0]["baseFetchedAt"] == "2026-12-29T00:00:00.000Z"
    assert rows[0]["baseRefreshError"] == "network_failed"
    assert client.get(f"/api/v1/projects/{hidden}/snapshot").status_code == 404


def test_snapshot_marks_request_waiting_for_base_only_at_first_final_step(
    client, signed_in, member_project, make_request, engine, app
):
    from sqlalchemy import update

    from aegisflow.db import tables
    from aegisflow.orchestration.registry import RequestFlags

    project_id = member_project("Base moved")
    request_id = make_request(project_id, status="running")
    flags = RequestFlags(touches_ui=False, touches_backend=False, has_approved_baseline=False)
    steps = app.state.registry.expand("feature", flags, {})
    first_final = next(
        index
        for index in range(len(steps) - len(app.state.registry.workflows["feature"].final.stages), len(steps))
        if not steps[index].skipped
    )

    def snapshot(**values: object) -> dict:
        with engine.begin() as connection:
            connection.execute(
                update(tables.request)
                .where(tables.request.c.project_id == project_id, tables.request.c.id == request_id)
                .values({"cursor": first_final, "current_stage_id": None, **values})
            )
        response = client.get(f"/api/v1/projects/{project_id}/snapshot")
        assert response.status_code == 200
        return response.json()["requests"][0]

    assert snapshot()["waitingForBase"] is True
    assert snapshot(current_stage_id=steps[first_final].stage_id)["waitingForBase"] is False
    assert snapshot(status="blocked")["waitingForBase"] is False
    assert snapshot(cursor=first_final - 1)["waitingForBase"] is False


def test_snapshot_hides_other_projects(client, signed_in, make_project):
    project_id = make_project("Hidden")
    hidden = client.get(f"/api/v1/projects/{project_id}/snapshot")
    missing = client.get("/api/v1/projects/missing/snapshot")
    assert hidden.status_code == missing.status_code == 404
    assert hidden.json()["code"] == missing.json()["code"] == "not_found"


def test_open_pr_gate_carries_capability_blocker(client, signed_in, member_project, seed_gate):
    project_id = member_project("Visible")
    seeded = seed_gate(project_id, kind="pr")
    response = client.get(f"/api/v1/projects/{project_id}/snapshot")
    assert response.status_code == 200
    gate = next(item for item in response.json()["gates"] if item["gateRunId"] == seeded.gate_run_id)
    assert "capability_unavailable" in gate["blockers"]


def test_old_head_check_does_not_clear_merge_protection(client, signed_in, member_project, seed_gate, engine):
    from sqlalchemy import insert

    from aegisflow.db import tables

    project_id = member_project("Old check")
    head_sha = "a" * 40
    seeded = seed_gate(project_id, kind="pr", head_sha=head_sha)
    with engine.begin() as connection:
        connection.execute(
            insert(tables.pr_check),
            [
                {
                    "project_id": project_id,
                    "id": f"old-{code}",
                    "request_id": seeded.request_id,
                    "head_sha": "b" * 40,
                    "code": code,
                    "passed": True,
                }
                for code in _MERGE_CHECKS
            ],
        )
    response = client.get(f"/api/v1/projects/{project_id}/snapshot")
    assert response.status_code == 200
    gate = next(item for item in response.json()["gates"] if item["gateRunId"] == seeded.gate_run_id)
    assert "merge_protection_required" in gate["blockers"]


def test_missing_usage_stays_null(client, signed_in, member_project, seed_gate):
    project_id = member_project("Usage")
    seed_gate(project_id)
    response = client.get(f"/api/v1/projects/{project_id}/snapshot")
    assert response.status_code == 200
    assert response.json()["attempts"][0]["usage"] is None
    assert response.json()["attempts"][0]["accountLabel"] is None
    assert response.json()["attempts"][0]["route"] is None


def test_attempt_switch_refusal_is_scoped_to_its_project(
    client, signed_in, member_project, seed_gate, engine
):
    from sqlalchemy import insert

    from aegisflow.db import tables

    first = member_project("First")
    second = member_project("Second")
    first_seed = seed_gate(first)
    second_seed = seed_gate(second)
    with engine.begin() as connection:
        for project_id, _seeded, reason in (
            (first, first_seed, "already_switched"),
            (second, second_seed, "not_enabled"),
        ):
            attempt_id = connection.scalar(
                tables.attempt.select()
                .with_only_columns(tables.attempt.c.id)
                .where(tables.attempt.c.project_id == project_id)
            )
            connection.execute(
                insert(tables.event).values(
                    project_id=project_id,
                    stream_seq=2,
                    schema_version="1",
                    type="stage.failed",
                    payload={"attemptId": attempt_id, "switchRefused": reason},
                )
            )

    first_response = client.get(f"/api/v1/projects/{first}/snapshot")
    second_response = client.get(f"/api/v1/projects/{second}/snapshot")

    assert first_response.status_code == second_response.status_code == 200
    assert first_response.json()["attempts"][0]["switchRefused"] == "already_switched"
    assert second_response.json()["attempts"][0]["switchRefused"] == "not_enabled"


def test_terminal_requests_are_limited_to_100(client, signed_in, member_project, make_request, engine):
    project_id = member_project("Limit")
    for index in range(105):
        make_request(project_id, status="merged", title=f"Request {index}")
    response = client.get(f"/api/v1/projects/{project_id}/snapshot")
    assert response.status_code == 200
    assert len(response.json()["requests"]) == 100


def test_long_text_is_truncated_and_missing_blob_is_safe(
    client, signed_in, member_project, seed_gate, add_artifact, engine, app
):
    project_id = member_project("Blobs")
    seeded = seed_gate(project_id)
    artifact_id = add_artifact(seeded, "acceptance", {})
    raw = ("x" * 65537).encode()
    blob = app.state.settings.data_dir
    from aegisflow.api.blobs import BlobStore
    from aegisflow.db import tables

    store = BlobStore(blob)
    digest = store.write(raw)
    with engine.begin() as connection:
        connection.execute(
            tables.artifact.update()
            .where(tables.artifact.c.id == artifact_id)
            .values(kind="diff", content=None, media_type="text/plain", blob_sha256=digest)
        )
    response = client.get(f"/api/v1/projects/{project_id}/snapshot")
    value = next(
        item["content"]["value"] for item in response.json()["artifacts"] if item["data"]["id"] == artifact_id
    )
    assert value.endswith("[truncated at 65536 bytes]")
    with engine.begin() as connection:
        connection.execute(
            tables.artifact.update().where(tables.artifact.c.id == artifact_id).values(blob_sha256="0" * 64)
        )
    response = client.get(f"/api/v1/projects/{project_id}/snapshot")
    value = next(
        item["content"]["value"] for item in response.json()["artifacts"] if item["data"]["id"] == artifact_id
    )
    assert value == "[content unavailable]"


def test_snapshot_has_stream_etag_and_control_accepts_object_etag(
    client, signed_in, member_project, seed_gate
):
    project_id = member_project("Headers")
    seeded = seed_gate(project_id)
    response = client.get(f"/api/v1/projects/{project_id}/snapshot")
    assert response.headers["cache-control"] == "no-store"
    assert response.headers["etag"].startswith('"')
    assert seeded.gate_run_id in response.text
    request = next(
        item for item in response.json()["requests"] if item["data"]["request_id"] == seeded.request_id
    )
    paused = client.post(
        f"/api/v1/projects/{project_id}/requests/{seeded.request_id}/pause",
        json={"revision": request["revision"]},
        headers=signed_in | {"Idempotency-Key": "snapshot-control", "If-Match": request["etag"]},
    )
    assert paused.status_code == 200


def test_statement_count_does_not_grow_with_requests(
    client, signed_in, member_project, seed_gate, add_artifact, engine
):
    from sqlalchemy import event

    project_id = member_project("Statements")
    calls = 0

    def count(*_args):
        nonlocal calls
        calls += 1

    event.listen(engine, "before_cursor_execute", count)
    try:
        for index in range(5):
            seeded = seed_gate(
                project_id, kind="pr" if index % 2 else "plan", tasks={f"TASK-{index + 1}": []}
            )
            add_artifact(seeded, "acceptance", {})
        calls = 0
        assert client.get(f"/api/v1/projects/{project_id}/snapshot").status_code == 200
        five = calls
        for index in range(55):
            seeded = seed_gate(
                project_id, kind="pr" if index % 2 else "plan", tasks={f"TASK-{index + 6}": []}
            )
            add_artifact(seeded, "acceptance", {})
        calls = 0
        assert client.get(f"/api/v1/projects/{project_id}/snapshot").status_code == 200
        assert calls == five
    finally:
        event.remove(engine, "before_cursor_execute", count)


def _diff_snapshot(seed, actual, path="", out=None):
    out = [] if out is None else out
    if (
        path.endswith(".fleet[].revision")
        or path.endswith(".gates[].blockers")
        or path.endswith(".gates[].approval.actor_id")
    ):
        return out
    if isinstance(seed, dict) and isinstance(actual, dict):
        for key in sorted(set(seed) | set(actual)):
            if key in {"etag", "simulated", "receipts"}:
                continue
            if key not in seed or key not in actual:
                if (key not in seed and actual.get(key) is None) or (
                    key not in actual and seed.get(key) is None
                ):
                    continue
                out.append((f"{path}.{key}", seed.get(key), actual.get(key)))
            else:
                _diff_snapshot(seed[key], actual[key], f"{path}.{key}", out)
    elif isinstance(seed, list) and isinstance(actual, list):
        if len(seed) != len(actual):
            out.append((path, len(seed), len(actual)))
        for left, right in zip(seed, actual, strict=False):
            _diff_snapshot(left, right, f"{path}[]", out)
    elif seed != actual:
        out.append((path, seed, actual))
    return out


def test_seed_snapshot_round_trips_with_screenshot_placeholder(client, signed_in, owner, engine, app):
    from aegisflow.api.blobs import BlobStore
    from aegisflow.testing.seed import seed

    seeds = json.loads((Path(__file__).parents[1] / "fixtures/studio-seed.json").read_text())
    with engine.begin() as connection:
        seed(
            connection,
            BlobStore(app.state.settings.data_dir),
            seeds,
            member_of={item["projectId"] for item in seeds},
            actor_id=owner,
        )
    for expected in seeds[:3]:
        response = client.get(f"/api/v1/projects/{expected['projectId']}/snapshot")
        assert response.status_code == 200, response.text
        actual = response.json()
        expected["knowledgeWaiting"] = {"pending": 0, "approved": 0}
        actual["attempts"].sort(key=lambda item: item["data"]["attempt_id"])
        actual["artifacts"].sort(key=lambda item: item["data"]["id"])
        expected["attempts"].sort(key=lambda item: item["data"]["attempt_id"])
        expected["artifacts"].sort(key=lambda item: item["data"]["id"])
        for artifact in expected["artifacts"]:
            if artifact["data"]["kind"] == "screenshots":
                artifact["content"]["value"] = "[screenshot archive]"
        for item in expected["requests"]:
            item["blockedReason"] = None
            item["waitingForBase"] = False
            item["quotaWait"] = None
        for gate in expected["gates"]:
            # Máy mở cổng Plan kèm phạm vi CLI; máy chưa bật CLI nào nên phạm vi rỗng.
            if gate["gate"] == "plan" and gate.get("closedAt") is None:
                gate["enabledClis"] = []
        differences = _diff_snapshot(expected, actual)
        assert not differences, differences[:10]


def test_snapshot_and_watermark_come_from_one_database_snapshot(
    client, signed_in, member_project, make_request, engine, monkeypatch
):
    from sqlalchemy import insert

    from aegisflow.db import tables

    project_id = member_project("Snapshot")
    make_request(project_id, title="Before")
    original = __import__("aegisflow.api.console", fromlist=["load_console"]).load_console
    injected = False

    def load_with_interleaving(conn, registry, store, loaded_project_id, settings):
        nonlocal injected
        if not injected:
            injected = True
            with engine.begin() as other:
                make_request(project_id, title="After")
                other.execute(
                    insert(tables.event).values(
                        project_id=project_id,
                        stream_seq=99,
                        schema_version="1",
                        type="late",
                        payload={},
                    )
                )
        return original(conn, registry, store, loaded_project_id, settings)

    monkeypatch.setattr("aegisflow.api.console.load_console", load_with_interleaving)
    response = client.get(f"/api/v1/projects/{project_id}/snapshot")
    assert response.status_code == 200
    assert [item["title"] for item in response.json()["requests"]] == ["Before"]
    assert response.json()["streamSeq"] == 0


def test_snapshot_transaction_is_read_only(client, signed_in, member_project, engine, monkeypatch):
    from sqlalchemy import insert
    from sqlalchemy.exc import DBAPIError

    from aegisflow.db import tables

    project_id = member_project("Read only")
    original = __import__("aegisflow.api.console", fromlist=["load_console"]).load_console
    failed = False

    def load_and_probe(conn, registry, store, loaded_project_id, settings):
        nonlocal failed
        savepoint = conn.begin_nested()
        try:
            conn.execute(insert(tables.project).values(id="probe", name="probe"))
        except DBAPIError:
            failed = True
            savepoint.rollback()
        return original(conn, registry, store, loaded_project_id, settings)

    monkeypatch.setattr("aegisflow.api.console.load_console", load_and_probe)
    response = client.get(f"/api/v1/projects/{project_id}/snapshot")
    assert response.status_code == 200
    assert failed


def test_snapshot_attempt_route_and_removed_account(client, signed_in, member_project, seed_gate, engine):
    from sqlalchemy import insert, select, update

    from aegisflow.db import tables

    project = member_project("Route evidence")
    seeded = seed_gate(project)
    with engine.begin() as conn:
        attempt = conn.execute(select(tables.attempt).where(tables.attempt.c.project_id == project)).first()
        conn.execute(
            insert(tables.runtime_account),
            [
                {
                    "id": "route-selected",
                    "provider": "anthropic",
                    "label": "Selected",
                    "status": "active",
                    "revoked_at": None,
                    "position": 0,
                },
                {
                    "id": "route-skipped",
                    "provider": "anthropic",
                    "label": "Removed",
                    "status": "revoked",
                    "revoked_at": attempt.started_at,
                    "position": 1,
                },
            ],
        )
        conn.execute(
            insert(tables.manager_decision).values(
                project_id=project,
                id="route-evidence",
                request_id=seeded.request_id,
                stage_run_id=attempt.stage_run_id,
                attempt_id=attempt.id,
                code="route_chosen",
                cause="route",
                action="choose",
                remaining_retries=1,
                after={
                    "account_id": "route-selected",
                    "reason": "earlier_unavailable",
                    "skipped": [["route-skipped", "quota"]],
                },
            )
        )
    response = client.get(f"/api/v1/projects/{project}/snapshot")
    assert response.status_code == 200
    row = next(a for a in response.json()["attempts"] if a["data"]["attempt_id"] == attempt.id)
    assert row["accountLabel"] == "Selected"
    assert row["route"] == {
        "reason": "earlier_unavailable",
        "skipped": [{"cli": "claude", "accountLabel": "Removed", "code": "quota"}],
    }

    with engine.begin() as conn:
        conn.execute(
            update(tables.runtime_account)
            .where(tables.runtime_account.c.id == "route-selected")
            .values(status="revoked", revoked_at=attempt.started_at)
        )
    detail = client.get(f"/api/v1/projects/{project}/stage-runs/{attempt.stage_run_id}")
    assert detail.status_code == 200
    removed = next(a for a in detail.json()["attempts"] if a["data"]["attempt_id"] == attempt.id)
    assert removed["accountLabel"] == "Selected"
    assert removed["route"] == row["route"]


def test_plan_gate_uses_pinned_registry(
    client, signed_in, member_project, seed_gate, engine, app, monkeypatch, versioned
):
    from types import SimpleNamespace

    from sqlalchemy import update

    from aegisflow.api import console_rows
    from aegisflow.context import agent_versions
    from aegisflow.db import tables
    from tests.context.test_agent_versions import row

    project = member_project("pinned gate")
    seeded = seed_gate(project)
    _, edited = versioned
    with engine.begin() as conn:
        conn.execute(
            update(tables.request)
            .where(tables.request.c.id == seeded.request_id)
            .values(agent_version=edited.version)
        )
    monkeypatch.setattr(app.state, "settings", app.state.settings.model_copy(update={"execution": "claude"}))
    seen = []

    def route(facts, registry, *args):
        seen.append(registry.digest)
        return SimpleNamespace(cli="claude", account=None, reason=None)

    monkeypatch.setattr(console_rows, "real_route", route)
    response = client.get(f"/api/v1/projects/{project}/snapshot")
    assert response.status_code == 200
    assert seen == [agent_versions.load(row(edited)).registry.digest]


@pytest.mark.parametrize("execution", ["simulated", "claude"])
def test_snapshot_says_simulated_only_when_it_is(
    client, signed_in, member_project, seed_gate, app, monkeypatch, execution
):
    project_id = member_project("Mode")
    seed_gate(project_id)
    monkeypatch.setattr(app.state, "settings", app.state.settings.model_copy(update={"execution": execution}))
    data = client.get(f"/api/v1/projects/{project_id}/snapshot").json()
    assert data["simulated"] is (execution == "simulated")
    assert data["fleet"]
    assert all(("(simulated)" in row["executor"]) is data["simulated"] for row in data["fleet"])


def test_screenshot_archive_is_never_decoded(
    client, signed_in, member_project, seed_gate, add_artifact, engine, app
):
    from aegisflow.api.blobs import BlobStore
    from aegisflow.db import tables

    project = member_project("Screenshots")
    artifact = add_artifact(seed_gate(project), "acceptance", {})
    digest = BlobStore(app.state.settings.data_dir).write(b"archive bytes")
    with engine.begin() as connection:
        connection.execute(
            tables.artifact.update()
            .where(tables.artifact.c.id == artifact)
            .values(kind="screenshots", content=None, blob_sha256=digest)
        )
    response = client.get(f"/api/v1/projects/{project}/snapshot")
    value = next(
        item["content"]["value"] for item in response.json()["artifacts"] if item["data"]["id"] == artifact
    )
    assert value == "[screenshot archive]"


def test_snapshot_manager_decisions_are_ordered_by_time_then_id(
    client, signed_in, member_project, make_request, engine
):
    from datetime import UTC, datetime, timedelta

    from sqlalchemy import insert

    from aegisflow.db import tables

    project = member_project("Decision order")
    request = make_request(project)
    now = datetime.now(UTC)
    with engine.begin() as conn:
        for ident, seconds in (("z", 0), ("b", 1), ("a", 1)):
            conn.execute(
                insert(tables.manager_decision).values(
                    project_id=project,
                    request_id=request,
                    id=ident,
                    code=ident,
                    cause="test",
                    action="test",
                    remaining_retries=0,
                    at=now + timedelta(seconds=seconds),
                )
            )
    response = client.get(f"/api/v1/projects/{project}/snapshot")
    assert response.status_code == 200
    assert [item["code"] for item in response.json()["managerDecisions"]] == ["z", "a", "b"]


def test_snapshot_lists_the_newest_artifact_and_merge_check_last(
    client, signed_in, member_project, seed_gate, add_artifact, engine
):
    """Kiểm hỏng rồi đạt: id ngẫu nhiên không được đưa bản cũ lên thành bản cuối."""
    from datetime import UTC, datetime, timedelta

    from sqlalchemy import insert, update

    from aegisflow.db import tables

    project = member_project("Newest last")
    gate = seed_gate(project)
    now = datetime.now(UTC)
    first, second = add_artifact(gate, "acceptance", {}), add_artifact(gate, "acceptance", {})
    old, new = max(first, second), min(first, second)
    with engine.begin() as conn:
        for artifact_id, seconds in ((old, 1), (new, 2)):
            conn.execute(
                update(tables.artifact)
                .where(tables.artifact.c.id == artifact_id)
                .values(created_at=now + timedelta(seconds=seconds))
            )
        for ident, passed, seconds in (("z", False, 1), ("a", True, 2)):
            conn.execute(
                insert(tables.pr_check).values(
                    project_id=project,
                    request_id=gate.request_id,
                    id=ident,
                    head_sha="a" * 40,
                    code="required_suites",
                    passed=passed,
                    created_at=now + timedelta(seconds=seconds),
                )
            )
    snapshot = client.get(f"/api/v1/projects/{project}/snapshot").json()
    order = [item["data"]["id"] for item in snapshot["artifacts"] if item["data"]["id"] in (old, new)]
    assert order == [old, new]
    assert [check["passed"] for check in snapshot["prChecks"]] == [True]


@pytest.mark.parametrize("has_code", [True, False, None])
def test_snapshot_reports_repository_code_status(
    client, signed_in, member_project, bind_repository, monkeypatch, has_code
):
    project = member_project("Code status")
    bind_repository(project, remote_sha="a" * 40)
    seen = []

    def known(clone, commit, data_dir):
        seen.append((clone, commit, data_dir))
        return has_code

    monkeypatch.setattr("aegisflow.api.console.known_has_code", known)
    response = client.get(f"/api/v1/projects/{project}/snapshot")
    assert response.status_code == 200
    assert response.json()["repositoryHasCode"] is has_code
    assert len(seen) == 1
    assert seen[0][1] == "a" * 40
