from sqlalchemy import event, func, insert

from aegisflow.db import tables as t


def test_library_usage_membership_paths_and_query_count(
    client, signed_in, engine, owner, member_project, make_project
):
    first = member_project("Alpha")
    foreign = make_project("Private")
    empty = member_project("Empty")
    with engine.begin() as conn:
        conn.execute(insert(t.actor).values(id="other-member", kind="manager", name="Other"))
        conn.execute(insert(t.project_member).values(project_id=foreign, actor_id="other-member"))

    def bind(project, scopes):
        with engine.begin() as conn:
            conn.execute(
                insert(t.project_library_binding).values(
                    project_id=project, revision=1, confirmed_by=owner, confirmed_at=func.now(), scopes=scopes
                )
            )

    def scope(path, stack):
        return {"path": path, "stack_id": stack, "versions": {}}

    bind(first, [scope("web", "react"), scope("admin", "react"), scope("api", "python")])
    bind(foreign, [scope("private", "react")])
    statements = []

    def count(conn, cursor, statement, parameters, context, executemany):
        statements.append(statement)

    event.listen(engine, "before_cursor_execute", count)
    try:
        response = client.get("/api/v1/library/usage")
        one_count = len(statements)
        assert response.status_code == 200
        assert response.json() == {
            "items": [
                {"stackId": "python", "projects": [{"projectId": first, "name": "Alpha", "paths": ["api"]}]},
                {
                    "stackId": "react",
                    "projects": [{"projectId": first, "name": "Alpha", "paths": ["admin", "web"]}],
                },
            ]
        }
        for index in range(4):
            bind(member_project(f"Project {index}"), [scope(".", "react")])
        statements.clear()
        response = client.get("/api/v1/library/usage")
        assert response.status_code == 200
        assert len(statements) == one_count
        assert len(response.json()["items"][1]["projects"]) == 5
        assert foreign not in response.text and empty not in response.text and '"hidden"' not in response.text
    finally:
        event.remove(engine, "before_cursor_execute", count)
