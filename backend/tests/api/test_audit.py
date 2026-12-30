def test_audit_and_guardrails_routes(client, signed_in, member_project):
    project = member_project("Audit")
    for suffix in ("audit", "guardrails"):
        response = client.get(f"/api/v1/projects/{project}/{suffix}")
        assert response.status_code == 200


def test_audit_equal_timestamps_paging_filters_and_redaction(
    client, signed_in, member_project, make_project, seed_gate, owner, engine
):
    from datetime import UTC, datetime, timedelta

    from sqlalchemy import insert

    from aegisflow.db import tables as t

    project = member_project("Audit paging")
    other = make_project("Other")
    stamp = datetime(2026, 1, 1, tzinfo=UTC)
    gates = [seed_gate(project) for _ in range(6)]
    marker = "private" + "-marker"
    with engine.begin() as conn:
        for i, gate in enumerate(gates):
            conn.execute(
                insert(t.approval).values(
                    project_id=project,
                    id=f"approval-{i}",
                    request_id=gate.request_id,
                    gate_run_id=gate.gate_run_id,
                    gate=gate.kind,
                    target_id=gate.request_id,
                    revision=1,
                    digest=gate.digest,
                    decision="approved",
                    actor_id=owner,
                    comment=marker,
                    decided_at=stamp,
                )
            )
            conn.execute(
                insert(t.manager_decision).values(
                    project_id=project,
                    id=f"decision-{i}",
                    request_id=gate.request_id,
                    code="extra_attempt",
                    cause="temporary",
                    action="granted",
                    remaining_retries=0,
                    at=stamp,
                )
            )
            conn.execute(
                insert(t.audit_log).values(
                    project_id=project, actor_id=owner, action="test", detail={"private": marker}, at=stamp
                )
            )
            conn.execute(
                insert(t.event).values(
                    project_id=project,
                    stream_seq=100 + i,
                    schema_version="1",
                    type="create",
                    payload={"private": marker}
                    | ({"requestId": gate.request_id, "newTokens": 20} if i == 0 else {}),
                    actor_id=owner,
                    created_at=stamp,
                )
            )
        conn.execute(
            insert(t.audit_log).values(project_id=project, actor_id=owner, action="test", detail={}, at=stamp)
        )
        conn.execute(
            insert(t.audit_log).values(project_id=other, actor_id=owner, action="test", detail={}, at=stamp)
        )
    path = f"/api/v1/projects/{project}/audit"
    first = client.get(path, params={"limit": 4}).json()
    with engine.begin() as conn:
        conn.execute(
            insert(t.audit_log).values(
                project_id=project, actor_id=owner, action="new", detail={}, at=stamp + timedelta(days=1)
            )
        )
    rows = first["items"]
    cursor = first["nextCursor"]
    while cursor:
        page = client.get(path, params={"limit": 4, "cursor": cursor}).json()
        rows += page["items"]
        cursor = page["nextCursor"]
    keys = [(r["at"], r["source"], r["id"]) for r in rows]
    assert len(keys) == 25
    assert len(set(keys)) == 25
    assert keys == sorted(keys, reverse=True)
    assert marker not in str(rows)
    assert any(row["detailOmitted"] for row in rows)
    assert all(row["detailOmitted"] for row in rows if row["source"] == "approval")
    for source in ("approval", "manager_decision", "audit_log", "event"):
        result = client.get(path, params={"source": source}).json()["items"]
        assert result and all(row["source"] == source for row in result)
    result = client.get(path, params={"requestId": gates[0].request_id}).json()["items"]
    assert {row["source"] for row in result} == {"approval", "manager_decision", "event"}
    assert client.get(f"/api/v1/projects/{other}/audit").status_code == 404
    for params in ({"limit": 0}, {"limit": 201}, {"cursor": "bad"}):
        assert client.get(path, params=params).status_code == 422


def test_guardrails_counts_and_global_audit_access(
    client, signed_in, member_project, make_request, seed_gate, owner, engine, app
):
    from sqlalchemy import insert, update

    from aegisflow.api.security import require_actor
    from aegisflow.api.sessions import Actor
    from aegisflow.db import tables as t

    project = member_project("Guardrails")
    request_id = make_request(project, status="blocked", blocked_reason="waiting_dependency")
    gate = seed_gate(project)
    make_request(project, status="blocked", blocked_reason=None)
    with engine.begin() as conn:
        conn.execute(
            insert(t.manager_decision).values(
                project_id=project,
                id="old-rule",
                request_id=request_id,
                code="extra_attempt",
                cause="temporary",
                action="granted",
                remaining_retries=0,
            )
        )
        conn.execute(update(t.attempt).where(t.attempt.c.project_id == project).values(error_kind="timeout"))
        conn.execute(
            insert(t.approval).values(
                project_id=project,
                id="approval-current",
                request_id=gate.request_id,
                gate_run_id=gate.gate_run_id,
                gate=gate.kind,
                target_id=gate.request_id,
                revision=1,
                digest=gate.digest,
                decision="approved",
                actor_id=owner,
            )
        )
        for number, action in enumerate(("granted", "retry_limit")):
            conn.execute(
                insert(t.manager_decision).values(
                    project_id=project,
                    id=f"d-{number}",
                    request_id=request_id,
                    code="extra_attempt",
                    cause="temporary",
                    action=action,
                    remaining_retries=0,
                    rule="extra_attempt.temporary",
                )
            )
        conn.execute(insert(t.audit_log).values(action="owner.init", detail={}))
    body = client.get(f"/api/v1/projects/{project}/guardrails").json()
    assert body["decisions"]["extra_attempt.temporary"] == 2
    assert body["attempts"]["timeout"] == 1
    assert body["gates"]["approved"] == 1
    assert body["extraGranted"] == 2
    assert body["decisionsMissingRule"] == 1
    assert body["blockedMissingReason"] == 1
    assert body["extraRefused"] == 1
    assert body["blocked"]["waiting_dependency"] == 1
    assert body["sandboxSlots"] > 0
    assert len(client.get("/api/v1/audit").json()["items"]) == 1
    app.dependency_overrides[require_actor] = lambda: Actor(id="manager", kind="manager")
    try:
        assert client.get("/api/v1/audit").status_code == 404
    finally:
        app.dependency_overrides.clear()


def test_explain_limits_each_source_with_large_history(
    client, signed_in, member_project, seed_gate, owner, engine
):
    from sqlalchemy import select, text

    from aegisflow.api.audit import _query
    from aegisflow.db import tables as t

    project = member_project("Explain")
    gate = seed_gate(project)
    with engine.begin() as conn:
        stage = conn.scalar(select(t.stage_run.c.stage_id).where(t.stage_run.c.id == gate.gate_run_id))
        args = {
            "project": project,
            "request": gate.request_id,
            "actor": owner,
            "stage": stage,
            "digest": gate.digest,
        }
        statements = (
            "INSERT INTO stage_run (project_id,id,request_id,stage_id,scope,revision,status) "
            "SELECT :project,'perf-'||n,:request,:stage,'request',1,'waiting_approval' "
            "FROM generate_series(1,5000) n",
            "INSERT INTO gate (project_id,gate_run_id,request_id,kind,target_revision,revision,digest) "
            "SELECT :project,'perf-'||n,:request,'plan',1,1,:digest FROM generate_series(1,5000) n",
            "INSERT INTO approval (project_id,id,request_id,gate_run_id,gate,target_id,revision,digest,"
            "decision,actor_id) "
            "SELECT :project,'perf-'||n,:request,'perf-'||n,'plan',:request,1,:digest,'approved',:actor "
            "FROM generate_series(1,5000) n",
            "INSERT INTO manager_decision (project_id,id,request_id,code,cause,action,remaining_retries) "
            "SELECT :project,'perf-'||n,:request,'extra_attempt','temporary','granted',0 "
            "FROM generate_series(1,5000) n",
            "INSERT INTO audit_log (project_id,actor_id,action,detail) "
            "SELECT :project,:actor,'create','{}'::jsonb FROM generate_series(1,5000)",
            "INSERT INTO event (project_id,stream_seq,schema_version,type,payload,actor_id) "
            "SELECT :project,n,'1','create','{}'::jsonb,:actor FROM generate_series(1,5000) n",
        )
        for statement in statements:
            conn.execute(text(statement), args)
        query = _query(project, None, None, None, 4)
        assert query is not None
        sql = str(query.compile(dialect=conn.dialect, compile_kwargs={"literal_binds": True}))
        explain = conn.exec_driver_sql("EXPLAIN (ANALYZE, FORMAT JSON) " + sql).scalar_one()[0]
        plan = explain["Plan"]
        print(f"EXPLAIN execution_ms={explain['Execution Time']}")

    def limited_relations(node, under_limit=False):
        under_limit = under_limit or node["Node Type"] == "Limit"
        found = {node["Relation Name"]} if under_limit and "Relation Name" in node else set()
        for child in node.get("Plans", []):
            found.update(limited_relations(child, under_limit))
        return found

    # Bỏ Limit ngoài cùng: mỗi nguồn vẫn phải nằm dưới một Limit riêng.
    children = plan.get("Plans", [])
    relations = set().union(*(limited_relations(child) for child in children))
    assert {"audit_log", "manager_decision", "approval", "event"} <= relations


def test_unlisted_null_detail_is_reported_as_omitted(client, signed_in, member_project, engine):
    from sqlalchemy import insert

    from aegisflow.db import tables as t

    project = member_project("Null detail")
    with engine.begin() as conn:
        conn.execute(insert(t.audit_log).values(project_id=project, action="test", detail={"unknown": None}))
    item = client.get(f"/api/v1/projects/{project}/audit").json()["items"][0]
    assert item["detail"] == {}
    assert item["detailOmitted"] is True


def test_guardrails_period_and_rejected_gate(client, signed_in, member_project, seed_gate, owner, engine):
    from sqlalchemy import func, insert, text

    from aegisflow.db import tables as t

    project = member_project("Guardrails period")
    ages = {"rejected": "29 days 23 hours", "approved": "30 days 1 hour"}
    with engine.begin() as conn:
        for decision, age in ages.items():
            gate = seed_gate(project)
            at = func.now() - text(f"interval '{age}'")
            conn.execute(
                insert(t.approval).values(
                    project_id=project,
                    id=f"approval-{decision}",
                    request_id=gate.request_id,
                    gate_run_id=gate.gate_run_id,
                    gate=gate.kind,
                    target_id=gate.request_id,
                    revision=1,
                    digest=gate.digest,
                    decision=decision,
                    actor_id=owner,
                    decided_at=at,
                )
            )
            conn.execute(
                insert(t.manager_decision).values(
                    project_id=project,
                    id=f"decision-{decision}",
                    request_id=gate.request_id,
                    code="extra_attempt",
                    cause="temporary",
                    action="granted",
                    remaining_retries=0,
                    rule="extra_attempt.temporary",
                    at=at,
                )
            )
    body = client.get(f"/api/v1/projects/{project}/guardrails").json()
    assert body["gates"] == {"rejected": 1}
    assert body["decisions"] == {"extra_attempt.temporary": 1}
    assert body["extraGranted"] == 1


def test_guardrails_ignore_route_decisions(
    client, signed_in, member_project, make_request, engine, monkeypatch
):
    from datetime import UTC, datetime

    from sqlalchemy import insert, literal

    from aegisflow.api import guardrails
    from aegisflow.db import tables as t

    project = member_project("Route decisions")
    request_id = make_request(project)
    monkeypatch.setattr(guardrails.func, "clock_timestamp", lambda: literal(datetime(2030, 1, 1, tzinfo=UTC)))
    path = f"/api/v1/projects/{project}/guardrails"
    before = client.get(path).json()
    with engine.begin() as conn:
        for index, action in enumerate(("choose", "block")):
            conn.execute(
                insert(t.manager_decision).values(
                    project_id=project,
                    request_id=request_id,
                    id=f"route-{index}",
                    code="route_chosen" if index == 0 else "no_account",
                    cause="route",
                    action=action,
                    remaining_retries=0,
                    at=datetime(2029, 12, 31, tzinfo=UTC),
                    rule=None if index == 0 else "unexpected.rule",
                )
            )
    assert client.get(path).json() == before
