"""Nháp Ask giữ nguồn và kiểm lại trước khi chia sẻ."""

import hashlib
import json
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from threading import Barrier
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import delete, func, insert, select, update

from aegisflow.context import agent_versions as av
from aegisflow.contracts.base import canonical_json
from aegisflow.db import tables as t
from tests.api.test_agent_activation import activate, checked
from tests.api.test_agent_activation import ready as ready

BASE = "/api/v1/ask-manager/questions/"


@pytest.fixture
def question(ready, app, engine, owner, member_project):
    stage = next(iter(av.materialize(ready[1]).config.prompts))
    prompt = av.materialize(ready[1]).config.prompts[stage] + "\nReviewed Ask guidance.\n"
    project = member_project("ask-source")
    cid, qid, piece = (uuid4().hex for _ in range(3))
    now = datetime.now(UTC)
    answer = {"blocks": [{"kind": "draft", "text": prompt}], "sources": [], "no_source": True}
    with engine.begin() as conn:
        conn.execute(
            insert(t.ask_library).values(
                id=piece,
                kind="document",
                project_id=project,
                source_id=piece,
                part=0,
                version="1",
                digest="a" * 64,
                title="Guidance",
                body="Reviewed guidance",
                tags=[],
                source_at=now,
            )
        )
        conn.execute(
            insert(t.ask_conversation).values(
                id=cid,
                actor_id=owner,
                project_id=project,
                screen="registry:" + stage,
                title="Draft",
                expires_at=now + timedelta(days=1),
            )
        )
        conn.execute(
            insert(t.ask_question).values(
                id=qid,
                conversation_id=cid,
                position=1,
                kind="draft",
                language="en",
                text="Draft guidance",
                state="done",
                answer=answer,
                ended_at=now,
            )
        )
        conn.execute(insert(t.ask_question_project).values(question_id=qid, project_id=project))
        conn.execute(
            insert(t.ask_source).values(
                question_id=qid,
                project_id=project,
                kind="document",
                source_id=piece,
                digest="a" * 64,
            )
        )
    return qid, cid, project, piece, stage, answer


def use(client, headers, qid, block=0, key="use"):
    return client.post(
        BASE + qid + "/draft", json={"block": block}, headers=headers | {"Idempotency-Key": key}
    )


def check(client, headers, response):
    assert response.status_code == 200
    url = "/api/v1/agent-drafts/" + response.json()["value"]["id"]
    draft = client.get(url)
    result = client.post(
        url + "/check",
        json={"revision": draft.json()["revision"]},
        headers=headers | {"Idempotency-Key": "check", "If-Match": draft.headers["etag"]},
    )
    assert result.status_code == 200
    draft = client.get(url)
    assert draft.json()["state"] == "checked"
    return url, draft


def confirmation(draft, project, answer):
    return {
        "digest": draft.json()["checkedDigest"],
        "projects": [
            {
                "projectId": project,
                "sourceDigests": [hashlib.sha256(canonical_json(answer)).hexdigest()],
            }
        ],
    }


def test_use_check_share_replay_and_metadata(client, signed_in, question, engine, caplog):
    qid, _, project, _, stage, answer = question
    with engine.connect() as conn:
        assert conn.scalar(select(func.count()).select_from(t.agent_draft)) == 0
    first = use(client, signed_in, qid)
    assert first.status_code == 200
    assert use(client, signed_in, qid).json() == first.json()
    assert use(client, signed_in, qid, 1).json()["code"] == "idempotency_conflict"
    assert use(client, signed_in, qid, key="other").json()["code"] == "draft_exists"
    url, draft = check(client, signed_in, first)
    assert draft.json()["changes"]["prompts"] == {stage: answer["blocks"][0]["text"]}
    assert all(not value for key, value in draft.json()["changes"].items() if key != "prompts")
    share = confirmation(draft, project, answer)
    assert activate(client, signed_in, url, draft).json()["code"] == "share_confirmation_required"
    assert activate(client, signed_in, url, draft, share=share).status_code == 200
    with engine.connect() as conn:
        row = conn.execute(select(t.agent_draft_source)).one()
        assert (row.kind, row.source_id, row.project_id) == ("ask", qid, project)
        assert row.source_digest == share["projects"][0]["sourceDigests"][0]
        audit = conn.scalar(select(t.audit_log.c.detail).where(t.audit_log.c.action == "ask_draft.command"))
        assert audit["questionId"] == qid and audit["sourceDigest"] == row.source_digest
        metadata = json.dumps(
            [
                conn.execute(select(table.c[col])).scalars().all()
                for table, col in (
                    (t.audit_log, "detail"),
                    (t.event, "payload"),
                    (t.idempotency_record, "response"),
                )
            ]
        )
    assert answer["blocks"][0]["text"] not in metadata + caplog.text + first.text


@pytest.mark.parametrize("change", ["withdraw", "membership", "delete", "answer", "expire", "scope"])
def test_sources_rechecked_at_approval(client, signed_in, question, engine, owner, change):
    qid, cid, project, piece, _, answer = question
    url, draft = check(client, signed_in, use(client, signed_in, qid))
    with engine.begin() as conn:
        if change == "withdraw":
            conn.execute(
                update(t.ask_library).where(t.ask_library.c.id == piece).values(withdrawn_at=func.now())
            )
        elif change == "membership":
            conn.execute(
                delete(t.project_member).where(
                    t.project_member.c.project_id == project, t.project_member.c.actor_id == owner
                )
            )
        elif change == "delete":
            conn.execute(delete(t.ask_question).where(t.ask_question.c.id == qid))
        elif change == "answer":
            conn.execute(
                update(t.ask_question)
                .where(t.ask_question.c.id == qid)
                .values(answer=answer | {"no_source": False})
            )
        elif change == "expire":
            conn.execute(
                update(t.ask_conversation).where(t.ask_conversation.c.id == cid).values(expires_at=func.now())
            )
        else:
            conn.execute(delete(t.ask_question_project).where(t.ask_question_project.c.question_id == qid))
            conn.execute(delete(t.ask_source).where(t.ask_source.c.question_id == qid))
    refused = activate(client, signed_in, url, draft, share=confirmation(draft, project, answer))
    assert refused.status_code == (404 if change == "membership" else 409)
    assert refused.json()["code"] == ("not_found" if change == "membership" else "evidence_unavailable")
    with engine.connect() as conn:
        assert conn.scalar(select(func.count()).select_from(t.evaluation_version)) == 0


@pytest.mark.parametrize(
    "change",
    [
        "withheld",
        "finding",
        "index",
        "chat",
        "foreign",
        "expired",
        "missing",
        "secret",
        "hidden",
        "membership",
        "screen",
        "queued",
    ],
)
def test_unusable_question_never_creates_draft(client, signed_in, question, engine, owner, change, caplog):
    qid, cid, project, piece, _, answer = question
    secret = "sk-" + uuid4().hex
    with engine.begin() as conn:
        if change in ("withheld", "finding", "secret"):
            block = (
                {"kind": "draft", "text": "withheld", "reason": "secret"}
                if change == "withheld"
                else (
                    {"kind": "finding", "text": "Observation"}
                    if change == "finding"
                    else {"kind": "draft", "text": secret}
                )
            )
            conn.execute(
                update(t.ask_question)
                .where(t.ask_question.c.id == qid)
                .values(answer=answer | {"blocks": [block]})
            )
        elif change == "chat":
            conn.execute(update(t.ask_question).where(t.ask_question.c.id == qid).values(kind="chat"))
        elif change == "foreign":
            conn.execute(insert(t.actor).values(id="other", kind="owner", name="Other"))
            conn.execute(
                update(t.ask_conversation).where(t.ask_conversation.c.id == cid).values(actor_id="other")
            )
        elif change == "expired":
            conn.execute(
                update(t.ask_conversation).where(t.ask_conversation.c.id == cid).values(expires_at=func.now())
            )
        elif change == "hidden":
            conn.execute(
                update(t.ask_library).where(t.ask_library.c.id == piece).values(withdrawn_at=func.now())
            )
        elif change == "membership":
            conn.execute(
                delete(t.project_member).where(
                    t.project_member.c.project_id == project, t.project_member.c.actor_id == owner
                )
            )
        elif change == "screen":
            conn.execute(
                update(t.ask_conversation).where(t.ask_conversation.c.id == cid).values(screen="manager")
            )
        elif change == "queued":
            conn.execute(
                update(t.ask_question)
                .where(t.ask_question.c.id == qid)
                .values(state="queued", answer=None, ended_at=None)
            )
    response = use(
        client, signed_in, "invented" if change == "missing" else qid, 99 if change == "index" else 0
    )
    expected = 404 if change in ("foreign", "expired", "missing") else 409
    assert response.status_code == expected
    if change in ("hidden", "membership"):
        assert response.json()["code"] == "evidence_unavailable"
    assert secret not in response.text + caplog.text
    with engine.connect() as conn:
        assert conn.scalar(select(func.count()).select_from(t.agent_draft)) == 0


def test_all_source_projects_are_recorded(client, signed_in, question, engine, member_project):
    qid, _, project, _, _, _ = question
    other = member_project("second-source")
    with engine.begin() as conn:
        conn.execute(
            insert(t.ask_source).values(
                question_id=qid, project_id=other, kind="project_figures", source_id=other
            )
        )
    result = use(client, signed_in, qid)
    assert result.status_code == 200
    with engine.connect() as conn:
        assert set(conn.scalars(select(t.agent_draft_source.c.project_id))) == {project, other}


def test_no_project_needs_no_confirmation(client, signed_in, question, engine):
    qid, cid, _, _, _, _ = question
    with engine.begin() as conn:
        conn.execute(delete(t.ask_source).where(t.ask_source.c.question_id == qid))
        conn.execute(delete(t.ask_question_project).where(t.ask_question_project.c.question_id == qid))
        conn.execute(update(t.ask_conversation).where(t.ask_conversation.c.id == cid).values(project_id=None))
    url, draft = check(client, signed_in, use(client, signed_in, qid))
    assert draft.json()["sources"] == []
    assert activate(client, signed_in, url, draft).status_code == 200


def test_two_connections_create_one_draft(client, signed_in, question, app, settings, engine, monkeypatch):
    from aegisflow.evaluation import pointer

    barrier, connections = Barrier(2, timeout=10), set()
    original = pointer.lock_latest

    def together(conn):
        connections.add(id(conn.connection.driver_connection))
        barrier.wait()
        return original(conn)

    monkeypatch.setattr(pointer, "lock_latest", together)

    def post(index):
        # Client gốc giữ lifespan; tab chỉ gửi HTTP như các test race Registry.
        tab = TestClient(app, base_url=settings.console_origin, cookies=client.cookies)
        return use(tab, signed_in, question[0], key=f"race-{index}")

    with ThreadPoolExecutor(max_workers=2) as pool:
        responses = list(pool.map(post, range(2), timeout=30))
    assert sorted(r.status_code for r in responses) == [200, 409]
    assert next(r for r in responses if r.status_code == 409).json()["code"] == "draft_exists"
    with engine.connect() as conn:
        assert conn.scalar(select(func.count()).select_from(t.agent_draft)) == 1
    assert len(connections) == 2


def test_base_is_current_version(client, signed_in, question, app, engine):
    url, draft, _ = checked(client, signed_in, app)
    assert activate(client, signed_in, url, draft).status_code == 200
    result = use(client, signed_in, question[0])
    assert result.status_code == 200
    with engine.connect() as conn:
        assert (
            conn.scalar(
                select(t.agent_draft.c.base_version).where(t.agent_draft.c.id == result.json()["value"]["id"])
            )
            == draft.json()["checkedDigest"]
        )
