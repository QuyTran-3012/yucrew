from sqlalchemy import insert, text

from aegisflow.ask_manager.access import resolve
from aegisflow.ask_manager.library import find
from aegisflow.db import tables as t


def test_scope_and_no_match(engine, owner, member_project, make_project):
    project = member_project("A")
    foreign = make_project("B")
    with engine.begin() as conn:
        for ident, project_id in [("visible", project), ("foreign", foreign)]:
            conn.execute(
                insert(t.ask_library).values(
                    id=ident,
                    kind="document",
                    project_id=project_id,
                    source_id=ident,
                    part=0,
                    version="1",
                    digest="digest",
                    title="alpha",
                    body="alpha",
                    tags=[],
                    source_at="2026-12-27T00:00:00Z",
                )
            )
    with engine.connect() as conn:
        conn.execute(text("SET TRANSACTION READ ONLY"))
        scope = resolve(conn, owner, project)
        result = find(conn, scope, "alpha")
        assert len(result.pieces) == 1
        assert result.pieces[0].source.source_id == "visible"
        assert find(conn, scope, "unmatchedword").reason == "no_match"


def test_visibility_withdrawal_and_digest(engine, owner, member_project):
    from sqlalchemy import update

    from aegisflow.ask_manager.sources import unavailable

    project = member_project("A")
    with engine.begin() as conn:
        conn.execute(insert(t.actor).values(id="reader", kind="manager", name="Reader"))
        conn.execute(insert(t.project_member).values(actor_id="reader", project_id=project))
        for ident, kind in [("public", "document"), ("private", "incident")]:
            conn.execute(
                insert(t.ask_library).values(
                    id=ident,
                    kind=kind,
                    project_id=None,
                    source_id=ident,
                    part=0,
                    version="1",
                    digest="digest",
                    title="alpha",
                    body="alpha",
                    tags=[],
                    source_at="2026-12-27T00:00:00Z",
                )
            )
    with engine.connect() as conn:
        conn.execute(text("SET TRANSACTION READ ONLY"))
        reader = find(conn, resolve(conn, "reader", project), "alpha")
        owned = find(conn, resolve(conn, owner, project), "alpha")
        assert {p.source.source_id for p in reader.pieces} == {"public"}
        assert {p.source.source_id for p in owned.pieces} == {"public", "private"}
        public = reader.pieces[0].source
        assert unavailable(conn, "reader", (public,)) == ()
        private = next(p.source for p in owned.pieces if p.source.source_id == "private")
        assert unavailable(conn, "reader", (private,)) == (private,)
        assert unavailable(conn, owner, (private,)) == ()
    with engine.begin() as conn:
        conn.execute(update(t.ask_library).where(t.ask_library.c.id == "public").values(digest="changed"))
    with engine.connect() as conn:
        conn.execute(text("SET TRANSACTION READ ONLY"))
        assert unavailable(conn, "reader", (public,)) == (public,)
    with engine.begin() as conn:
        conn.execute(
            update(t.ask_library)
            .where(t.ask_library.c.id == "public")
            .values(withdrawn_at="2026-12-27T00:00:00Z")
        )
    with engine.connect() as conn:
        conn.execute(text("SET TRANSACTION READ ONLY"))
        assert not find(conn, resolve(conn, "reader", project), "alpha").pieces
        assert unavailable(conn, "reader", (public.model_copy(update={"digest": "changed"}),))


def test_k14_recorded_results():
    from aegisflow.knowledge.search import search
    from tests.knowledge.test_search import entry, query

    expected = {
        "quyen nguoi dung": (1.4384103622589042, ("dung", "nguoi", "quyen")),
        "getUserById": (2.4353546870687626, ("get", "id", "user")),
        "user_id": (2.3223367300341344, ("id", "user", "userid")),
        "/api/v1/users": (2.013774507162466, ("api", "apiv1users", "users", "v1")),
        "và là của": None,
        "zzzz": None,
        "PATCH": (0.28768207245178085, ("patch",)),
        "kiểm tra": (1.3562154844155385, ("kiem", "tra")),
        "users": (0.28768207245178085, ("users",)),
        "người dùng": (0.8630462173553426, ("dung", "nguoi")),
        "api v1": (0.8630462173553426, ("api", "v1")),
        "tra quyen": (0.7397539005902937, ("quyen", "tra")),
    }
    for question, value in expected.items():
        result = search((entry(),), query(text=question), max_tokens=1000)
        assert result.dropped == {} and result.over_budget == ()
        if value is None:
            assert result.hits == () and result.reason == "no_match" and result.tokens == 0
        else:
            (hit,) = result.hits
            assert (hit.id, hit.version, hit.digest, hit.score, hit.matched_terms) == (
                "one",
                1,
                "abc",
                *value,
            )
            assert result.reason is None and result.tokens == 25


def test_approved_lesson_and_revocation(engine, owner, member_project, kb):
    from aegisflow.knowledge import catalog
    from tests.knowledge.test_revoke import withdraw

    project = member_project("A")
    with engine.begin() as conn:
        lesson = catalog.create_source(
            conn,
            catalog.NewSource(project_id=project, kind="lesson", owner_id=owner, stacks=("python",)),
            kb.content("distinctlesson alpha"),
            catalog.CorpusFile(path="a.md"),
        )
    kb.release(project, kb.approve(project, lesson))
    with engine.connect() as conn:
        conn.execute(text("SET TRANSACTION READ ONLY"))
        result = find(conn, resolve(conn, owner, project), "distinctlesson")
        assert result.pieces[0].source.source_id == lesson.version_id
        assert result.pieces[0].source.kind == "knowledge"
    withdraw(engine, kb, project, lesson, "rights")
    with engine.connect() as conn:
        conn.execute(text("SET TRANSACTION READ ONLY"))
        assert find(conn, resolve(conn, owner, project), "distinctlesson").reason == "no_match"


def test_query_count_independent_of_rows(engine, owner, member_project):
    from sqlalchemy import event

    project = member_project("A")

    def add(start, end):
        with engine.begin() as conn:
            conn.execute(
                insert(t.ask_library),
                [
                    dict(
                        id=f"row-{i}",
                        kind="document",
                        project_id=project,
                        source_id=f"row-{i}",
                        part=0,
                        version="1",
                        digest="digest",
                        title="alpha",
                        body="alpha",
                        tags=[],
                        source_at="2026-12-27T00:00:00Z",
                    )
                    for i in range(start, end)
                ],
            )

    def count():
        statements = []

        def record(conn, cursor, statement, parameters, context, executemany):
            statements.append(statement)

        with engine.connect() as conn:
            conn.execute(text("SET TRANSACTION READ ONLY"))
            scope = resolve(conn, owner, project)
            event.listen(engine, "before_cursor_execute", record)
            try:
                find(conn, scope, "alpha")
            finally:
                event.remove(engine, "before_cursor_execute", record)
        return len(statements)

    add(0, 5)
    first = count()
    add(5, 200)
    assert count() == first == 2


def test_secret_masked_before_cut_and_budget(engine, owner, member_project):
    from aegisflow.context.compiler import estimate

    project = member_project("A")
    secret = "sk-" + "a" * 24
    body = "alpha\n" + "x" * 5960 + "\n" + secret + "\n" + "z" * 1000
    with engine.begin() as conn:
        conn.execute(
            insert(t.ask_library).values(
                id="long",
                kind="document",
                project_id=project,
                source_id="long",
                part=0,
                version="1",
                digest="d",
                title="alpha",
                body=body,
                tags=[],
                source_at="2026-12-27T00:00:00Z",
            )
        )
    with engine.connect() as conn:
        conn.execute(text("SET TRANSACTION READ ONLY"))
        result = find(conn, resolve(conn, owner, project), "alpha")
        (piece,) = result.pieces
        assert secret not in piece.body and "sk-" not in piece.body
        assert estimate(piece.title + "\n" + piece.body) <= 2000
        assert len(piece.body) < len(body)


def test_prefer_breaks_ties_only(engine, owner, member_project):
    project = member_project("A")
    with engine.begin() as conn:
        for ident, kind, title, body in [
            ("a", "document", "alpha beta", "alpha beta"),
            ("b", "incident", "alpha beta", "alpha beta"),
            ("c", "incident", "alpha", "alpha beta unrelated unrelated unrelated unrelated"),
        ]:
            conn.execute(
                insert(t.ask_library).values(
                    id=ident,
                    kind=kind,
                    project_id=project,
                    source_id=ident,
                    part=0,
                    version="1",
                    digest="d",
                    title=title,
                    body=body,
                    tags=[],
                    source_at="2026-12-27T00:00:00Z",
                )
            )
    with engine.connect() as conn:
        conn.execute(text("SET TRANSACTION READ ONLY"))
        result = find(conn, resolve(conn, owner, project), "alpha beta", prefer={"incident"})
        assert [p.source.source_id for p in result.pieces] == ["b", "a", "c"]
