"""Danh sách kiểm duyệt dùng số truy vấn cố định và có kế hoạch PostgreSQL."""

from sqlalchemy import event

from aegisflow.manager.plan_approval import approved_plans

pytest_plugins = ("tests.orchestration.test_plan_refinement_approval",)


def test_approval_list_is_batched_with_explain(engine, refined_case, make_request):
    project, request, _, _, _ = refined_case
    other = make_request(project)
    statements = []

    def capture(conn, cursor, statement, parameters, context, executemany):
        if statement.lstrip().startswith("SELECT"):
            statements.append((statement, parameters))

    with engine.begin() as conn:
        event.listen(conn, "before_cursor_execute", capture)
        try:
            accepted = approved_plans(conn, ((project, request), (project, other)))
        finally:
            event.remove(conn, "before_cursor_execute", capture)
        assert set(accepted) == {(project, request)}
        assert len(statements) == 3
        version = conn.exec_driver_sql("SHOW server_version").scalar_one()
        print("PostgreSQL", version)
        for index, (statement, parameters) in enumerate(statements):
            explanation = conn.exec_driver_sql(
                "EXPLAIN (ANALYZE, FORMAT JSON) " + statement, parameters
            ).scalar_one()[0]
            plan = explanation["Plan"]
            print(
                "EXPLAIN ANALYZE",
                index + 1,
                plan["Node Type"],
                "rows",
                plan["Actual Rows"],
                "loops",
                plan["Actual Loops"],
                "execution_ms",
                explanation["Execution Time"],
            )
            assert plan["Actual Loops"] == 1
