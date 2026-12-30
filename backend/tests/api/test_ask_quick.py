from uuid import uuid4

import pytest
from sqlalchemy import select

from aegisflow.ask_manager import provider
from aegisflow.db import tables as t

BASE = "/api/v1/ask-manager"


@pytest.mark.parametrize("name", ["running", "waiting", "today"])
def test_quick_is_a_stored_table_without_ai(client, signed_in, engine, monkeypatch, name):
    def forbidden(*args, **kwargs):
        pytest.fail("provider was called")

    monkeypatch.setattr(provider, "call", forbidden)
    with engine.connect() as conn:
        funds = conn.execute(select(t.budget_fund)).all()
    headers = signed_in | {"Idempotency-Key": uuid4().hex}
    body = {"name": name, "projectId": None, "conversationId": None, "language": "en"}
    response = client.post(BASE + "/quick", json=body, headers=headers)
    assert response.status_code == 200
    assert client.post(BASE + "/quick", json=body, headers=headers).json() == response.json()
    value = response.json()["value"]
    read = client.get(BASE + "/conversations/" + value["conversationId"], headers=signed_in)
    question = read.json()["questions"][0]
    assert question["kind"] == "quick" and question["state"] == "done"
    assert question["model"] is None and question["tokens"] is None
    assert question["answer"]["blocks"][0]["kind"] == "table"
    assert len(question["answer"]["results"]) == 1
    with engine.connect() as conn:
        assert conn.execute(select(t.budget_fund)).all() == funds
        assert conn.execute(select(t.ask_call)).all() == []


def test_cost_matches_catalogue_and_replay(client, signed_in, member_project, monkeypatch):
    from aegisflow.ask_manager import catalogue

    project = member_project("Quick cost")
    original = catalogue.run
    results = []

    def capture(*args, **kwargs):
        outcome = original(*args, **kwargs)
        results.append(outcome.result)
        return outcome

    monkeypatch.setattr(catalogue, "run", capture)
    headers = signed_in | {"Idempotency-Key": uuid4().hex}
    body = {"name": "cost_week", "projectId": project, "conversationId": None, "language": "vi"}
    response = client.post(BASE + "/quick", json=body, headers=headers)
    assert response.status_code == 200
    result = results[0]
    assert result is not None and result.name == "cost_summary"
    value = response.json()["value"]
    question = client.get(BASE + "/conversations/" + value["conversationId"], headers=signed_in).json()[
        "questions"
    ][0]
    assert question["answer"]["results"][0]["rows"] == [list(row) for row in result.rows]
    assert question["answer"]["sources"] and all(s["route"] for s in question["answer"]["sources"])
    assert client.post(BASE + "/quick", json=body, headers=headers).json() == response.json()
    assert len(results) == 1
    assert client.post(BASE + "/quick", json=body | {"name": "today"}, headers=headers).status_code == 409


def test_existing_open_question_and_denied_scope(client, signed_in, member_project):
    project = member_project("Quick existing")

    def headers():
        return signed_in | {"Idempotency-Key": uuid4().hex}

    start = client.post(
        BASE + "/conversations",
        headers=headers(),
        json={"projectId": project, "screen": "manager", "text": "Pending", "kind": "chat", "language": "en"},
    )
    conversation = start.json()["value"]["conversationId"]
    response = client.post(
        BASE + "/quick",
        headers=headers(),
        json={"name": "today", "projectId": None, "conversationId": conversation, "language": "vi"},
    )
    assert response.status_code == 200
    questions = client.get(BASE + "/conversations/" + conversation, headers=signed_in).json()["questions"]
    assert [q["state"] for q in questions] == ["queued", "done"]
    assert [q["position"] for q in questions] == [1, 2]
    missing = client.post(
        BASE + "/quick",
        headers=headers(),
        json={"name": "today", "projectId": "missing", "conversationId": None, "language": "en"},
    )
    assert missing.status_code == 404


def test_membership_withdrawal_hides_all_answer(client, signed_in, member_project, engine, owner):
    from sqlalchemy import delete

    project = member_project("Quick withdrawn")
    response = client.post(
        BASE + "/quick",
        headers=signed_in | {"Idempotency-Key": uuid4().hex},
        json={"name": "running", "projectId": None, "conversationId": None, "language": "en"},
    )
    assert response.status_code == 200
    conversation = response.json()["value"]["conversationId"]
    with engine.begin() as conn:
        conn.execute(
            delete(t.project_member).where(
                t.project_member.c.project_id == project, t.project_member.c.actor_id == owner
            )
        )
    question = client.get(BASE + "/conversations/" + conversation, headers=signed_in).json()["questions"][0]
    assert question["hidden"] is True and question["answer"] is None and question["text"] is None


def _send(client, signed_in, **changes):
    body = {"name": "running", "projectId": None, "conversationId": None, "language": "en"} | changes
    return client.post(BASE + "/quick", headers=signed_in | {"Idempotency-Key": uuid4().hex}, json=body)


def _stored(engine):
    with engine.connect() as conn:
        return (
            conn.execute(select(t.ask_question.c.id)).all(),
            conn.execute(select(t.ask_conversation.c.id)).all(),
        )


@pytest.mark.parametrize("field", ["projectId", "conversationId"])
@pytest.mark.parametrize("value", ["missing", "a\x00b"])
def test_unknown_target_is_not_found(client, signed_in, engine, field, value):
    before = _stored(engine)
    assert _send(client, signed_in, **{field: value}).status_code == 404
    assert _stored(engine) == before


@pytest.mark.parametrize(("code", "status"), [("not_found", 404), ("database_error", 409)])
def test_refused_function_stores_nothing(client, signed_in, engine, monkeypatch, code, status):
    from aegisflow.ask_manager import catalogue

    before = _stored(engine)
    monkeypatch.setattr(
        catalogue, "run", lambda *args, **kwargs: catalogue.Outcome(result=None, pieces=(), refused=code)
    )
    response = _send(client, signed_in)
    assert response.status_code == status and response.json()["code"] == code
    assert _stored(engine) == before


def test_membership_lost_before_saving_stores_nothing(
    client, signed_in, engine, monkeypatch, member_project, owner
):
    from sqlalchemy import delete

    from aegisflow.ask_manager import catalogue

    project = member_project("Quick race")
    before = _stored(engine)
    original = catalogue.run

    def leave(*args, **kwargs):
        outcome = original(*args, **kwargs)
        with engine.begin() as conn:
            conn.execute(
                delete(t.project_member).where(
                    t.project_member.c.project_id == project, t.project_member.c.actor_id == owner
                )
            )
        return outcome

    monkeypatch.setattr(catalogue, "run", leave)
    assert _send(client, signed_in).status_code == 404
    assert _stored(engine) == before


def test_running_table_shows_what_the_requests_screen_shows(
    client, signed_in, engine, member_project, make_request
):
    from sqlalchemy import update

    project = member_project("Quick running")
    running, _ = make_request(project), make_request(project)
    with engine.begin() as conn:
        conn.execute(update(t.request).where(t.request.c.id == running).values(status="running"))
        key = conn.scalar(select(t.request.c.key).where(t.request.c.id == running))
    value = _send(client, signed_in, projectId=project).json()["value"]
    read = client.get(BASE + "/conversations/" + value["conversationId"], headers=signed_in).json()
    [result] = read["questions"][0]["answer"]["results"]
    assert [row[0] for row in result["rows"]] == [key]
