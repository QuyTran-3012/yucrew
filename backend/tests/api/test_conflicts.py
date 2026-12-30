import pytest

from aegisflow.portfolio.conflicts import overlap


@pytest.mark.parametrize(
    ("a", "b", "expected"),
    [
        ("a.py", "a.py", True),
        ("a.py", "b.py", False),
        ("src/**", "src/a.py", True),
        ("src/*.py", "src/*.ts", False),
        ("**", "any/file", True),
        ("a/**", "ab/**", False),
        ("src/*/a.py", "src/lib/*.py", True),
        ("src/*/a.py", "src/lib/b*.py", False),
    ],
)
def test_overlap_patterns(a, b, expected):
    assert bool(overlap((a,), (b,))[0]) is expected
    assert bool(overlap((b,), (a,))[0]) is expected


def test_no_plan_and_project_scope(client, signed_in, member_project, make_request):
    project = member_project("one")
    other = member_project("two")
    request = make_request(project)
    foreign = make_request(other)
    base = f"/api/v1/projects/{project}/requests"
    response = client.get(f"{base}/{request}/conflicts")
    assert response.status_code == 200
    assert response.json() == {"planVersion": None, "items": []}
    assert client.get(f"{base}/{foreign}/conflicts").status_code == 404


def test_sensitive_classes_preserve_detection():
    from aegisflow.delivery.carryover import sensitive, sensitive_class

    for path, expected in [
        ("db/migrations/1.sql", "migration"),
        ("UV.LOCK", "dependencies"),
        ("src/tsconfig.json", "tooling"),
        ("src/main.py", None),
    ]:
        assert sensitive_class(path) == expected
        assert sensitive(path) is (expected is not None)


def test_conflicts_latest_scope_dependencies_and_fixed_queries(
    client, signed_in, member_project, seed_gate, make_request, engine, owner
):
    from sqlalchemy import event, insert, select, update

    from aegisflow.db import tables

    project = member_project("conflicts")
    foreign_project = member_project("foreign")

    def planned(project_id, paths, **kwargs):
        request = seed_gate(project_id, **kwargs).request_id
        with engine.begin() as conn:
            conn.execute(
                update(tables.plan)
                .where(tables.plan.c.request_id == request)
                .values(payload={"tasks": [{"allowed_files": paths}]})
            )
        return request

    own = planned(project, ["src/**", "db/migrations/1.sql"])
    other = planned(project, ["src/a.py", "db/migrations/2.sql"])
    unrelated = planned(project, ["docs/readme.md"])
    outdated = planned(project, ["src/old.py"])
    for status in ("merged", "cancelled", "failed"):
        planned(project, ["src/a.py"], status=status)
    planned(project, ["src/a.py"], draft=True)
    foreign = planned(foreign_project, ["src/a.py"])
    intermediate = make_request(project)
    with engine.begin() as conn:
        old = conn.execute(select(tables.plan).where(tables.plan.c.request_id == outdated)).one()._mapping
        conn.execute(
            insert(tables.plan).values(
                project_id=project,
                request_id=outdated,
                version=2,
                digest=old["digest"],
                artifact_id=old["artifact_id"],
                payload={"tasks": [{"allowed_files": ["docs/new.md"]}]},
            )
        )
        for left, right in ((own, intermediate), (intermediate, other)):
            conn.execute(
                insert(tables.request_dependency).values(
                    project_id=project, request_id=left, needs_request_id=right, actor_id=owner
                )
            )
    path = f"/api/v1/projects/{project}/requests/{own}/conflicts"
    statements = []

    def count(_conn, _cursor, _statement, _parameters, _context, _executemany):
        statements.append(1)

    event.listen(engine, "before_cursor_execute", count)
    try:
        result = client.get(path)
        first_count = len(statements)
        event.remove(engine, "before_cursor_execute", count)
        assert result.status_code == 200
        body = result.json()
        assert body["planVersion"] == 1
        assert [item["id"] for item in body["items"]] == [other]
        item = body["items"][0]
        assert item["files"] == [["src/**", "src/a.py"]]
        assert item["filesCount"] == 1
        assert item["shared"] == ["migration"]
        assert item["dependsOn"] == "other"
        assert client.get(f"/api/v1/projects/{project}/requests/{foreign}/conflicts").status_code == 404
        for _ in range(30):
            planned(project, ["docs/unrelated.md"])
        statements.clear()
        event.listen(engine, "before_cursor_execute", count)
        assert client.get(path).status_code == 200
        assert len(statements) == first_count
    finally:
        if event.contains(engine, "before_cursor_execute", count):
            event.remove(engine, "before_cursor_execute", count)
    assert unrelated != outdated


def test_only_named_sensitive_files_are_shared(client, signed_in, member_project, seed_gate, engine):
    from sqlalchemy import update

    from aegisflow.db import tables

    project = member_project("glob-sensitive")
    own = seed_gate(project).request_id
    other = seed_gate(project).request_id
    broad = seed_gate(project).request_id
    with engine.begin() as conn:
        for request, paths in (
            (own, ["web/package.json"]),
            (other, ["other/uv.lock"]),
            (broad, ["src/**"]),
        ):
            conn.execute(
                update(tables.plan)
                .where(tables.plan.c.request_id == request)
                .values(payload={"tasks": [{"allowed_files": paths}]})
            )
    result = client.get(f"/api/v1/projects/{project}/requests/{own}/conflicts")
    assert [(i["id"], i["shared"], i["filesCount"]) for i in result.json()["items"]] == [
        (other, ["dependencies"], 0)
    ]


def test_overlap_limits_pairs_but_counts_all():
    pairs, count = overlap(("src/**",), tuple(f"src/{i}.py" for i in range(25)))
    assert len(pairs) == 20
    assert count == 25
