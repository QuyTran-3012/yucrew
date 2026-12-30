import json
from datetime import UTC, datetime
from pathlib import Path

from sqlalchemy import event, insert, select, update

from aegisflow.api.blobs import BlobStore
from aegisflow.api.paging import encode_cursor
from aegisflow.db import tables
from aegisflow.testing.seed import seed


def test_request_list_route_exists(client, signed_in, member_project, make_request):
    project_id = member_project("Lists")
    make_request(project_id)
    response = client.get(f"/api/v1/projects/{project_id}/requests?limit=1")
    assert response.status_code == 200
    assert len(response.json()["items"]) == 1


def test_invalid_paging_is_rejected(client, signed_in, member_project):
    project_id = member_project("Paging")
    for path in ("requests", "usage"):
        for query in ("limit=0", "limit=201", "cursor=bad"):
            response = client.get(f"/api/v1/projects/{project_id}/{path}?{query}")
            assert response.status_code == 422


def test_pages_with_equal_timestamps_neither_repeat_nor_skip(
    client, signed_in, member_project, make_request, engine
):
    project_id = member_project("Equal timestamps")
    request_ids = [make_request(project_id) for _ in range(120)]
    stamp = datetime(2026, 1, 1, tzinfo=UTC)
    with engine.begin() as connection:
        connection.execute(update(tables.request).values(created_at=stamp, updated_at=stamp))
    seen = []
    cursor = None
    while True:
        query = "limit=7" if cursor is None else f"limit=7&cursor={cursor}"
        page = client.get(f"/api/v1/projects/{project_id}/requests?{query}").json()
        seen.extend(item["data"]["request_id"] for item in page["items"])
        cursor = page["nextCursor"]
        if cursor is None:
            break
    assert len(seen) == len(request_ids)
    assert len(set(seen)) == len(request_ids)
    assert set(seen) == set(request_ids)


def test_row_inserted_while_paging_does_not_shift_results(
    client, signed_in, member_project, make_request, engine
):
    project_id = member_project("Stable cursor")
    original = [make_request(project_id) for _ in range(10)]
    first = client.get(f"/api/v1/projects/{project_id}/requests?limit=5").json()
    cursor = first["nextCursor"]
    inserted = make_request(project_id)
    second = client.get(f"/api/v1/projects/{project_id}/requests?limit=5&cursor={cursor}").json()
    ids = [item["data"]["request_id"] for item in first["items"] + second["items"]]
    assert inserted not in ids
    assert len(ids) == 10
    assert len(set(ids)) == 10
    assert set(ids) == set(original)


def test_terminal_requests_beyond_100_are_only_in_the_list(client, signed_in, member_project, make_request):
    project_id = member_project("Old terminal")
    request_ids = [make_request(project_id, status="merged") for _ in range(105)]
    listed = client.get(f"/api/v1/projects/{project_id}/requests?limit=200").json()["items"]
    snapshot = client.get(f"/api/v1/projects/{project_id}/snapshot").json()["requests"]
    assert {item["data"]["request_id"] for item in listed} == set(request_ids)
    assert len(snapshot) == 100


def test_details_and_stage_runs_match_snapshot(client, signed_in, member_project, seed_gate):
    project_id = member_project("Details")
    seeded = seed_gate(project_id)
    snapshot = client.get(f"/api/v1/projects/{project_id}/snapshot").json()
    detail = client.get(f"/api/v1/projects/{project_id}/requests/{seeded.request_id}")
    assert detail.status_code == 200
    body = detail.json()
    assert body["request"] == next(
        item for item in snapshot["requests"] if item["data"]["request_id"] == seeded.request_id
    )
    for key in ("tasks", "gates", "stageRuns", "attempts", "artifacts"):
        assert body[key] == snapshot[key]
    run = body["stageRuns"][0]["data"]["stage_run_id"]
    run_detail = client.get(f"/api/v1/projects/{project_id}/stage-runs/{run}")
    assert run_detail.status_code == 200
    assert run_detail.json()["stageRun"] == body["stageRuns"][0]


def test_usage_with_null_totals_stays_null(client, signed_in, member_project, seed_gate, engine):
    project_id = member_project("Null usage")
    seed_gate(project_id)
    with engine.begin() as connection:
        attempt_id = connection.scalar(
            select(tables.attempt.c.id).where(tables.attempt.c.project_id == project_id)
        )
        connection.execute(
            insert(tables.usage_record).values(
                project_id=project_id,
                id="usage-null",
                attempt_id=attempt_id,
                provider="provider",
                source_namespace="source",
                provider_call_id="call-null",
                payload={
                    "provider": "provider",
                    "source_namespace": "source",
                    "provider_call_id": "call-null",
                },
            )
        )
    response = client.get(f"/api/v1/projects/{project_id}/usage?limit=1")
    assert response.status_code == 200
    assert response.json()["items"][0]["input_total"] is None
    assert response.json()["items"][0]["output_total"] is None


def test_lists_and_details_hide_other_projects(
    client, signed_in, member_project, seed_gate, make_project, engine
):
    visible = member_project("Visible")
    hidden = make_project("Hidden")
    hidden_request = seed_gate(hidden).request_id
    with engine.connect() as conn:
        hidden_run = conn.scalar(
            select(tables.stage_run.c.id).where(tables.stage_run.c.request_id == hidden_request)
        )
    paths = (
        f"{hidden}/requests",
        f"{hidden}/usage",
        f"{hidden}/requests/{hidden_request}",
        f"{hidden}/stage-runs/{hidden_run}",
        f"{visible}/requests/{hidden_request}",
        f"{visible}/stage-runs/{hidden_run}",
        f"{visible}/requests/missing",
        f"{visible}/stage-runs/missing",
        f"{visible}/requests/%00",
        f"{visible}/stage-runs/%00",
        "missing/requests",
        "missing/usage",
        "%00/requests",
        "%00/usage",
    )
    bodies = []
    for path in paths:
        response = client.get(f"/api/v1/projects/{path}")
        assert response.status_code == 404
        body = response.json()
        body.pop("trace_id")
        bodies.append(body)
    assert all(body == bodies[0] for body in bodies)


def test_details_match_the_snapshot(client, signed_in, owner, engine, app):
    seeds = json.loads((Path(__file__).parents[1] / "fixtures/studio-seed.json").read_text())
    with engine.begin() as conn:
        seed(
            conn,
            BlobStore(app.state.settings.data_dir),
            seeds,
            member_of={item["projectId"] for item in seeds},
            actor_id=owner,
        )
    project = "fixture-workspace"
    snapshot = client.get(f"/api/v1/projects/{project}/snapshot").json()
    for request in snapshot["requests"]:
        rid = request["data"]["request_id"]
        detail = client.get(f"/api/v1/projects/{project}/requests/{rid}").json()
        assert detail["request"] == request
        for key in ("tasks", "stageRuns", "artifacts"):
            assert detail[key] == [item for item in snapshot[key] if item["data"]["request_id"] == rid]
        assert detail["gates"] == [item for item in snapshot["gates"] if item["requestId"] == rid]
        run_ids = {item["data"]["stage_run_id"] for item in detail["stageRuns"]}
        assert detail["attempts"] == [
            item for item in snapshot["attempts"] if item["data"]["stage_run_id"] in run_ids
        ]
        for run in detail["stageRuns"]:
            run_id = run["data"]["stage_run_id"]
            actual = client.get(f"/api/v1/projects/{project}/stage-runs/{run_id}").json()
            assert actual["stageRun"] == run
            assert actual["attempts"] == [
                item for item in detail["attempts"] if item["data"]["stage_run_id"] == run_id
            ]
            assert actual["artifacts"] == [
                item for item in detail["artifacts"] if item["data"]["stage_run_id"] == run_id
            ]
    items = client.get(f"/api/v1/projects/{project}/requests?limit=200").json()["items"]
    assert items == sorted(
        snapshot["requests"], key=lambda item: (item["createdAt"], item["data"]["request_id"]), reverse=True
    )


def test_statement_count_is_independent_of_the_page_size(
    client, signed_in, member_project, make_request, engine
):
    project = member_project("Count")
    for _ in range(50):
        make_request(project)
    counts = []

    def before(*args):
        counts[-1] += 1

    event.listen(engine, "before_cursor_execute", before)
    try:
        for limit in (5, 50):
            counts.append(0)
            assert client.get(f"/api/v1/projects/{project}/requests?limit={limit}").status_code == 200
    finally:
        event.remove(engine, "before_cursor_execute", before)
    assert counts[0] == counts[1]


def test_cross_route_cursors_and_limit_codes(client, signed_in, member_project):
    project = member_project("Cursor")
    for route, cursor in (
        ("requests", encode_cursor("42", "id")),
        ("usage", encode_cursor(datetime.now(UTC), "id")),
    ):
        response = client.get(f"/api/v1/projects/{project}/{route}?cursor={cursor}")
        assert response.status_code == 422
        assert response.json()["code"] == "invalid_cursor"
        for limit in (0, 201):
            response = client.get(f"/api/v1/projects/{project}/{route}?limit={limit}")
            assert response.status_code == 422
            assert response.json()["code"] == "invalid_limit"


def test_old_head_evidence_blocks_in_detail_too(
    client, signed_in, member_project, seed_gate, add_artifact, engine
):
    project = member_project("Old evidence")
    seeded = seed_gate(project, kind="pr", head_sha="a" * 40)
    artifact_id = add_artifact(seeded, "evidence", {"criteria": []})
    with engine.begin() as conn:
        conn.execute(
            update(tables.artifact).where(tables.artifact.c.id == artifact_id).values(head_sha="b" * 40)
        )
    snapshot = client.get(f"/api/v1/projects/{project}/snapshot").json()
    detail = client.get(f"/api/v1/projects/{project}/requests/{seeded.request_id}").json()
    assert detail["gates"] == snapshot["gates"]
    assert "evidence_missing" in detail["gates"][0]["blockers"]


def test_usage_newest_first_across_pages(client, signed_in, member_project, seed_gate, engine):
    project = member_project("Usage pages")
    seed_gate(project)
    with engine.begin() as conn:
        attempt = conn.scalar(select(tables.attempt.c.id).where(tables.attempt.c.project_id == project))
        for index in range(3):
            conn.execute(
                insert(tables.usage_record).values(
                    project_id=project,
                    id=f"u{index}",
                    attempt_id=attempt,
                    provider="provider",
                    source_namespace="source",
                    provider_call_id=f"call{index}",
                    payload={
                        "provider": "provider",
                        "source_namespace": "source",
                        "provider_call_id": f"call{index}",
                    },
                )
            )
    first = client.get(f"/api/v1/projects/{project}/usage?limit=2").json()
    second = client.get(f"/api/v1/projects/{project}/usage?limit=2&cursor={first['nextCursor']}").json()
    items = first["items"] + second["items"]
    assert [item["provider_call_id"] for item in items] == ["call2", "call1", "call0"]
    assert all(item["input_total"] is None and item["output_total"] is None for item in items)
    assert second["nextCursor"] is None


def test_plan_gate_includes_runtime_and_is_project_scoped(client, signed_in, member_project, seed_gate):
    project = member_project("Runtime gate")
    gate = seed_gate(project)
    response = client.get(f"/api/v1/projects/{project}/requests/{gate.request_id}")
    assert response.status_code == 200
    runtime = next(g for g in response.json()["gates"] if g["gate"] == "plan")["runtime"]
    assert runtime == {
        "cli": "claude",
        "available": True,
        "reason": None,
    }
    other = member_project("Other runtime gate")
    assert client.get(f"/api/v1/projects/{other}/requests/{gate.request_id}").status_code == 404


def test_plan_runtime_tracks_profile_and_approval_time(
    client, app, signed_in, member_project, seed_gate, engine, owner
):
    project = member_project("Plan runtime")
    gate = seed_gate(project)
    with engine.begin() as conn:
        conn.execute(
            update(tables.gate)
            .where(tables.gate.c.gate_run_id == gate.gate_run_id)
            .values(
                enabled_clis=None,
                scope_digest=None,
                config_version=None,
                scope_plan_version=None,
                revision=tables.gate.c.revision + 1,
            )
        )
    app.state.settings = app.state.settings.model_copy(update={"execution": "claude"})
    url = f"/api/v1/projects/{project}/requests/{gate.request_id}"

    def runtime():
        return next(g for g in client.get(url).json()["gates"] if g["gate"] == "plan")["runtime"]

    assert runtime()["reason"] == "cli_not_allowed"
    now = datetime.now(UTC)
    with engine.begin() as conn:
        conn.execute(
            insert(tables.runtime_profile).values(
                id="claude-linux",
                cli="claude",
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
        conn.execute(
            insert(tables.runtime_account).values(
                id="test", provider="anthropic", label="test", status="active"
            )
        )
        for model in {app.state.settings.claude_model_cheap, app.state.settings.claude_model_strong}:
            conn.execute(
                insert(tables.runtime_account_model).values(
                    allowed=True,
                    account_id="test",
                    model=model,
                    status="available",
                    source="fake",
                    checked_at=now,
                )
            )
    assert runtime()["available"] is True, runtime()
    assert runtime()["cli"] == "claude"
    with engine.begin() as conn:
        conn.execute(
            update(tables.runtime_account)
            .where(tables.runtime_account.c.id == "test")
            .values(status="revoked", revoked_at=now)
        )
    assert runtime()["reason"] == "cli_not_allowed"
    with engine.begin() as conn:
        conn.execute(
            update(tables.runtime_account)
            .where(tables.runtime_account.c.id == "test")
            .values(status="active", revoked_at=None)
        )
        conn.execute(
            insert(tables.approval).values(
                project_id=project,
                request_id=gate.request_id,
                id="approval",
                gate_run_id=gate.gate_run_id,
                gate="plan",
                target_id=gate.request_id,
                revision=1,
                digest=gate.digest,
                decision="approved",
                actor_id=owner,
                decided_at=now,
                active=True,
                enabled_clis=["claude"],
                scope_digest="a" * 64,
                config_version="test",
                scope_plan_version=1,
            )
        )
        conn.execute(
            insert(tables.runtime_profile).values(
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
    assert runtime()["available"] is True
    assert runtime()["cli"] == "claude"
