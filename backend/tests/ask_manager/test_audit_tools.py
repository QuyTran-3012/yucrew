from sqlalchemy import event, insert, text

from aegisflow.ask_manager.access import Scope, resolve
from aegisflow.ask_manager.audit_tools import SearchAuditArgs, search_audit
from aegisflow.ask_manager.sources import unavailable
from aegisflow.db import tables as t


def test_scope_filters_and_sources(engine, owner, member_project, make_project, make_request):
    first = member_project("A")
    second = member_project("B")
    hidden = make_project("C")
    for project in (first, second, hidden):
        request = make_request(project)
        with engine.begin() as conn:
            conn.execute(
                insert(t.manager_decision).values(
                    project_id=project,
                    id="d-" + project,
                    request_id=request,
                    code="retry",
                    cause="test",
                    action="retry",
                    remaining_retries=1,
                )
            )
            conn.execute(
                insert(t.audit_log).values(project_id=project, action="audit-action", detail={"revision": 2})
            )
    with engine.begin() as conn:
        conn.execute(insert(t.audit_log).values(action="system-action", detail={}))
    with engine.connect() as conn:
        scope = resolve(conn, owner, None)
        conn.commit()
        conn.execute(text("SET TRANSACTION READ ONLY"))
        result = search_audit(conn, scope, SearchAuditArgs(key="REQ-001"))
        assert len(result.rows) == 2
        assert {s.project_id for s in result.sources} == {first, second}
        assert unavailable(conn, owner, result.sources) == ()
        assert search_audit(conn, scope, SearchAuditArgs(project_id=hidden)).rows == ()
        assert search_audit(conn, scope, SearchAuditArgs(project_id="missing")).rows == ()
        assert len(search_audit(conn, scope, SearchAuditArgs(action="system-action")).rows) == 1
        single = resolve(conn, owner, first)
        assert search_audit(conn, single, SearchAuditArgs(action="system-action")).rows == ()
        manager = Scope(actor_id=owner, is_owner=False, project_id=None, project_ids=(first, second))
        assert search_audit(conn, manager, SearchAuditArgs(action="system-action")).rows == ()


def test_redaction_limit_and_constant_queries(engine, owner, member_project, seed_gate):
    project = member_project("A")
    gate = seed_gate(project)
    secret = "secret" + "-marker"
    with engine.begin() as conn:
        conn.execute(
            insert(t.approval).values(
                project_id=project,
                id="approval-a",
                request_id=gate.request_id,
                gate_run_id=gate.gate_run_id,
                gate=gate.kind,
                target_id=gate.request_id,
                revision=1,
                digest=gate.digest,
                decision="approved",
                actor_id=owner,
                comment=secret,
            )
        )
        conn.execute(
            insert(t.event).values(
                project_id=project,
                stream_seq=100,
                schema_version="1",
                type="created",
                payload={"requestId": gate.request_id, "private": secret, "newTokens": 3},
                actor_id=owner,
            )
        )
    with engine.connect() as conn:
        scope = resolve(conn, owner, None)
    counts = []
    for total in (2, 20):
        if total == 20:
            with engine.begin() as conn:
                conn.execute(
                    insert(t.audit_log),
                    [{"project_id": project, "action": "many", "detail": {}} for _ in range(19)],
                )
        calls = []
        statements = []

        def count(_conn, _cursor, statement, parameters, _context, _many, target=calls, sql=statements):
            target.append(1)
            sql.append((statement, parameters))

        event.listen(engine, "before_cursor_execute", count)
        try:
            with engine.connect() as conn:
                conn.execute(text("SET TRANSACTION READ ONLY"))
                before = len(calls)
                result = search_audit(conn, scope, SearchAuditArgs())
                counts.append(len(calls) - before)
                if total == 2:
                    statement, parameters = statements[-1]
                    plan = conn.exec_driver_sql(
                        "EXPLAIN (ANALYZE, FORMAT JSON) " + statement, parameters
                    ).scalar()
                    assert plan
                assert secret not in str(result.rows)
                if total == 2:
                    details = {row[2]: row[-1] for row in result.rows}
                    assert details["event"] == '{"newTokens":3}' and "null" not in str(details["approval"])
                    assert len(result.rows) == 2
                    assert unavailable(conn, owner, result.sources) == ()
                else:
                    assert len(result.rows) == 20 and result.more
        finally:
            event.remove(engine, "before_cursor_execute", count)
    assert counts == [1, 1]


def test_audit_api_golden_page(client, signed_in, member_project, engine):
    import json
    from datetime import UTC, datetime

    project = member_project("Golden")
    stamp = datetime(2026, 1, 1, tzinfo=UTC)
    with engine.begin() as conn:
        row_id = conn.scalar(
            insert(t.audit_log)
            .values(project_id=project, action="golden", detail={"revision": 2, "ignored": "value"}, at=stamp)
            .returning(t.audit_log.c.id)
        )
    response = client.get(f"/api/v1/projects/{project}/audit", params={"source": "audit_log"})
    expected = {
        "items": [
            {
                "source": "audit_log",
                "id": str(row_id),
                "at": "2026-01-01T00:00:00.000Z",
                "actor": {"kind": "system", "id": None},
                "action": "golden",
                "requestId": None,
                "requestKey": None,
                "target": None,
                "detail": {"revision": 2},
                "detailOmitted": True,
            }
        ],
        "nextCursor": None,
    }
    assert response.content == json.dumps(expected, separators=(",", ":")).encode()
