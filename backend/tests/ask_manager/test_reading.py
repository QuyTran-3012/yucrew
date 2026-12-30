from uuid import uuid4

BASE = "/api/v1/ask-manager/conversations"


def test_read_own_conversation(client, signed_in):
    text = "question " + uuid4().hex
    response = client.post(
        BASE,
        json={"projectId": None, "screen": "manager", "text": text, "kind": "chat", "language": "en"},
        headers=signed_in | {"Idempotency-Key": uuid4().hex},
    )
    identity = response.json()["value"]["conversationId"]
    listing = client.get(BASE, headers=signed_in)
    assert listing.status_code == 200
    assert any(item["id"] == identity for item in listing.json()["items"])
    detail = client.get(BASE + "/" + identity, headers=signed_in)
    assert detail.status_code == 200
    assert detail.json()["questions"][0]["text"] == text
    assert client.get(BASE + "/missing", headers=signed_in).status_code == 404


def test_paging_stays_stable_when_conversation_arrives(client, signed_in):
    body = {"projectId": None, "screen": "manager", "text": "question", "kind": "chat", "language": "en"}

    def create():
        response = client.post(BASE, json=body, headers=signed_in | {"Idempotency-Key": uuid4().hex})
        assert response.status_code == 200
        value = response.json()["value"]
        cancelled = client.post(
            "/api/v1/ask-manager/questions/" + value["questionId"] + "/cancel",
            headers=signed_in | {"Idempotency-Key": uuid4().hex},
        )
        assert cancelled.status_code == 200
        return value["conversationId"]

    expected = {create() for _ in range(25)}
    first = client.get(BASE, headers=signed_in).json()
    assert len(first["items"]) == 20
    assert first["nextCursor"]
    create()
    second = client.get(BASE, params={"cursor": first["nextCursor"]}, headers=signed_in).json()
    ids = [item["id"] for item in first["items"] + second["items"]]
    assert len(ids) == len(set(ids))
    assert set(ids) == expected


def test_saved_references_and_screen_routes(client, signed_in, engine, monkeypatch):
    from sqlalchemy import insert, update

    from aegisflow.ask_manager import reading
    from aegisflow.db import tables as t

    response = client.post(
        BASE,
        json={"projectId": None, "screen": "manager", "text": "Question", "kind": "chat", "language": "en"},
        headers=signed_in | {"Idempotency-Key": uuid4().hex},
    )
    ids = response.json()["value"]
    sources = [
        dict(kind="system_figures", project_id=None, source_id=x, version=None, digest=None)
        for x in ("one", "two")
    ]
    answer = dict(
        blocks=[
            dict(kind="finding", text="Finding", refs=["a", "b"]),
            dict(kind="open", screen="manager", ref="a"),
            dict(kind="open", screen="accounts"),
            dict(kind="open", screen="audit"),
        ],
        sources=sources,
        no_source=False,
        refs=dict(a=sources[0], b=sources[1]),
    )
    with engine.begin() as conn:
        conn.execute(
            update(t.ask_question).where(t.ask_question.c.id == ids["questionId"]).values(answer=answer)
        )
        conn.execute(insert(t.ask_source), [dict(question_id=ids["questionId"], **s) for s in sources])
    original = reading.label
    monkeypatch.setattr(
        reading, "label", lambda conn, items: tuple(x for x in original(conn, items) if x.source_id != "two")
    )
    listed = client.get(BASE, headers=signed_in).json()
    assert next(x for x in listed["items"] if x["id"] == ids["conversationId"])["title"] == "Question"
    question = client.get(BASE + "/" + ids["conversationId"], headers=signed_in).json()["questions"][0]
    answer = question["answer"]
    assert answer["blocks"][0]["sources"] == [0, 1]
    assert [b["route"] for b in answer["blocks"][1:]] == ["/manager", "/workspace/runtime", "/admin/audit"]
    assert answer["sources"][1]["title"] is None and answer["sources"][1]["route"] is None


def test_read_routes_have_response_schemas(client):
    paths = client.app.openapi()["paths"]
    for path in (BASE, BASE + "/{identity}"):
        schema = paths[path]["get"]["responses"]["200"]["content"]["application/json"]["schema"]
        assert "$ref" in schema


def test_unreadable_and_legacy_answer(client, signed_in, engine):
    from sqlalchemy import update

    from aegisflow.db import tables as t

    created = client.post(
        BASE,
        json={"projectId": None, "screen": "manager", "text": "Old", "kind": "chat", "language": "en"},
        headers=signed_in | {"Idempotency-Key": uuid4().hex},
    ).json()["value"]
    with engine.begin() as conn:
        conn.execute(
            update(t.ask_question)
            .where(t.ask_question.c.id == created["questionId"])
            .values(
                answer={
                    "blocks": [{"kind": "finding", "text": "old", "refs": ["old"]}],
                    "sources": [],
                    "no_source": True,
                }
            )
        )
    path = BASE + "/" + created["conversationId"]
    assert client.get(path, headers=signed_in).json()["questions"][0]["answer"]["blocks"][0]["sources"] == []
    with engine.begin() as conn:
        conn.execute(
            update(t.ask_question)
            .where(t.ask_question.c.id == created["questionId"])
            .values(answer={"blocks": [{"kind": "unknown"}]})
        )
    response = client.get(path, headers=signed_in)
    assert response.status_code == 200
    assert response.json()["questions"][0]["reason"] == "unreadable"
    assert response.json()["questions"][0]["text"] is None


def test_withdrawn_unused_source_hides_only_its_question(client, signed_in, engine):
    from datetime import UTC, datetime

    from sqlalchemy import insert, update

    from aegisflow.db import tables as t

    word = "hidden" + uuid4().hex
    body = {"projectId": None, "screen": "manager", "text": word, "kind": "chat", "language": "en"}
    ids = client.post(BASE, json=body, headers=signed_in | {"Idempotency-Key": uuid4().hex}).json()["value"]
    source = dict(kind="document", project_id=None, source_id="piece", version=None, digest="digest")
    answer = {
        "blocks": [{"kind": "finding", "text": word, "refs": []}],
        "sources": [source],
        "no_source": True,
    }
    with engine.begin() as conn:
        conn.execute(
            insert(t.ask_library).values(
                id="piece",
                kind="document",
                project_id=None,
                source_id="piece",
                part=0,
                version="1",
                digest="digest",
                title="title",
                body="body",
                tags=[],
                source_at=datetime.now(UTC),
                withdrawn_at=datetime.now(UTC),
            )
        )
        conn.execute(
            update(t.ask_question)
            .where(t.ask_question.c.id == ids["questionId"])
            .values(state="done", ended_at=datetime.now(UTC), answer=answer)
        )
        conn.execute(insert(t.ask_source).values(question_id=ids["questionId"], **source))
        conn.execute(
            insert(t.ask_question).values(
                id="other",
                conversation_id=ids["conversationId"],
                position=2,
                kind="chat",
                language="en",
                text="visible",
                state="done",
                ended_at=datetime.now(UTC),
                answer={"blocks": [], "sources": [], "no_source": True},
            )
        )
    listing = client.get(BASE, headers=signed_in)
    detail = client.get(BASE + "/" + ids["conversationId"], headers=signed_in)
    assert word not in listing.text and word not in detail.text
    assert next(x for x in listing.json()["items"] if x["id"] == ids["conversationId"])["title"] is None
    assert detail.json()["title"] is None
    assert detail.json()["questions"][1]["text"] == "visible"


def test_query_count_constant_with_question_count(client, signed_in, engine):
    from datetime import UTC, datetime

    from sqlalchemy import event, insert

    from aegisflow.db import tables as t

    ids = client.post(
        BASE,
        json={"projectId": None, "screen": "manager", "text": "first", "kind": "chat", "language": "en"},
        headers=signed_in | {"Idempotency-Key": uuid4().hex},
    ).json()["value"]

    def add(start, end):
        with engine.begin() as conn:
            conn.execute(
                insert(t.ask_question),
                [
                    dict(
                        id=f"q{i}",
                        conversation_id=ids["conversationId"],
                        position=i,
                        kind="chat",
                        language="en",
                        text="visible",
                        state="done",
                        ended_at=datetime.now(UTC),
                        answer={"blocks": [], "sources": [], "no_source": True},
                    )
                    for i in range(start, end)
                ],
            )

    def count():
        calls = []

        def observe(conn, cursor, statement, parameters, context, executemany):
            calls.append(statement)

        event.listen(engine, "before_cursor_execute", observe)
        try:
            assert client.get(BASE + "/" + ids["conversationId"], headers=signed_in).status_code == 200
        finally:
            event.remove(engine, "before_cursor_execute", observe)
        return len(calls)

    add(2, 3)
    small = count()
    add(3, 31)
    assert count() == small


def test_missing_foreign_expired_and_nul_are_not_found(client, signed_in, engine):
    from datetime import UTC, datetime, timedelta

    from sqlalchemy import insert, update

    from aegisflow.db import tables as t

    ids = client.post(
        BASE,
        json={"projectId": None, "screen": "manager", "text": "first", "kind": "chat", "language": "en"},
        headers=signed_in | {"Idempotency-Key": uuid4().hex},
    ).json()["value"]
    with engine.begin() as conn:
        conn.execute(insert(t.actor).values(id="other-person", kind="manager", name="Other"))
        conn.execute(
            insert(t.ask_conversation).values(
                id="foreign",
                actor_id="other-person",
                screen="manager",
                title="Foreign",
                expires_at=datetime.now(UTC) + timedelta(days=1),
            )
        )
        conn.execute(
            update(t.ask_conversation)
            .where(t.ask_conversation.c.id == ids["conversationId"])
            .values(expires_at=datetime.now(UTC) - timedelta(days=1))
        )
    replies = [
        client.get(BASE + "/" + ident, headers=signed_in)
        for ident in ("foreign", ids["conversationId"], "invented", "%00")
    ]
    assert all(r.status_code == 404 for r in replies)
    assert len({(r.json()["code"], r.json()["message"]) for r in replies}) == 1


def test_tokens_pending_then_sum(client, signed_in, engine, owner):
    from datetime import UTC, datetime, timedelta

    from sqlalchemy import insert, update

    from aegisflow.db import tables as t

    ids = client.post(
        BASE,
        json={"projectId": None, "screen": "manager", "text": "first", "kind": "chat", "language": "en"},
        headers=signed_in | {"Idempotency-Key": uuid4().hex},
    ).json()["value"]
    now = datetime.now(UTC)
    with engine.begin() as conn:
        conn.execute(
            insert(t.runtime_account).values(
                id="account", provider="openai", label="Fake", status="active", kind="api_key"
            )
        )
        base = dict(
            question_id=ids["questionId"],
            actor_id=owner,
            generation=1,
            account_id="account",
            provider="openai",
            model="fake",
            tier="cheap",
            send_state="prepared",
            deadline_at=now + timedelta(minutes=1),
            reserved_tokens=100,
        )
        conn.execute(
            insert(t.ask_call),
            [
                dict(base, id="one", number=1, status="settled", spent_tokens=12, settled_at=now),
                dict(base, id="two", number=2, status="held", spent_tokens=0, settled_at=None),
            ],
        )
    path = BASE + "/" + ids["conversationId"]
    assert client.get(path, headers=signed_in).json()["questions"][0]["tokens"] is None
    with engine.begin() as conn:
        conn.execute(
            update(t.ask_call)
            .where(t.ask_call.c.id == "two")
            .values(status="settled", spent_tokens=8, settled_at=now)
        )
    assert client.get(path, headers=signed_in).json()["questions"][0]["tokens"] == 20


def test_removed_membership_hides_question(client, signed_in, engine, owner, member_project):
    from datetime import UTC, datetime

    from sqlalchemy import delete, insert, update

    from aegisflow.db import tables as t

    project = member_project("Project")
    word = "private" + uuid4().hex
    ids = client.post(
        BASE,
        json={"projectId": None, "screen": "manager", "text": word, "kind": "chat", "language": "en"},
        headers=signed_in | {"Idempotency-Key": uuid4().hex},
    ).json()["value"]
    with engine.begin() as conn:
        conn.execute(
            update(t.ask_question)
            .where(t.ask_question.c.id == ids["questionId"])
            .values(
                state="done",
                ended_at=datetime.now(UTC),
                answer={"blocks": [{"kind": "finding", "text": word}], "sources": [], "no_source": True},
            )
        )
        conn.execute(insert(t.ask_question_project).values(question_id=ids["questionId"], project_id=project))
        conn.execute(
            insert(t.ask_question).values(
                id="other",
                conversation_id=ids["conversationId"],
                position=2,
                kind="chat",
                language="en",
                text="visible",
                state="done",
                ended_at=datetime.now(UTC),
                answer={"blocks": [], "sources": [], "no_source": True},
            )
        )
        conn.execute(
            delete(t.project_member).where(
                t.project_member.c.project_id == project, t.project_member.c.actor_id == owner
            )
        )
    listing = client.get(BASE, headers=signed_in)
    detail = client.get(BASE + "/" + ids["conversationId"], headers=signed_in)
    assert word not in listing.text and word not in detail.text
    assert next(x for x in listing.json()["items"] if x["id"] == ids["conversationId"])["title"] is None
    assert detail.json()["title"] is None and detail.json()["questions"][1]["text"] == "visible"


def test_list_never_selects_answers(client, signed_in, engine):
    from sqlalchemy import event

    ids = client.post(
        BASE,
        json={"projectId": None, "screen": "manager", "text": "first", "kind": "chat", "language": "en"},
        headers=signed_in | {"Idempotency-Key": uuid4().hex},
    ).json()["value"]
    statements = []

    def observe(conn, cursor, statement, parameters, context, executemany):
        statements.append(statement.lower())

    event.listen(engine, "before_cursor_execute", observe)
    try:
        response = client.get(BASE, headers=signed_in)
    finally:
        event.remove(engine, "before_cursor_execute", observe)
    assert any(item["id"] == ids["conversationId"] for item in response.json()["items"])
    assert all("ask_question.answer" not in statement for statement in statements)


def test_rows_of_a_shown_table_are_returned(client, signed_in, engine):
    from sqlalchemy import update

    from aegisflow.db import tables as t

    ids = client.post(
        BASE,
        json={"projectId": None, "screen": "manager", "text": "first", "kind": "chat", "language": "en"},
        headers=signed_in | {"Idempotency-Key": uuid4().hex},
    ).json()["value"]
    result = dict(
        name="list_requests",
        columns=["key", "count"],
        rows=[["REQ-1", 7]],
        sources=[],
        as_of="2026-12-27T00:00:00Z",
    )
    answer = dict(blocks=[dict(kind="table", result=0)], sources=[], no_source=True, results=[result])
    with engine.begin() as conn:
        conn.execute(
            update(t.ask_question).where(t.ask_question.c.id == ids["questionId"]).values(answer=answer)
        )
    detail = client.get(BASE + "/" + ids["conversationId"], headers=signed_in).json()
    [shown] = detail["questions"][0]["answer"]["results"]
    assert shown["rows"] == [["REQ-1", 7]] and shown["asOf"].startswith("2026-12-27")
    assert "sources" not in shown


def test_every_column_of_the_functions_has_a_name_for_people():
    import ast
    from pathlib import Path

    from aegisflow.ask_manager import column_labels

    found = set()
    folder = Path(column_labels.__file__).parent
    for path in (*folder.glob("*_tools.py"), folder / "library.py"):
        for node in ast.walk(ast.parse(path.read_text())):
            if isinstance(node, ast.keyword) and node.arg == "columns":
                value = node.value
            elif isinstance(node, ast.Assign) and getattr(node.targets[0], "id", "") in (
                "columns",
                "_COLUMNS",
            ):
                value = node.value
            else:
                continue
            found |= {
                n.value for n in ast.walk(value) if isinstance(n, ast.Constant) and isinstance(n.value, str)
            }
    assert len(found) > 60
    assert found - set(column_labels.LABELS) - column_labels.HIDDEN == set()
    assert column_labels.labels(("key", "project_id", "new_name"), "vi") == ["Request", None, "new name"]


def test_answer_saved_while_it_is_read_is_never_hidden(client, signed_in, engine):
    """Worker lưu câu trả lời giữa hai lệnh đọc bất kỳ: câu hỏi không được bị ẩn."""
    from sqlalchemy import event, func, insert, update

    from aegisflow.ask_manager import reading
    from aegisflow.db import tables as t

    source = dict(kind="system_figures", project_id=None, source_id="one", version=None, digest=None)
    answer = dict(
        blocks=[dict(kind="finding", text="Finding", refs=["a"])],
        sources=[source],
        no_source=False,
        refs=dict(a=source),
    )
    turn = statements = 0
    while turn <= statements:
        ids = client.post(
            BASE,
            json={"projectId": None, "screen": "manager", "text": "Q", "kind": "chat", "language": "en"},
            headers=signed_in | {"Idempotency-Key": uuid4().hex},
        ).json()["value"]
        with engine.connect() as conn:
            actor = conn.scalar(
                t.ask_conversation.select()
                .with_only_columns(t.ask_conversation.c.actor_id)
                .where(t.ask_conversation.c.id == ids["conversationId"])
            )
        statements = 0

        def save(*_, ids=ids, turn=turn):
            nonlocal statements
            statements += 1
            if statements != turn + 1:
                return
            with engine.begin() as other:
                other.execute(insert(t.ask_source).values(question_id=ids["questionId"], **source))
                other.execute(
                    update(t.ask_question)
                    .where(t.ask_question.c.id == ids["questionId"])
                    .values(answer=answer, state="done", ended_at=func.now())
                )

        with engine.connect() as conn:
            event.listen(conn, "after_cursor_execute", save)
            question = reading.question(conn, actor, ids["questionId"])
        assert not question["hidden"], f"after statement {turn + 1}"
        # Trạng thái và câu trả lời luôn khớp nhau.
        assert (question["state"] == "done") == (question["answer"] is not None)
        turn += 1
        with engine.begin() as conn:
            conn.execute(
                update(t.ask_question)
                .where(t.ask_question.c.id == ids["questionId"], t.ask_question.c.state != "done")
                .values(state="cancelled", ended_at=func.now())
            )
    assert statements >= 4
