from datetime import UTC, datetime, timedelta
from zoneinfo import ZoneInfo

from sqlalchemy import event, func, insert, select, update

from aegisflow.db import tables as t


def _usage(conn, project, attempt, stamp, input_total, output_total):
    conn.execute(
        insert(t.usage_record).values(
            project_id=project,
            id=f"usage-{attempt}",
            attempt_id=attempt,
            provider="fake",
            source_namespace="test",
            provider_call_id=attempt,
            payload=dict(
                provider="fake",
                source_namespace="test",
                provider_call_id=attempt,
                observed_at=stamp.isoformat(),
                input_total=input_total,
                output_total=output_total,
            ),
        )
    )


def _approve(conn, gate, owner, stamp=None):
    conn.execute(
        insert(t.approval).values(
            project_id=gate.project_id,
            id=gate.gate_run_id,
            request_id=gate.request_id,
            gate_run_id=gate.gate_run_id,
            gate=gate.kind,
            target_id=gate.request_id,
            revision=1,
            digest=gate.digest,
            decision="approved",
            actor_id=owner,
            **({"decided_at": stamp} if stamp is not None else {}),
        )
    )


def test_portfolio_limits_projects_to_members(
    client, signed_in, member_project, make_project, seed_gate, engine
):
    visible = member_project("Visible portfolio")
    hidden = make_project("Hidden portfolio")
    gate = seed_gate(hidden)
    with engine.begin() as conn:
        attempt = conn.execute(select(t.attempt).where(t.attempt.c.request_id == gate.request_id)).one()
        _usage(conn, hidden, attempt.id, conn.scalar(select(func.now())), 1000, 2000)
    response = client.get("/api/v1/portfolio")
    assert response.status_code == 200
    body = response.json()
    assert {project["id"] for project in body["projects"]} == {visible}
    assert hidden not in response.text
    assert "Hidden portfolio" not in response.text
    assert gate.request_id not in response.text
    assert body["waitingForOwner"]["total"] == 0
    assert all(x["count"] == 0 for x in body["digest"]["entries"])


def test_portfolio_rejects_invalid_period(client, signed_in, member_project):
    member_project("Portfolio")
    now = datetime.now(UTC)
    for value in (
        (now + timedelta(days=1)).isoformat(),
        (now - timedelta(days=32)).isoformat(),
        "2026-01-01T00:00:00",
    ):
        assert client.get("/api/v1/portfolio", params={"since": value}).status_code == 422


def test_portfolio_counts_dependencies_and_cost(
    client, signed_in, member_project, make_project, make_request, bind_repository, seed_gate, engine, owner
):
    projects = (member_project("One"), member_project("Two"), make_project("Private"))
    p, second, hidden = projects
    binding = bind_repository(p, remote_sha="a" * 40, check_source="real")
    needed = make_request(p, status="running")
    dependent = make_request(p)
    make_request(second, status="paused")
    make_request(p, draft=True)
    make_request(hidden, title="Private request", status="failed")
    seeded = seed_gate(p)
    with engine.begin() as conn:
        now = conn.scalar(select(func.now()))
        conn.execute(
            insert(t.request_dependency).values(
                project_id=p, request_id=dependent, needs_request_id=needed, actor_id=owner
            )
        )
        conn.execute(
            insert(t.stage_run).values(
                project_id=p,
                id="queued",
                request_id=needed,
                stage_id=conn.scalar(select(t.stage_run.c.stage_id).limit(1)),
                scope="request",
                revision=1,
                status="queued",
            )
        )
        conn.execute(
            insert(t.stage_run).values(
                project_id=p,
                id="running",
                request_id=needed,
                stage_id=conn.scalar(select(t.stage_run.c.stage_id).limit(1)),
                scope="request",
                revision=1,
                status="running",
            )
        )
        attempt = conn.execute(select(t.attempt).where(t.attempt.c.request_id == seeded.request_id)).one()
        _usage(conn, p, attempt.id, now, 11, 7)
    result = client.get("/api/v1/portfolio")
    assert result.status_code == 200
    body = result.json()
    assert hidden not in result.text and "Private" not in result.text
    row = next(row for row in body["projects"] if row["id"] == p)
    assert row["openRequests"] == {
        "planning": 1,
        "running": 1,
        "waiting_approval": 1,
        "pr_open": 0,
        "paused": 0,
        "blocked": 0,
        "failed": 0,
    }
    assert row["runs"] == {"queued": 1, "running": 1}
    assert row["waitingDependencies"] == 1
    day = now.astimezone(ZoneInfo("Asia/Ho_Chi_Minh")).date().isoformat()
    cost = client.get(f"/api/v1/projects/{p}/usage/summary", params={"by": "day", "from": day, "to": day})
    assert row["tokensToday"] == cost.json()["total"]["spent"] == 18
    budget = client.get(f"/api/v1/projects/{p}/budget").json()
    assert row["dailyLimit"] == next(x["limit"] for x in budget["funds"] if x["scope"] == "project_day")
    with engine.begin() as conn:
        conn.execute(
            update(t.request).where(t.request.c.id == needed).values(status="merged", merge={"sha": "b" * 40})
        )
        conn.execute(
            update(t.repository_binding)
            .where(t.repository_binding.c.id == binding)
            .values(remote_sha="c" * 40)
        )
    assert client.get("/api/v1/portfolio").json()["projects"][0]["waitingDependencies"] == 1
    with engine.begin() as conn:
        conn.execute(
            update(t.request_dependency)
            .where(t.request_dependency.c.request_id == dependent)
            .values(proven_base_sha="c" * 40)
        )
    assert client.get("/api/v1/portfolio").json()["projects"][0]["waitingDependencies"] == 0


def test_portfolio_owner_queue(client, signed_in, member_project, make_request, add_gate, engine, owner):
    p = member_project("Owner queue")
    now = datetime.now(UTC) - timedelta(hours=2)
    expected, gates = [], {}
    for kind in ("plan", "design", "pr"):
        r = make_request(p, status="waiting_approval")
        gate = add_gate(p, r, kind, "feature")
        expected.append((r, kind))
        gates[r] = gate.gate_run_id
    blocked = make_request(p, status="blocked", blocked_reason="budget_exhausted", updated_at=now)
    failed = make_request(p, status="failed", blocked_reason="retry_limit", updated_at=now)
    cancelled = make_request(p, status="cancelled")
    dependent = make_request(p, status="blocked", blocked_reason="dependency_cancelled", updated_at=now)
    resumed = make_request(p, status="running", blocked_reason="dependency_cancelled")
    decided = make_request(p, status="waiting_approval")
    gate = add_gate(p, decided, "plan", "feature")
    with engine.begin() as conn:
        conn.execute(
            insert(t.request_dependency).values(
                project_id=p, request_id=dependent, needs_request_id=cancelled, actor_id=owner
            )
        )
        _approve(conn, gate, owner)
    response = client.get("/api/v1/portfolio").json()["waitingForOwner"]
    assert response["total"] == 6
    items = response["items"]
    assert {(x["requestId"], x["kind"]) for x in items} == set(
        expected + [(blocked, "blocked"), (failed, "failed"), (dependent, "dependency_cancelled")]
    )
    assert all(x["project"]["id"] == p and x["title"] == "Request" and x["key"] for x in items)
    assert {x["requestId"]: x["gateRunId"] for x in items if x["gateRunId"]} == gates
    assert not {resumed, decided} & {x["requestId"] for x in items}
    assert [x["since"] for x in items] == sorted(x["since"] for x in items)
    assert next(x for x in items if x["requestId"] == failed)["reason"] == "retry_limit"
    for _ in range(50):
        make_request(p, status="blocked", updated_at=now)
    queue = client.get("/api/v1/portfolio").json()["waitingForOwner"]
    assert queue["total"] == 56 and len(queue["items"]) == 50
    with engine.begin() as conn:
        conn.execute(update(t.request).where(t.request.c.id == blocked).values(status="running"))
    assert client.get("/api/v1/portfolio").json()["waitingForOwner"]["total"] == 55


def test_portfolio_digest_event_times_and_sources(
    client, signed_in, member_project, make_project, make_request, seed_gate, engine, owner
):
    p, hidden = member_project("Digest"), make_project("Hidden digest")
    since = datetime.now(UTC) - timedelta(hours=1)
    r = make_request(p, title="Never in digest", created_at=since, updated_at=since - timedelta(days=5))
    make_request(p, created_at=since - timedelta(microseconds=1))
    private = make_request(hidden, key="PRIVATE-1", created_at=since)
    seeded = seed_gate(p)
    with engine.begin() as conn:
        for project, request in ((p, r), (hidden, private)):
            for n, kind in enumerate(("request.merged", "stage.cli_switched", "stage.account_switched"), 1):
                conn.execute(
                    insert(t.event).values(
                        project_id=project,
                        stream_seq=n,
                        schema_version="1",
                        type=kind,
                        payload={"requestId": request},
                        created_at=since,
                    )
                )
        conn.execute(
            insert(t.event).values(
                project_id=p,
                stream_seq=4,
                schema_version="1",
                type="stage.cli_switched",
                payload={"requestId": r},
                created_at=since - timedelta(microseconds=1),
            )
        )
        conn.execute(
            insert(t.manager_decision).values(
                project_id=p,
                id="retry",
                request_id=r,
                code="retry",
                action="granted",
                cause="transient",
                remaining_retries=1,
                at=since,
            )
        )
        conn.execute(
            insert(t.manager_decision).values(
                project_id=p,
                id="owner",
                request_id=r,
                code="retry",
                action="granted",
                cause="owner",
                remaining_retries=1,
                at=since,
            )
        )
        _approve(conn, seeded, owner, since)
        attempt = conn.execute(select(t.attempt).where(t.attempt.c.request_id == seeded.request_id)).one()
        _usage(conn, p, attempt.id, since, 9, 2)
    response = client.get("/api/v1/portfolio", params={"since": since.isoformat()})
    assert response.status_code == 200
    digest = response.json()["digest"]
    entries = {x["code"]: x for x in digest["entries"]}
    assert {code: x["count"] for code, x in entries.items()} == {
        "requests_created": 2,
        "requests_merged": 1,
        "gates_decided": 1,
        "automatic_retries": 1,
        "cli_switches": 1,
        "account_switches": 1,
        "tokens_settled": 11,
    }
    assert "Never in digest" not in str(digest) and "PRIVATE" not in response.text
    assert all(x["sources"] and len(x["sources"]) <= 10 for x in entries.values())
    assert all(
        s["project"]["id"] == p and s["key"].startswith("REQ-")
        for x in entries.values()
        for s in x["sources"]
    )
    end = datetime.fromisoformat(digest["until"].replace("Z", "+00:00"))
    with engine.begin() as conn:
        conn.execute(
            update(t.event).where(t.event.c.project_id == p, t.event.c.stream_seq == 2).values(created_at=end)
        )
    following = client.get("/api/v1/portfolio", params={"since": digest["until"]}).json()["digest"]
    assert next(x["count"] for x in following["entries"] if x["code"] == "cli_switches") == 1
    default = client.get("/api/v1/portfolio").json()["digest"]

    def parse(value):
        return datetime.fromisoformat(value.replace("Z", "+00:00"))

    assert parse(default["until"]) - parse(default["since"]) == timedelta(days=1)
    with engine.connect() as conn:
        assert conn.scalar(select(func.count()).select_from(t.usage_record)) == 1


def test_portfolio_fixed_queries_read_only_snapshot(client, signed_in, member_project, engine):
    statements, isolation, readonly = [], [], []

    def capture(conn, cursor, statement, parameters, context, executemany):
        statements.append(statement)
        if "SELECT now()" in statement:
            cursor.execute("SHOW transaction_isolation")
            isolation.append(cursor.fetchone()[0])
            cursor.execute("SHOW transaction_read_only")
            readonly.append(cursor.fetchone()[0])

    for i in range(2):
        member_project(f"Project {i}")
    event.listen(engine, "before_cursor_execute", capture)
    try:
        first = client.get("/api/v1/portfolio")
        assert first.status_code == 200
        count = len(statements)
        event.remove(engine, "before_cursor_execute", capture)
        for i in range(2, 25):
            member_project(f"Project {i}")
        event.listen(engine, "before_cursor_execute", capture)
        statements.clear()
        second = client.get("/api/v1/portfolio")
        assert second.status_code == 200 and len(second.json()["projects"]) == 25
        assert len(statements) == count
        assert isolation == ["repeatable read", "repeatable read"]
        assert readonly == ["on", "on"]
        snapshot = statements[statements.index("SET TRANSACTION READ ONLY") :]
        assert all(s.lstrip().split()[0].upper() in {"SELECT", "WITH", "SET", "SHOW"} for s in snapshot)
    finally:
        event.remove(engine, "before_cursor_execute", capture)


def test_portfolio_digest_half_open_boundary_and_source_cap(
    client, signed_in, member_project, make_request, engine
):
    p = member_project("Boundary")
    since = datetime.now(UTC) - timedelta(hours=1)
    end = since + timedelta(minutes=30)
    for _ in range(12):
        make_request(p, created_at=since, title="Only in owner queue")
    at_end = make_request(p, created_at=end)
    make_request(p, created_at=since - timedelta(microseconds=1))

    def freeze(conn, cursor, statement, parameters, context, executemany):
        if statement.startswith("SELECT now()"):
            return "SELECT CAST(%(until)s AS timestamptz) AS now_1", {"until": end}
        return statement, parameters

    event.listen(engine, "before_cursor_execute", freeze, retval=True)
    try:
        first = client.get("/api/v1/portfolio", params={"since": since.isoformat()}).json()["digest"]
        created = next(x for x in first["entries"] if x["code"] == "requests_created")
        assert created["count"] == 12 and len(created["sources"]) == 10
        end += timedelta(microseconds=1)
        second = client.get("/api/v1/portfolio", params={"since": first["until"]}).json()["digest"]
        created = next(x for x in second["entries"] if x["code"] == "requests_created")
        assert created["count"] == 1
        with engine.connect() as conn:
            key = conn.scalar(select(t.request.c.key).where(t.request.c.id == at_end))
        assert [x["key"] for x in created["sources"]] == [key]
    finally:
        event.remove(engine, "before_cursor_execute", freeze)


def test_portfolio_unknown_usage_and_effective_limit(
    client, signed_in, member_project, seed_gate, engine, owner, app
):
    p, empty = member_project("Missing"), member_project("Empty")
    seeded = seed_gate(p)
    with engine.begin() as conn:
        now = conn.scalar(select(func.now()))
        attempt = conn.execute(select(t.attempt).where(t.attempt.c.request_id == seeded.request_id)).one()
        conn.execute(update(t.attempt).where(t.attempt.c.id == attempt.id).values(ended_at=now))
        conn.execute(
            insert(t.reservation).values(
                project_id=p,
                id="missing",
                request_id=seeded.request_id,
                attempt_id=attempt.id,
                reserved_tokens=20,
                spent_tokens=0,
                status="settled",
                settled_at=now,
            )
        )
        conn.execute(
            insert(t.budget_policy).values(
                project_id=p, revision=1, day_tokens=1234, alert_percent=80, actor_id=owner, reason="test"
            )
        )
    rows = {x["id"]: x for x in client.get("/api/v1/portfolio").json()["projects"]}
    assert rows[p]["tokensToday"] is None and rows[empty]["tokensToday"] == 0
    assert rows[p]["dailyLimit"] == 1234
    day = now.astimezone(ZoneInfo(app.state.budget_policy.timezone)).date().isoformat()
    with engine.begin() as conn:
        conn.execute(
            insert(t.budget_fund).values(
                project_id=p,
                id=f"p:{len(p)}:{p}:test",
                scope="project_day",
                scope_key=p,
                period=day,
                limit_tokens=5678,
            )
        )
    row = next(x for x in client.get("/api/v1/portfolio").json()["projects"] if x["id"] == p)
    cost = client.get(f"/api/v1/projects/{p}/usage/summary", params={"by": "day", "from": day, "to": day})
    budget = client.get(f"/api/v1/projects/{p}/budget").json()
    assert row["tokensToday"] == cost.json()["total"]["spent"] is None
    assert (
        row["dailyLimit"] == next(x["limit"] for x in budget["funds"] if x["scope"] == "project_day") == 5678
    )


def test_portfolio_queries_have_explain_analyze(client, signed_in, member_project, engine):
    member_project("Explain")
    plans = []
    in_snapshot = False

    def explain(conn, cursor, statement, parameters, context, executemany):
        nonlocal in_snapshot
        if statement == "SET TRANSACTION READ ONLY":
            in_snapshot = True
        elif in_snapshot and statement.lstrip().startswith("SELECT"):
            cursor.execute("EXPLAIN (ANALYZE, FORMAT JSON) " + statement, parameters)
            root = cursor.fetchone()[0][0]
            plans.append((root["Plan"]["Node Type"], root["Plan"]["Actual Rows"], root["Execution Time"]))

    event.listen(engine, "before_cursor_execute", explain)
    try:
        assert client.get("/api/v1/portfolio").status_code == 200
        assert len(plans) >= 10
        assert all(rows >= 0 and duration >= 0 for _, rows, duration in plans)
    finally:
        event.remove(engine, "before_cursor_execute", explain)


def test_portfolio_merge_checked_at_fallback(client, signed_in, member_project, make_request, engine):
    p = member_project("Merge fallback")
    since = datetime.now(UTC) - timedelta(hours=1)
    make_request(p, status="merged", merge={"state": "merged", "checkedAt": since.isoformat()})
    duplicate = make_request(p, status="merged", merge={"state": "merged", "checkedAt": since.isoformat()})
    make_request(p, status="merged", merge={"state": "merged", "checkedAt": "invalid"})
    make_request(p, status="merged", merge={"state": "merged", "checkedAt": "2026-01-01T00:00:00"})
    with engine.begin() as conn:
        conn.execute(
            insert(t.event).values(
                project_id=p,
                stream_seq=1,
                type="request.merged",
                schema_version="1",
                payload={"requestId": duplicate},
                created_at=since - timedelta(microseconds=1),
            )
        )
    response = client.get("/api/v1/portfolio", params={"since": since.isoformat()})
    assert response.status_code == 200
    merged = next(x for x in response.json()["digest"]["entries"] if x["code"] == "requests_merged")
    assert merged["count"] == 1 and len(merged["sources"]) == 1


def test_portfolio_does_not_load_old_usage(client, signed_in, member_project, seed_gate, engine):
    p = member_project("Old usage")
    now = datetime.now(UTC)
    ages = (timedelta(days=60), timedelta(days=20), timedelta(minutes=1))
    with engine.begin() as conn:
        for number, age in enumerate(ages, 1):
            request = seed_gate(p).request_id
            attempt = conn.execute(select(t.attempt).where(t.attempt.c.request_id == request)).one()
            _usage(conn, p, attempt.id, now - age, number, 0)
    loaded = []

    def rows(conn, cursor, statement, parameters, context, executemany):
        if "usage_record.payload" in statement.split("FROM")[0]:
            loaded.append(cursor.rowcount)

    event.listen(engine, "after_cursor_execute", rows)
    try:
        default = client.get("/api/v1/portfolio").json()["digest"]
        since = (now - timedelta(days=30)).isoformat()
        month = client.get("/api/v1/portfolio", params={"since": since}).json()["digest"]
    finally:
        event.remove(engine, "after_cursor_execute", rows)
    assert loaded == [1, 2]
    tokens = [
        next(x["count"] for x in d["entries"] if x["code"] == "tokens_settled") for d in (default, month)
    ]
    assert tokens == [3, 5]


def test_portfolio_reports_empty_quota_wait(client, signed_in, member_project):
    project = member_project("Quota")
    body = client.get("/api/v1/portfolio").json()
    overview = next(item for item in body["projects"] if item["id"] == project)
    assert overview["waitingQuota"] == 0
    assert overview["nextQuotaTryAt"] is None
    assert (
        next(item for item in body["digest"]["entries"] if item["code"] == "account_switches")["count"] == 0
    )


def test_quota_wait_views_count_live_requests_and_scope_projects(
    client, signed_in, member_project, make_project, make_request, engine, app
):
    from aegisflow.orchestration.claim import NotClaimed, claim
    from aegisflow.orchestration.quota_wait import wake
    from tests.api.test_gate_scope import profile
    from tests.orchestration.test_claim_route import NOW, account, policy

    visible = member_project("Quota visible")
    hidden = make_project("Quota hidden")
    workflow = app.state.registry.workflows["feature"]
    now = NOW
    due = NOW + timedelta(hours=1)
    profile(engine, "claude")
    planning_request = make_request(visible, status="planning")
    planning_run = "quota-planning"
    planning_stage = next(
        stage for stage in workflow.planning if app.state.registry.stages[stage].role == "planner"
    )
    with engine.begin() as conn:
        conn.execute(
            insert(t.stage_run).values(
                project_id=visible,
                request_id=planning_request,
                id=planning_run,
                stage_id=planning_stage,
                scope="request",
                revision=1,
                status="queued",
                step_index=workflow.planning.index(planning_stage),
            )
        )
        quota_account = account(conn, quota_exhausted_at=now, next_try_at=due)
    with engine.begin() as conn:
        assert isinstance(claim(conn, visible, planning_run, "waiting", policy=policy(), now=now), NotClaimed)
    body = client.get("/api/v1/portfolio").json()
    overview = body["projects"][0]
    assert overview["waitingQuota"] == 1
    planning_body = client.get(f"/api/v1/projects/{visible}/requests/{planning_request}").json()
    planning_wait = planning_body["request"]["quotaWait"]
    assert planning_wait["cli"] == "claude"
    assert datetime.fromisoformat(planning_wait["nextTryAt"].replace("Z", "+00:00")) == due
    with engine.begin() as conn:
        assert wake(conn, visible, planning_request, planning_run, now=now)
    body = client.get("/api/v1/portfolio").json()
    overview = body["projects"][0]
    assert overview["waitingQuota"] == 0
    planning_body = client.get(f"/api/v1/projects/{visible}/requests/{planning_request}").json()
    assert planning_body["request"]["quotaWait"] is None

    cases = [
        (visible, "running"),
        (visible, "merged"),
        (visible, "paused"),
        (hidden, "running"),
    ]
    requests = []
    for index, (project, status) in enumerate(cases):
        request = make_request(project, status=status)
        stage = workflow.final.stages[-1] if status == "merged" else workflow.planning[0]
        requests.append(request)
        with engine.begin() as conn:
            conn.execute(
                insert(t.logical_step_account).values(
                    project_id=project,
                    request_id=request,
                    plan_version=0,
                    step_index=0,
                    stage_id=stage,
                    pinned_cli="claude",
                    pinned_account_id=quota_account if index == 0 else None,
                    waiting_since=now,
                )
            )
            conn.execute(
                insert(t.stage_run).values(
                    project_id=project,
                    request_id=request,
                    id=f"quota-{index}",
                    stage_id=stage,
                    scope="request",
                    revision=1,
                    status="queued",
                    plan_version=None,
                    step_index=0,
                    reason="quota" if index != 2 else "busy",
                    not_before=due,
                )
            )
    blocked = make_request(visible, status="blocked", blocked_reason="quota")
    body = client.get("/api/v1/portfolio").json()
    overview = body["projects"][0]
    assert overview["waitingQuota"] == 2
    assert datetime.fromisoformat(overview["nextQuotaTryAt"].replace("Z", "+00:00")) == due
    assert {item["requestId"] for item in body["waitingForOwner"]["items"]} == {blocked}
    for index, request in enumerate(requests[:3]):
        response = client.get(f"/api/v1/projects/{visible}/requests/{request}")
        assert response.status_code == 200
        wait = response.json()["request"]["quotaWait"]
        if index == 2:
            assert wait is None
        else:
            assert wait["cli"] == "claude"
            assert datetime.fromisoformat(wait["since"].replace("Z", "+00:00")) == now
            assert wait["resetAt"] is None
            assert datetime.fromisoformat(wait["nextTryAt"].replace("Z", "+00:00")) == due
    assert client.get(f"/api/v1/projects/{hidden}/requests/{requests[3]}").status_code == 404


def test_daily_usage_uses_owner_timezone(db, app, owner, member_project):
    from types import SimpleNamespace

    from aegisflow.api.portfolio import project_daily_usage
    from aegisflow.api.sessions import Actor
    from aegisflow.usage.funds import day_fund, lock_rows

    project = member_project("zone-fund")
    db.execute(
        insert(t.safe_setting).values(
            key="timezone", value="Pacific/Kiritimati", revision=1, changed_by=owner
        )
    )
    at = datetime(2026, 1, 1, 12, 0, tzinfo=UTC)
    fund = day_fund(project, "2026-01-02", app.state.budget_policy)
    lock_rows(db, (fund,), create=True)
    db.execute(update(t.budget_fund).where(t.budget_fund.c.id == fund.id).values(limit_tokens=2345))

    http = SimpleNamespace(app=app)
    data, _ = project_daily_usage(
        db, http, Actor(id=owner, kind="owner"), (project,), at, at - timedelta(days=2)
    )
    assert data[project][1] == 2345
