def test_empty_report_is_waiting(client, signed_in, member_project, make_request):
    project = member_project("Quality")
    request = make_request(project)
    response = client.get(f"/api/v1/projects/{project}/requests/{request}/test-report")
    assert response.status_code == 200
    report = response.json()
    assert report["state"] == "waiting"
    assert report["criteria"] == []
    assert report["suites"] == []
    assert report["scanned"] is False
    assert report["findings"] == []
    assert report["reasons"] == []


def test_access_matches_missing(client, signed_in, member_project, make_project, make_request):
    project = member_project("Visible")
    hidden = make_project("Hidden")
    foreign = make_request(hidden)
    paths = (
        f"/api/v1/projects/{project}/requests/missing/test-report",
        f"/api/v1/projects/{project}/requests/{foreign}/test-report",
        f"/api/v1/projects/{hidden}/requests/{foreign}/test-report",
    )
    responses = [client.get(path) for path in paths]
    assert all(response.status_code == 404 for response in responses)
    assert len({str({k: v for k, v in r.json().items() if k != "trace_id"}) for r in responses}) == 1


def test_current_verify_previous_and_scan(client, signed_in, member_project, seed_gate, add_artifact):
    project = member_project("Reports")
    seed = seed_gate(project, head_sha="b" * 40)
    path = f"/api/v1/projects/{project}/requests/{seed.request_id}/test-report"

    def verify(count):
        return dict(
            scope="request",
            snapshot_id="snapshot",
            head_sha="b" * 40,
            commands=[dict(cmd="test", exit_code=0, duration_s=1, output_tail="")],
            suites=[dict(id="unit", executed=count, passed=count, failed=0, skipped=0, test_ids=["case"])],
            passed=True,
        )

    add_artifact(seed, "verify", verify(3), head_sha="a" * 40)
    assert client.get(path).json()["suites"] == []
    add_artifact(seed, "verify", verify(3), head_sha="b" * 40)
    add_artifact(seed, "verify", verify(2), head_sha="b" * 40)
    report = client.get(path).json()
    assert report["suites"][0]["executed"] == 2
    assert report["suites"][0]["previousExecuted"] == 3
    assert report["scanned"] is False
    add_artifact(seed, "security", dict(findings=[], llm_notes="", passed=True), head_sha="b" * 40)
    report = client.get(path).json()
    assert report["scanned"] is True
    assert report["findings"] == []


def test_query_count_is_bounded(client, signed_in, member_project, seed_gate, add_artifact, engine):
    from sqlalchemy import event

    project = member_project("Count")
    seed = seed_gate(project, head_sha="b" * 40)
    request = seed.request_id
    for _ in range(30):
        add_artifact(seed, "security", dict(findings=[], llm_notes="", passed=True), head_sha="b" * 40)
    statements = []
    impact_query = []

    def count(conn, cursor, statement, parameters, context, executemany):
        statements.append(statement)
        if "row_number() OVER" in statement:
            impact_query.append((statement, parameters))

    event.listen(engine, "before_cursor_execute", count)
    try:
        response = client.get(f"/api/v1/projects/{project}/requests/{request}/test-report")
    finally:
        event.remove(engine, "before_cursor_execute", count)
    assert response.status_code == 200
    assert len(statements) <= 8
    assert len(impact_query) == 1
    with engine.connect() as conn:
        plan = conn.exec_driver_sql(
            "EXPLAIN (ANALYZE, FORMAT JSON) " + impact_query[0][0], impact_query[0][1]
        )
        assert plan.scalar_one()[0]["Plan"]


def test_refusal_and_malformed_reason(client, signed_in, member_project, seed_gate, engine, app):
    from uuid import uuid4

    from sqlalchemy import insert, update

    from aegisflow.db import tables as t
    from aegisflow.events import append_event

    project = member_project("Refusal")
    seed = seed_gate(project, head_sha="b" * 40)
    stage = next(
        name
        for name, value in app.state.registry.stages.items()
        if any(output.name == "review" for output in value.all_outputs)
    )
    run, attempt = uuid4().hex, uuid4().hex
    path = f"/api/v1/projects/{project}/requests/{seed.request_id}/test-report"
    with engine.begin() as conn:
        conn.execute(
            insert(t.stage_run).values(
                project_id=project,
                request_id=seed.request_id,
                id=run,
                stage_id=stage,
                scope="request",
                revision=1,
                status="failed",
            )
        )
        conn.execute(
            insert(t.attempt).values(
                project_id=project,
                request_id=seed.request_id,
                stage_run_id=run,
                id=attempt,
                generation=1,
                policy_epoch=0,
                ended_at=__import__("datetime").datetime.now(__import__("datetime").UTC),
            )
        )
        append_event(
            conn,
            project,
            "stage.failed",
            {"attemptId": attempt, "reasons": [{"code": "criteria_missing", "items": ["AC-1"]}]},
            actor_id=None,
        )
    report = client.get(path).json()
    assert report["state"] == "refused"
    assert report["reasons"] == [{"code": "criteria_missing", "items": ["AC-1"]}]
    with engine.begin() as conn:
        conn.execute(
            update(t.event)
            .where(t.event.c.project_id == project, t.event.c.type == "stage.failed")
            .values(payload={"attemptId": attempt, "reasons": [{"code": 4}]})
        )
    assert client.get(path).json()["reasons"] == [{"code": "unknown", "items": []}]


def test_criteria_agree_with_seal_and_sealed_state(
    client, signed_in, member_project, seed_gate, add_artifact, engine, app
):
    from sqlalchemy import select, update

    from aegisflow.contracts.artifacts import Verify
    from aegisflow.db import tables as t
    from aegisflow.execution.fake_plan_content import _acceptance, _plan
    from aegisflow.quality.criteria import VerifyRecord, build_matrix

    project = member_project("Criteria")
    seed = seed_gate(project, head_sha="b" * 40, base_sha="a" * 40)
    with engine.begin() as conn:
        request = conn.execute(select(t.request).where(t.request.c.id == seed.request_id)).one()
        acceptance = _acceptance()
        plan = _plan(request, 1, request.base_sha, acceptance, app.state.registry, "TASK-001")
        conn.execute(
            update(t.plan)
            .where(t.plan.c.request_id == seed.request_id)
            .values(payload=plan.model_dump(mode="json"))
        )
    add_artifact(seed, "acceptance", acceptance.model_dump(mode="json"))
    check = acceptance.criteria[0].test
    assert check is not None
    verify = Verify.model_validate(
        dict(
            scope="request",
            snapshot_id="snapshot",
            head_sha="b" * 40,
            commands=[dict(cmd="test", exit_code=0, duration_s=1, output_tail="")],
            suites=[
                dict(id=check.suite, executed=1, passed=1, failed=0, skipped=0, test_ids=[check.test_id])
            ],
            passed=True,
        )
    )
    verify_id = add_artifact(seed, "verify", verify.model_dump(mode="json"), head_sha="b" * 40)
    matrix = build_matrix(
        plan,
        acceptance,
        head_sha="b" * 40,
        final=VerifyRecord(artifact_id=verify_id, verify=verify),
        tasks=(),
    )
    path = f"/api/v1/projects/{project}/requests/{seed.request_id}/test-report"
    report = client.get(path).json()
    assert [c["result"] for c in report["criteria"]] == [c.result for c in matrix]
    evidence = dict(
        base_sha="a" * 40,
        head_sha="b" * 40,
        plan_digest="a" * 64,
        config_digest="a" * 64,
        task_checkpoints=[],
        criteria=[c.model_dump(mode="json") for c in matrix],
        verify_id=verify_id,
        security_id="security",
        review_id="review",
        digest="a" * 64,
    )
    add_artifact(seed, "evidence", evidence, head_sha="b" * 40)
    report = client.get(path).json()
    assert report["state"] == "sealed"
    assert [c["result"] for c in report["criteria"]] == [c.result for c in matrix]


def test_report_truncates_criteria_and_findings(client, signed_in, member_project, seed_gate, add_artifact):
    from aegisflow.execution.fake_plan_content import _acceptance

    project = member_project("Limits")
    seed = seed_gate(project, head_sha="b" * 40)
    source = _acceptance().criteria[0].model_dump(mode="json")
    criteria = [dict(source, id=f"AC-{i}") for i in range(201)]
    finding = dict(tool="scanner", rule="rule", file="source.py", line=1, severity="low", status="open")
    add_artifact(seed, "acceptance", dict(criteria=criteria))
    add_artifact(
        seed, "security", dict(findings=[finding] * 501, llm_notes="", passed=True), head_sha="b" * 40
    )
    report = client.get(f"/api/v1/projects/{project}/requests/{seed.request_id}/test-report").json()
    assert report["truncated"] is True
    assert len(report["criteria"]) == 200
    assert len(report["findings"]) == 500


def test_task_impact_history_is_scoped_and_bounded(
    client, signed_in, member_project, make_project, seed_gate, engine, app
):
    from datetime import UTC, datetime
    from uuid import uuid4

    from sqlalchemy import insert

    from aegisflow.db import tables as t
    from tests.api.conftest import artifact_row

    project = member_project("Impact")
    seed = seed_gate(project)
    hidden = make_project("Hidden impact")
    other = seed_gate(hidden)
    stage = next(
        name
        for name, value in app.state.registry.stages.items()
        if any(output.name == "verify" for output in value.all_outputs)
    )
    places = [
        dict(path=f"src/{i}.py", line=i + 1, name="use", state="unknown", reason="dynamic")
        for i in range(100)
    ]
    impacts = [
        dict(state="broken", mode="map", counts=dict(broken=1), places=[], truncated=False),
        dict(state="ok", mode="map", counts=dict(checked=101), places=places, truncated=True),
    ]
    task = seed.task_ids["TASK-1"]
    with engine.begin() as conn:
        runs = []
        for index, impact in enumerate(impacts):
            run, attempt = uuid4().hex, uuid4().hex
            runs.append((run, attempt))
            conn.execute(
                insert(t.stage_run).values(
                    project_id=project,
                    request_id=seed.request_id,
                    id=run,
                    task_id=task,
                    stage_id=stage,
                    scope="task",
                    revision=1,
                    status="failed" if index == 0 else "succeeded",
                )
            )
            conn.execute(
                insert(t.attempt).values(
                    project_id=project,
                    request_id=seed.request_id,
                    stage_run_id=run,
                    id=attempt,
                    generation=1,
                    policy_epoch=0,
                )
            )
            content = dict(
                scope="task",
                snapshot_id="snapshot",
                commands=[],
                suites=[
                    dict(
                        id="related-unit", executed=3, passed=2, failed=1, skipped=1, test_ids=["a", "b", "c"]
                    )
                ]
                if index == 1
                else [],
                passed=False,
                impact=impact,
            )
            conn.execute(
                insert(t.artifact).values(
                    artifact_row(
                        project,
                        seed.request_id,
                        run,
                        attempt,
                        "verify",
                        scope="task",
                        task_id=task,
                        content=content,
                    )
                )
            )
        conn.execute(
            insert(t.manager_case).values(
                project_id=project,
                id=uuid4().hex,
                request_id=seed.request_id,
                stage_run_id=runs[0][0],
                attempt_id=runs[0][1],
                task_id=task,
                stage_id=stage,
                error_kind="test_fail",
                blocked_reason="test_fail",
                original_status="failed",
                signature="a" * 64,
                state="decided",
                action="back_to_task",
                repair_run_id=runs[1][0],
                ticket={},
                ended_at=datetime.now(UTC),
            )
        )
    path = f"/api/v1/projects/{project}/requests/{seed.request_id}/test-report"
    response = client.get(path)
    assert response.status_code == 200
    history = response.json()["impacts"]
    assert len(history) == 1
    assert history[0]["taskKey"] == "TASK-1"
    assert history[0]["current"]["state"] == "ok"
    assert history[0]["current"]["truncated"] is True
    assert len(history[0]["current"]["places"]) == 100
    assert history[0]["previous"]["state"] == "broken"
    assert history[0]["previousReturned"] is True
    assert history[0]["currentReturned"] is False
    assert history[0]["relatedTests"] == {"executed": 3, "passed": 2, "failed": 1, "skipped": 1}
    assert client.get(f"/api/v1/projects/{hidden}/requests/{other.request_id}/test-report").status_code == 404
    assert (
        client.get(f"/api/v1/projects/{project}/requests/{other.request_id}/test-report").status_code == 404
    )


def test_old_request_has_no_impacts(client, signed_in, member_project, make_request):
    project = member_project("Old impact")
    request = make_request(project)
    assert client.get(f"/api/v1/projects/{project}/requests/{request}/test-report").json()["impacts"] == []
