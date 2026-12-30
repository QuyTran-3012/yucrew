from datetime import date

from sqlalchemy import select

from aegisflow.ask_manager import reports
from aegisflow.db import tables as t
from tests.ask_manager.test_jobs import question as question
from tests.ask_manager.test_model_loop import setup as setup


def test_create_daily_idempotent(engine, owner, member_project):
    project = member_project("Reports")
    with engine.begin() as conn:
        first = reports.create(
            conn,
            owner,
            "a" * 64,
            kind="day",
            project_id=project,
            request_key=None,
            language="en",
            today=date(2026, 12, 27),
        )
        again = reports.create(
            conn,
            owner,
            "a" * 64,
            kind="day",
            project_id=project,
            request_key=None,
            language="en",
            today=date(2026, 12, 27),
        )
        report = conn.execute(select(t.ask_report)).one()
        assert first.created and not again.created
        assert report.period_start == report.period_end == date(2026, 12, 27)


def test_report_uses_fixed_results_once(engine, owner, setup, monkeypatch):
    import json

    from aegisflow.ask_manager import catalogue, history, jobs, output
    from aegisflow.ask_manager.sources import Source
    from aegisflow.ask_manager.tool_types import ToolResult
    from tests.ask_manager.test_model_loop import Fake, run
    from tests.usage import NOW

    project, initial, context = setup
    with engine.begin() as conn:
        history.stop(conn, owner, initial.id, now=NOW)
        asked = reports.create(
            conn,
            owner,
            "b" * 64,
            kind="day",
            project_id=project,
            request_key=None,
            language="en",
            today=NOW.date(),
            now=NOW,
        )
    claimed = jobs.claim(engine, "report", now=NOW)
    assert claimed is not None and claimed.id == asked.question_id
    source = Source(kind="project_figures", project_id=project, source_id=project)
    monkeypatch.setattr(
        catalogue,
        "run",
        lambda engine, context, name, args, now=None: catalogue.Outcome(
            result=ToolResult(name=name, columns=("count",), rows=((7,),), sources=(source,), as_of=NOW)
        ),
    )
    fake = Fake(json.dumps({"blocks": [{"kind": "finding", "text": "999"}, {"kind": "table", "result": 0}]}))
    row = run(engine, (project, claimed, context), fake)
    answer = output.StoredAnswer.model_validate(row.answer)
    assert row.state == "done" and len(fake.messages) == 1
    assert "7" in " ".join(message.content for message in fake.messages[0])
    assert len(answer.results) == 4 and all(result.rows == ((7,),) for result in answer.results)
    assert len([block for block in answer.blocks if isinstance(block, output.Table)]) == 4


def test_request_other_project_is_not_found(engine, owner, member_project, make_request):
    import pytest

    from aegisflow.api.errors import ApiError

    first = member_project("First")
    second = member_project("Second")
    request_id = make_request(second)
    with engine.begin() as conn:
        key = conn.scalar(select(t.request.c.key).where(t.request.c.id == request_id))
        with pytest.raises(ApiError) as error:
            reports.create(
                conn,
                owner,
                "c" * 64,
                kind="request",
                project_id=first,
                request_key=key,
                language="en",
                today=date(2026, 12, 27),
            )
        assert error.value.status == 404


def test_tool_request_retried_as_bad_answer(engine, owner, setup, monkeypatch):
    from aegisflow.ask_manager import catalogue, history, jobs
    from aegisflow.ask_manager.tool_types import ToolResult
    from tests.ask_manager.test_model_loop import ANSWER, TOOLS, Fake, run
    from tests.usage import NOW

    project, initial, context = setup
    with engine.begin() as conn:
        history.stop(conn, owner, initial.id, now=NOW)
        reports.create(
            conn,
            owner,
            "d" * 64,
            kind="week",
            project_id=project,
            request_key=None,
            language="vi",
            today=NOW.date(),
            now=NOW,
        )
    claimed = jobs.claim(engine, "report", now=NOW)
    assert claimed is not None
    monkeypatch.setattr(
        catalogue,
        "run",
        lambda engine, context, name, args, now=None: catalogue.Outcome(
            result=ToolResult(name=name, columns=(), rows=(), sources=(), as_of=NOW)
        ),
    )
    fake = Fake(TOOLS, ANSWER)
    row = run(engine, (project, claimed, context), fake)
    assert row.state == "done" and len(fake.messages) == 2
    assert row.answer["results"] == []
    assert all("No function may be called" in messages[0].content for messages in fake.messages)
    assert [call["name"] for call in row.answer["calls"]] == [name for name, _ in reports.PLANS["week"]]


def test_six_concurrent_reports_limit(engine, owner, member_project):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Barrier

    from aegisflow.api.errors import ApiError

    project = member_project("Concurrent")
    barrier = Barrier(6, timeout=15)

    def create(index):
        barrier.wait()
        try:
            with engine.begin() as conn:
                reports.create(
                    conn,
                    owner,
                    f"{index:064x}",
                    kind="day",
                    project_id=project,
                    request_key=None,
                    language="en",
                    today=date(2026, 12, 27),
                )
            return "created"
        except ApiError as error:
            return error.code

    with ThreadPoolExecutor(max_workers=6) as pool:
        outcomes = list(pool.map(create, range(6)))
    assert outcomes.count("created") == 5 and outcomes.count("too_many_open") == 1


def test_policy_day_boundary(engine, owner, member_project):
    from datetime import UTC, datetime

    from aegisflow.usage.policy import BudgetPolicy, day_of

    now = datetime(2026, 12, 26, 18, 0, tzinfo=UTC)
    today = date.fromisoformat(day_of(BudgetPolicy(timezone="Asia/Ho_Chi_Minh"), now))
    project = member_project("Timezone")
    with engine.begin() as conn:
        reports.create(
            conn,
            owner,
            "f" * 64,
            kind="week",
            project_id=project,
            request_key=None,
            language="en",
            today=today,
            now=now,
        )
        report = conn.execute(select(t.ask_report)).one()
        assert report.period_end == date(2026, 12, 27)
        assert report.period_start == date(2026, 12, 21)


def test_real_catalogue_report_tables(engine, owner, setup, make_request):
    from aegisflow.ask_manager import catalogue, history, jobs, output
    from tests.ask_manager.test_model_loop import ANSWER, Fake, run
    from tests.usage import NOW

    project, initial, context = setup
    make_request(project)
    with engine.begin() as conn:
        history.stop(conn, owner, initial.id, now=NOW)
        reports.create(
            conn,
            owner,
            "e" * 64,
            kind="day",
            project_id=project,
            request_key=None,
            language="en",
            today=NOW.date(),
            now=NOW,
        )
    claimed = jobs.claim(engine, "report", now=NOW)
    assert claimed is not None
    expected = tuple(
        catalogue.run(engine, context, name, args, now=NOW).result for name, args in reports.PLANS["day"]
    )
    assert all(result is not None for result in expected)
    fake = Fake(ANSWER)
    answer = output.StoredAnswer.model_validate(run(engine, (project, claimed, context), fake).answer)
    assert len(fake.messages) == 1
    assert answer.results == tuple(result for result in expected if result is not None and result.rows)


def _claimed(engine, owner, setup):
    from aegisflow.ask_manager import history, jobs
    from tests.usage import NOW

    project, initial, context = setup
    with engine.begin() as conn:
        history.stop(conn, owner, initial.id, now=NOW)
        asked = reports.create(
            conn,
            owner,
            "9" * 64,
            kind="day",
            project_id=project,
            request_key=None,
            language="en",
            today=NOW.date(),
            now=NOW,
        )
    claimed = jobs.claim(engine, "report", now=NOW)
    assert claimed is not None and claimed.id == asked.question_id
    return project, claimed, context, asked


def test_refused_function_is_named_and_the_report_goes_on(engine, owner, setup, monkeypatch):
    from aegisflow.ask_manager import catalogue, output
    from tests.ask_manager.test_model_loop import ANSWER, Fake, run

    project, claimed, context, _ = _claimed(engine, owner, setup)
    original = catalogue.run

    def refuse(engine, context, name, args, now=None):
        if name == "list_failures":
            return catalogue.Outcome(refused="database_error")
        return original(engine, context, name, args, now=now)

    monkeypatch.setattr(catalogue, "run", refuse)
    fake = Fake(ANSWER)
    row = run(engine, (project, claimed, context), fake)
    assert row.state == "done" and len(fake.messages) == 1
    assert "list_failures database_error" in fake.messages[0][0].content
    calls = [call.name for call in output.StoredAnswer.model_validate(row.answer).calls]
    assert calls == ["cost_summary", "list_decisions", "list_requests"]


def test_report_without_any_figure_calls_no_model(engine, owner, setup, monkeypatch):
    from aegisflow.ask_manager import catalogue
    from tests.ask_manager.test_model_loop import ANSWER, Fake, run

    project, claimed, context, _ = _claimed(engine, owner, setup)
    monkeypatch.setattr(catalogue, "run", lambda *args, **kwargs: catalogue.Outcome(refused="not_found"))
    fake = Fake(ANSWER)
    row = run(engine, (project, claimed, context), fake)
    assert row.state == "failed" and row.reason == "source_withdrawn" and fake.messages == []


def test_question_after_a_report_may_call_functions_again(engine, owner, setup):
    from datetime import timedelta

    from aegisflow.ask_manager import history, jobs
    from tests.ask_manager.test_model_loop import ANSWER, TOOLS, Fake, run
    from tests.usage import NOW

    project, claimed, context, asked = _claimed(engine, owner, setup)
    assert run(engine, (project, claimed, context), Fake(ANSWER)).state == "done"
    with engine.begin() as conn:
        history.ask(
            conn,
            owner,
            "8" * 64,
            asked.conversation_id,
            history.NewQuestion(text="Why?", kind="chat", language="en"),
            NOW + timedelta(seconds=1),
        )
    following = jobs.claim(engine, "report", now=NOW + timedelta(seconds=1))
    assert following is not None
    fake = Fake(TOOLS, ANSWER)
    assert run(engine, (project, following, context), fake).state == "done"
    assert len(fake.messages) == 2 and "Daily report" in str(fake.messages[0])


def test_route_creates_and_replays(client, signed_in, engine, member_project, make_request):
    project = member_project("Report route")
    request = make_request(project)
    with engine.connect() as conn:
        key = conn.scalar(select(t.request.c.key).where(t.request.c.id == request))

    def post(name, **changes):
        body = {"kind": "request", "projectId": project, "requestKey": key, "language": "vi"} | changes
        return client.post(
            "/api/v1/ask-manager/reports", json=body, headers=signed_in | {"Idempotency-Key": name}
        )

    first = post("one")
    assert first.status_code == 200 and post("one").json() == first.json()
    value = first.json()["value"]
    read = client.get("/api/v1/ask-manager/conversations/" + value["conversationId"]).json()
    assert read["title"] == f"Báo cáo {key}" and read["questions"][0]["kind"] == "report"
    assert post("one", kind="day", requestKey=None).status_code == 409
    assert post("two", projectId=None).status_code == 422
    assert post("three", kind="day").status_code == 422
    assert post("four", requestKey=None).status_code == 422
    assert post("five", requestKey="REQ-99999").status_code == 404
    assert post("six", projectId="missing").status_code == 404
