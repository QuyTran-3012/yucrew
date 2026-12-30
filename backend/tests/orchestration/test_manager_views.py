"""API Manager, phạm vi project và hàng chờ của chủ dự án."""

import pytest
from sqlalchemy import insert, select, update

from aegisflow.db import tables as t

pytest_plugins = ("tests.orchestration.test_manager_questions",)


def test_manager_work_hides_project_from_nonmember(client, owner_question, signed_in, engine, owner):
    item, _, _ = owner_question
    with engine.begin() as conn:
        conn.execute(t.project_member.delete().where(t.project_member.c.actor_id == owner))
    response = client.get(f"/api/v1/projects/{item.case.p}/requests/{item.case.r}/manager")
    missing = client.get(f"/api/v1/projects/absent/requests/{item.case.r}/manager")
    assert response.status_code == missing.status_code == 404
    assert {k: v for k, v in response.json().items() if k != "trace_id"} == {
        k: v for k, v in missing.json().items() if k != "trace_id"
    }


def test_question_list_only_includes_actor_projects(
    client, owner_question, signed_in, engine, db, commit_case
):
    from aegisflow.contracts.entities import ErrorKind
    from aegisflow.manager.question import open_question
    from aegisflow.orchestration.commit import fail_attempt
    from aegisflow.orchestration.policy import EnginePolicy
    from tests.orchestration.conftest import REGISTRY

    item, q, _ = owner_question
    other = commit_case("implement")
    with engine.begin() as conn:
        conn.execute(insert(t.actor).values(id="other-member", kind="manager", name="Other"))
        conn.execute(insert(t.project_member).values(project_id=other.p, actor_id="other-member"))
        conn.execute(update(t.request).where(t.request.c.id == other.r).values(extra_attempts=4))
        fail_attempt(
            conn, other.lease, ErrorKind.NO_CHANGE, registry=REGISTRY, policy=EnginePolicy(), now=other.at
        )
        case = conn.execute(select(t.manager_case).where(t.manager_case.c.project_id == other.p)).one()
        request = conn.execute(select(t.request).where(t.request.c.id == other.r)).one()
        open_question(conn, case, request, other.at, code="busy")
        assert (
            len(
                conn.execute(select(t.manager_question).where(t.manager_question.c.closed_at.is_(None))).all()
            )
            == 2
        )
    response = client.get("/api/v1/manager/questions")
    assert response.status_code == 200
    assert [(v["projectId"], v["question"]["id"]) for v in response.json()["items"]] == [(item.case.p, q.id)]


def test_manager_work_and_question_list(client, owner_question, signed_in, db, make_project):
    item, q, _ = owner_question
    root = f"/api/v1/projects/{item.case.p}/requests/{item.case.r}"
    response = client.get(root + "/manager")
    assert response.status_code == 200
    work = response.json()
    assert set(work) == {"enabled", "used", "limit", "perTask", "fixes", "question"}
    assert (work["enabled"], work["used"], work["limit"], work["perTask"]) == (True, 1, 10, 3)
    assert work["question"]["id"] == q.id
    assert work["question"]["canAnswer"] is True
    case = next(f for f in work["fixes"] if f["id"] == q.case_id)
    assert case["state"] == "asking"
    assert case["action"] == "ask_owner"
    assert case["source"] == "llm"
    questions = client.get("/api/v1/manager/questions")
    assert questions.status_code == 200
    assert [v["question"]["id"] for v in questions.json()["items"]] == [q.id]
    hidden = make_project("Hidden")
    assert client.get(f"/api/v1/projects/{hidden}/requests/{item.case.r}/manager").status_code == 404
    assert client.get(f"/api/v1/projects/{item.case.p}/requests/absent/manager").status_code == 404
    assert hidden not in questions.text
    assert db.scalar(select(t.manager_question.c.closed_at)) is None


def test_question_counts_once_in_portfolio_and_health(client, owner_question, signed_in):
    item, q, _ = owner_question
    portfolio = client.get("/api/v1/portfolio").json()
    assert portfolio["waitingForOwner"]["total"] == 1
    assert portfolio["waitingForOwner"]["items"][0]["reason"] == "manager_question"
    project = next(p for p in portfolio["projects"] if p["id"] == item.case.p)
    assert project["openRequests"]["blocked"] == 1
    health = client.get("/api/v1/system-health").json()
    group = next(v for v in health["groups"] if v["id"] == "approvals")
    assert group["params"]["count"] == 1


def test_manager_questions_scope_and_readonly(client, owner_question, signed_in, engine, owner):
    item, q, _ = owner_question
    with engine.begin() as conn:
        conn.execute(update(t.actor).where(t.actor.c.id == owner).values(kind="manager"))
    work = client.get(f"/api/v1/projects/{item.case.p}/requests/{item.case.r}/manager").json()
    assert work["question"]["canAnswer"] is False
    case = next(f for f in work["fixes"] if f["id"] == q.case_id)
    assert case["tokens"] == 30
    assert client.get(f"/api/v1/projects/{item.case.p}/requests/{item.case.r}").status_code == 200
    with engine.begin() as conn:
        conn.execute(t.project_member.delete().where(t.project_member.c.actor_id == owner))
    assert client.get("/api/v1/manager/questions").json() == {"items": []}


def test_manager_rules_newest_first_and_limit(client, owner_question, signed_in, engine):
    from datetime import timedelta

    item, q, _ = owner_question
    with engine.begin() as conn:
        conn.execute(
            insert(t.manager_decision),
            [
                dict(
                    project_id=item.case.p,
                    request_id=item.case.r,
                    id=f"rule-{i:03}",
                    code="retry_granted",
                    cause="network",
                    action="granted",
                    remaining_retries=1,
                    stage_run_id=item.case.run,
                    at=q.created_at + timedelta(seconds=i + 1),
                )
                for i in range(55)
            ],
        )
    work = client.get(f"/api/v1/projects/{item.case.p}/requests/{item.case.r}/manager").json()
    assert len(work["fixes"]) == 50
    assert [f["id"] for f in work["fixes"]] == [f"rule-{i:03}" for i in reversed(range(5, 55))]
    assert all(f["source"] == "rule" and f["tokens"] is None for f in work["fixes"])
    assert work["used"] == 1


def test_manager_masks_text_and_matches_run_page_visibility(client, owner_question, signed_in, engine, owner):
    from uuid import uuid4

    item, q, _ = owner_question
    secret = "sk-" + uuid4().hex + uuid4().hex
    with engine.begin() as conn:
        case = conn.execute(select(t.manager_case)).one()
        ticket = dict(case.ticket)
        ticket["cause"] = "<b>Failure</b>\n" + secret
        ticket["evidence"][0]["text"] = "Check " + secret
        conn.execute(update(t.manager_case).values(ticket=ticket))
        value = q.payload | {"stuck": "Stuck " + secret}
        value["options"][0]["label"] = "Choice " + secret
        conn.execute(update(t.manager_question).values(payload=value))
        conn.execute(
            insert(t.runtime_account).values(
                id="fake-account", provider="openai", label="Assigned account", status="active"
            )
        )
        conn.execute(update(t.actor).where(t.actor.c.id == owner).values(kind="manager"))
    url = f"/api/v1/projects/{item.case.p}/requests/{item.case.r}"
    response = client.get(url + "/manager")
    assert response.status_code == 200
    leaked = secret in response.text
    assert not leaked
    work = response.json()
    fix = next(f for f in work["fixes"] if f["id"] == q.case_id)
    assert fix["tokens"] == 30
    assert fix["account"] == {
        "id": "fake-account",
        "label": "Assigned account",
        "cli": "codex",
        "model": "strong-model",
    }
    assert "<b>Failure</b>" in fix["cause"]
    assert work["question"]["canAnswer"] is False
    assert client.get(url).status_code == 200
    questions = client.get("/api/v1/manager/questions")
    leaked = secret in questions.text
    assert not leaked


@pytest.fixture(params=("stop", "fallback"))
def rule_question(cycle_case, owner, engine, clock, request):
    item = cycle_case
    clock.now = item.clock[0]
    if request.param == "stop":
        item.cycle._finish(item.cycle._claim(), code="budget")
    else:
        from aegisflow.manager.decide import owner_ticket

        item.cycle._finish(item.cycle._claim(), ticket=owner_ticket("no_choice"), fallback_code="no_choice")
    with engine.begin() as conn:
        conn.execute(insert(t.project_member).values(project_id=item.case.p, actor_id=owner))
    return item


def test_rule_question_has_no_model_cost(client, rule_question, signed_in):
    item = rule_question
    response = client.get(f"/api/v1/projects/{item.case.p}/requests/{item.case.r}/manager")
    assert response.status_code == 200
    fix = next(f for f in response.json()["fixes"] if f["state"] == "asking")
    assert (fix["source"], fix["cause"], fix["tokens"], fix["account"]) == ("rule", None, None, None)
    assert response.json()["used"] == 0


def test_question_list_query_plan_and_constant_read_count(engine, db, owner_question):
    import json

    from sqlalchemy import event

    from aegisflow.manager.question import views
    from aegisflow.manager.views import questions_query

    item, q, ctx = owner_question
    sql = str(
        questions_query(ctx.actor.id).compile(dialect=engine.dialect, compile_kwargs={"literal_binds": True})
    )
    plan = db.exec_driver_sql("EXPLAIN (ANALYZE, FORMAT JSON) " + sql).scalar_one()[0]
    assert plan["Plan"]["Actual Rows"] == 1
    assert plan["Execution Time"] >= 0
    version = db.exec_driver_sql("SHOW server_version").scalar_one()
    print(json.dumps({"postgres": version, "query": "manager/questions", "explain": plan}))
    statements = []

    def count(conn, cursor, statement, parameters, context, executemany):
        statements.append(statement)

    event.listen(engine, "before_cursor_execute", count)
    try:
        result = views(db, (q,) * 50, ctx.actor)
    finally:
        event.remove(engine, "before_cursor_execute", count)
    assert len(result) == 50
    assert len(statements) == 2
    from aegisflow.manager.views import work

    queries = []

    def capture(conn, cursor, statement, parameters, context, executemany):
        if statement.startswith("SELECT") and (
            "FROM manager_case" in statement or "FROM manager_decision" in statement
        ):
            queries.append((statement, parameters))

    event.listen(engine, "before_cursor_execute", capture)
    try:
        work(db, item.case.p, item.case.r, ctx.actor)
    finally:
        event.remove(engine, "before_cursor_execute", capture)
    assert queries
    for index, (statement, parameters) in enumerate(queries):
        plan = db.exec_driver_sql("EXPLAIN (ANALYZE, FORMAT JSON) " + statement, parameters).scalar_one()[0]
        print(json.dumps({"postgres": version, "query": f"manager-work-{index}", "explain": plan}))


def test_rule_fix_links_to_actual_retry(client, owner_question, signed_in, engine):
    from uuid import uuid4

    item, q, _ = owner_question
    retry_id = uuid4().hex
    with engine.begin() as conn:
        failed = conn.execute(select(t.stage_run).where(t.stage_run.c.id == item.case.run)).one()
        conn.execute(
            insert(t.stage_run).values(
                project_id=item.case.p,
                request_id=item.case.r,
                id=retry_id,
                task_id=failed.task_id,
                stage_id=failed.stage_id,
                scope=failed.scope,
                step_index=failed.step_index,
                run_no=2,
                plan_version=failed.plan_version,
                status="queued",
                revision=1,
            )
        )
        conn.execute(
            insert(t.retry_grant).values(
                project_id=item.case.p,
                request_id=item.case.r,
                id=uuid4().hex,
                logical_job=failed.id,
                stage_run_id=retry_id,
                cause="fix",
                ordinal=1,
            )
        )
        conn.execute(
            insert(t.manager_decision).values(
                project_id=item.case.p,
                request_id=item.case.r,
                id="rule-retry",
                stage_run_id=failed.id,
                attempt_id=item.case.lease.attempt_id,
                code="extra_attempt",
                cause="fix",
                action="granted",
                remaining_retries=1,
                after={"grant_ordinal": 1},
            )
        )
    response = client.get(f"/api/v1/projects/{item.case.p}/requests/{item.case.r}/manager")
    fix = next(f for f in response.json()["fixes"] if f["id"] == "rule-retry")
    assert fix["state"] == "fixing"
    assert fix["errorKind"] == "no_change"
    assert fix["current"]["runId"] == retry_id
    assert fix["tokens"] is None and fix["account"] is None


@pytest.fixture
def repair_in_progress(action_seed, clock, owner, engine):
    item = action_seed("verify")
    clock.now = item.case.at
    with engine.begin() as conn:
        conn.execute(insert(t.project_member).values(project_id=item.case.p, actor_id=owner))
    item.cycle._finish(item.cycle._claim(), ticket=item.ticket)
    return item


def test_current_tracks_following_repair_stages(client, repair_in_progress, signed_in, db, engine):
    from aegisflow.execution.fake_adapter import FakeAdapter
    from tests.orchestration.conftest import REGISTRY, run_jobs

    item = repair_in_progress
    case_id = db.scalar(select(t.manager_case.c.id))
    db.rollback()
    fake = FakeAdapter(REGISTRY)
    captured = []

    class Capture:
        def run(self, data, output, stop):
            work = client.get(f"/api/v1/projects/{item.case.p}/requests/{item.case.r}/manager").json()
            fix = next(f for f in work["fixes"] if f["id"] == case_id)
            if fix["state"] == "fixing":
                assert fix["current"] is not None
                assert fix["current"]["runId"] == data.run_id
                captured.append(data.stage_id)
            return fake.run(data, output, stop)

    assert run_jobs(engine, item.case.store, Capture())
    failed_stage = db.scalar(select(t.manager_case.c.stage_id))
    assert failed_stage in captured
    assert db.scalar(select(t.manager_case.c.outcome)) == "resolved"
