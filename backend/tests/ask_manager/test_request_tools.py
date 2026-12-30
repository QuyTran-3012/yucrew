from pathlib import Path

from sqlalchemy import text

from aegisflow.ask_manager.access import resolve
from aegisflow.ask_manager.request_tools import ListRequestsArgs, list_requests
from aegisflow.ask_manager.sources import unavailable
from aegisflow.orchestration.registry import load_registry

REGISTRY = load_registry(Path(__file__).resolve().parents[3])


def test_list_requests_scoped_read_only(engine, owner, member_project, make_project, make_request):
    project = member_project("A")
    other = make_project("B")
    make_request(project, title="Visible")
    make_request(other, title="Hidden")
    with engine.connect() as conn:
        scope = resolve(conn, owner, None)
        conn.commit()
        conn.execute(text("SET TRANSACTION READ ONLY"))
        result = list_requests(conn, scope, ListRequestsArgs())
        assert len(result.rows) == 1
        assert "Visible" in result.rows[0]
        assert "Hidden" not in str(result.rows)
        assert result.sources and unavailable(conn, owner, result.sources) == ()


def test_list_requests_cuts_and_digest_ignores_time(engine, owner, member_project, make_request):
    from datetime import UTC, datetime, timedelta

    project = member_project("A")
    for index in range(21):
        make_request(project, title=f"Item {index}")
    now = datetime.now(UTC)
    with engine.connect() as conn:
        scope = resolve(conn, owner, None)
        first = list_requests(conn, scope, ListRequestsArgs(), now)
        second = list_requests(conn, scope, ListRequestsArgs(), now + timedelta(seconds=1))
        assert len(first.rows) == 20 and first.more
        assert len(first.sources) == 20
        assert first.digest() == second.digest()


def test_waiting_for_owner_filter(engine, owner, member_project, make_request):

    from sqlalchemy import insert, update

    from aegisflow.db import tables as t

    project = member_project("A")
    request = make_request(project)
    registry = load_registry(Path(__file__).resolve().parents[3])
    stage = next(key for key, value in registry.stages.items() if value.kind == "gate")
    with engine.begin() as conn:
        conn.execute(update(t.request).where(t.request.c.id == request).values(status="waiting_approval"))
        conn.execute(
            insert(t.stage_run).values(
                project_id=project,
                id="gate-run",
                request_id=request,
                stage_id=stage,
                scope="request",
                revision=1,
                status="waiting_approval",
            )
        )
        conn.execute(
            insert(t.gate).values(
                project_id=project,
                gate_run_id="gate-run",
                request_id=request,
                kind="plan",
                target_revision=1,
                revision=1,
                digest="a" * 64,
                blockers=[],
            )
        )
        scope = resolve(conn, owner, None)
        result = list_requests(conn, scope, ListRequestsArgs(waiting_for_owner=True))
        assert len(result.rows) == 1
        assert "owner" in result.rows[0]


def test_decisions_are_scoped_and_have_sources(engine, owner, member_project, make_project, make_request):
    from sqlalchemy import insert

    from aegisflow.ask_manager.request_tools import ListDecisionsArgs, list_decisions
    from aegisflow.db import tables as t

    project = member_project("A")
    other = make_project("B")
    for index, target in enumerate((project, other)):
        request = make_request(target)
        with engine.begin() as conn:
            conn.execute(
                insert(t.manager_decision).values(
                    project_id=target,
                    id=f"decision-{index}",
                    request_id=request,
                    code="retry",
                    cause="test",
                    action="retry",
                    remaining_retries=1,
                )
            )
    with engine.connect() as conn:
        scope = resolve(conn, owner, None)
        result = list_decisions(conn, scope, ListDecisionsArgs())
        assert len(result.rows) == 1
        assert result.sources[0].project_id == project
        assert unavailable(conn, owner, result.sources) == ()


def test_get_request_does_not_cross_project(engine, owner, member_project, make_project, make_request):
    from aegisflow.ask_manager.request_tools import GetRequestArgs, get_request

    project = member_project("A")
    other = make_project("B")
    make_request(project, title="Visible")
    make_request(other, title="Hidden")
    with engine.connect() as conn:
        scope = resolve(conn, owner, None)
        visible = get_request(conn, scope, GetRequestArgs(key="REQ-001"), REGISTRY)
        refused = get_request(conn, scope, GetRequestArgs(key="REQ-001", project_id=other), REGISTRY)
        assert visible.rows and "Visible" in str(visible.rows)
        assert refused.rows == () and refused.sources == ()
        assert unavailable(conn, owner, visible.sources) == ()


def test_request_steps_match_page_and_blocked_metadata(engine, owner, member_project, make_request):

    from sqlalchemy import select, update

    from aegisflow.api.request_views import load_requests
    from aegisflow.ask_manager.request_tools import GetRequestArgs, get_request
    from aegisflow.db import tables as t

    project = member_project("A")
    request_id = make_request(project)
    with engine.begin() as conn:
        conn.execute(
            update(t.request)
            .where(t.request.c.id == request_id)
            .values(status="blocked", blocked_reason="budget")
        )
        scope = resolve(conn, owner, None)
        row = conn.execute(select(t.request).where(t.request.c.id == request_id)).one()
        registry = load_registry(Path(__file__).resolve().parents[3])
        views, _, _ = load_requests(conn, registry, project, [row])
        conn.execute(text("SET TRANSACTION READ ONLY"))
        result = get_request(conn, scope, GetRequestArgs(key=row.key), registry)
        records = [dict(zip(result.columns, item, strict=True)) for item in result.rows]
        assert [
            (item["stage"], item["scope"], item["task_key"], item["skip_reason"]) for item in records
        ] == [(step["stageId"], step["scope"], step["taskKey"], step["reason"]) for step in views[0].steps][
            :20
        ]
        assert all(item["waiting_for"] == "owner" and item["blocked_reason"] == "budget" for item in records)
        assert unavailable(conn, owner, result.sources) == ()


def test_list_reports_quota_and_confirmed_pr(engine, owner, member_project, make_request):
    from datetime import UTC, datetime

    from sqlalchemy import insert, update

    from aegisflow.db import tables as t

    project = member_project("A")
    quota = make_request(project)
    merged = make_request(project)
    stage = next(iter(load_registry(Path(__file__).resolve().parents[3]).stages))
    with engine.begin() as conn:
        conn.execute(
            insert(t.stage_run).values(
                project_id=project,
                id="quota-run",
                request_id=quota,
                stage_id=stage,
                scope="request",
                revision=1,
                status="queued",
                reason="quota",
                not_before=datetime.now(UTC),
            )
        )
        conn.execute(update(t.request).where(t.request.c.id == merged).values(status="merged"))
        conn.execute(
            insert(t.external_operation).values(
                project_id=project,
                id="pr-op",
                request_id=merged,
                kind="pull_request",
                status="confirmed",
                receipt={"number": 42},
            )
        )
        scope = resolve(conn, owner, None)
        conn.execute(text("SET TRANSACTION READ ONLY"))
        result = list_requests(conn, scope, ListRequestsArgs())
        rows = {row["key"]: row for row in (dict(zip(result.columns, x, strict=True)) for x in result.rows)}
        assert rows["REQ-001"]["waiting_for"] == "quota"
        assert rows["REQ-001"]["pr_number"] is None
        assert rows["REQ-002"]["pr_number"] == 42
        assert unavailable(conn, owner, result.sources) == ()


def test_list_query_count_is_constant(engine, owner, member_project, make_request):
    from sqlalchemy import event

    project = member_project("A")
    for _ in range(2):
        make_request(project)
    with engine.connect() as conn:
        scope = resolve(conn, owner, None)
    counts = []
    for total in (2, 20):
        for _ in range(total - 2 if total == 20 else 0):
            make_request(project)
        statements = []

        def record(*_args, target=statements):
            target.append(1)

        event.listen(engine, "before_cursor_execute", record)
        try:
            with engine.connect() as conn:
                conn.execute(text("SET TRANSACTION READ ONLY"))
                before = len(statements)
                result = list_requests(conn, scope, ListRequestsArgs())
                counts.append(len(statements) - before)
                assert len(result.rows) == total
        finally:
            event.remove(engine, "before_cursor_execute", record)
    assert counts == [1, 1]


def test_get_request_uses_the_registry_the_request_is_pinned_to(
    engine, owner, member_project, make_request, monkeypatch
):
    from aegisflow.ask_manager.request_tools import GetRequestArgs, get_request
    from aegisflow.context import agent_pins

    make_request(member_project("A"))
    workflows = {
        name: item.model_copy(update={"planning": item.planning[:1]})
        for name, item in REGISTRY.workflows.items()
    }
    pinned = REGISTRY.model_copy(update={"workflows": workflows})
    with engine.connect() as conn:
        scope = resolve(conn, owner, None)
        installed = get_request(conn, scope, GetRequestArgs(key="REQ-001"), REGISTRY)
        monkeypatch.setattr(agent_pins, "registries", lambda _conn, _rows, _installed: {None: pinned})
        result = get_request(conn, scope, GetRequestArgs(key="REQ-001"), REGISTRY)
    assert 0 < len(result.rows) < len(installed.rows)


def test_blocked_request_without_a_reason_waits_for_the_owner(engine, owner, member_project, make_request):
    from sqlalchemy import update

    from aegisflow.db import tables as t

    request = make_request(member_project("A"))
    with engine.begin() as conn:
        conn.execute(
            update(t.request).where(t.request.c.id == request).values(status="blocked", blocked_reason=None)
        )
        scope = resolve(conn, owner, None)
        assert len(list_requests(conn, scope, ListRequestsArgs(waiting_for_owner=True)).rows) == 1
        assert list_requests(conn, scope, ListRequestsArgs(waiting_for_owner=False)).rows == ()
