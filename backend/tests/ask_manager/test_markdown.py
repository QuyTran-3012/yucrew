import re
from datetime import UTC, datetime, timedelta
from uuid import uuid4

import pytest
from sqlalchemy import delete, insert, update

from aegisflow.db import tables as t

BASE = "/api/v1/ask-manager/conversations"
PATH = "/api/v1/ask-manager/questions/{}/markdown"
NOW = datetime(2026, 12, 27, tzinfo=UTC)


def question(language="en"):
    hostile = "[x](https://bad.test) | <img> http://bad.test `\n# evil"
    return {
        "text": hostile,
        "language": language,
        "kind": "report",
        "state": "done",
        "hidden": False,
        "createdAt": NOW,
        "answer": {
            "asOf": NOW,
            "noSource": False,
            "blocks": [
                {"kind": "finding", "text": hostile, "sources": [0]},
                {"kind": "maybe", "text": hostile, "sources": []},
                {"kind": "table", "result": 0, "title": hostile},
                {"kind": "draft", "text": hostile + "\n````\nend", "reason": None},
                {"kind": "open", "route": "/manager"},
                {"kind": "open", "route": "//bad.test"},
            ],
            "results": [
                {"labels": [hostile, None, "empty"], "rows": [[hostile, "internal-id", None]], "more": True}
            ],
            "sources": [{"title": hostile, "route": "/manager"}, {"title": None, "route": None}],
        },
    }


@pytest.mark.parametrize(
    "language,missing,cause", [("en", "No data", "Possible cause:"), ("vi", "Chưa có số liệu", "Có thể do:")]
)
def test_render_hostile_content_and_languages(language, missing, cause):
    from aegisflow.ask_manager.markdown import render

    q = question(language)
    result = render(q, "https://console.test")
    assert missing in result and cause in result and "[1]" in result
    assert "internal\\-id" not in result
    assert "2026-12-27" in result and "UTC" in result
    assert result.count("](https://console.test/manager)") == 2
    outside = re.sub(r"(?ms)^(`{5,})\n.*?^\1$", "", result)
    assert "](https://bad.test)" not in outside and "<img>" not in outside
    assert re.findall(r"(?<!\\)\]\(([^)]+)\)", outside) == ["https://console.test/manager"] * 2
    assert "\\|" in result and "\\[x\\]" in result
    assert "`````\n" in result
    assert "Source no longer available" in result if language == "en" else "Nguồn không còn" in result
    q["answer"]["results"][0]["rows"] = []
    assert missing not in render(q, "https://console.test")


def create(client, signed_in, word):
    return client.post(
        BASE,
        json={"projectId": None, "screen": "manager", "text": word, "kind": "chat", "language": "en"},
        headers=signed_in | {"Idempotency-Key": uuid4().hex},
    ).json()["value"]


def test_download_headers_and_unavailable(client, signed_in, engine, owner):
    ids = create(client, signed_in, "Question")
    path = PATH.format(ids["questionId"])
    assert client.get(path, headers=signed_in).status_code == 409
    assert client.get(PATH.format("missing"), headers=signed_in).status_code == 404
    with engine.begin() as conn:
        conn.execute(
            update(t.ask_question)
            .where(t.ask_question.c.id == ids["questionId"])
            .values(state="done", ended_at=NOW, answer={"blocks": [], "sources": [], "no_source": True})
        )
    response = client.get(path, headers=signed_in)
    assert response.status_code == 200
    assert response.headers["content-type"] == "text/markdown; charset=utf-8"
    assert response.headers["cache-control"] == "no-store"
    assert response.headers["content-disposition"].startswith('attachment; filename="ask-manager-chat-')
    with engine.begin() as conn:
        conn.execute(insert(t.actor).values(id="other-" + ids["questionId"], kind="manager", name="Other"))
        conn.execute(
            update(t.ask_conversation)
            .where(t.ask_conversation.c.id == ids["conversationId"])
            .values(actor_id="other-" + ids["questionId"])
        )
    assert client.get(path, headers=signed_in).status_code == 404
    with engine.begin() as conn:
        conn.execute(
            update(t.ask_conversation)
            .where(t.ask_conversation.c.id == ids["conversationId"])
            .values(actor_id=owner, expires_at=NOW - timedelta(days=1000))
        )
    assert client.get(path, headers=signed_in).status_code == 404


@pytest.mark.parametrize("revocation", ["membership", "source"])
def test_revoked_answer_not_exported(client, signed_in, engine, owner, member_project, revocation):
    word = "private" + uuid4().hex
    ids = create(client, signed_in, word)
    project = member_project("Project")
    source = dict(
        kind="document", project_id=None, source_id="piece-" + uuid4().hex, version=None, digest="digest"
    )
    with engine.begin() as conn:
        conn.execute(
            update(t.ask_question)
            .where(t.ask_question.c.id == ids["questionId"])
            .values(
                state="done",
                ended_at=NOW,
                answer={
                    "blocks": [{"kind": "finding", "text": word}],
                    "sources": [source] if revocation == "source" else [],
                    "no_source": True,
                },
            )
        )
        if revocation == "source":
            conn.execute(
                insert(t.ask_library).values(
                    id=source["source_id"],
                    kind="document",
                    project_id=None,
                    source_id=source["source_id"],
                    part=0,
                    version="1",
                    digest="digest",
                    title="title",
                    body="body",
                    tags=[],
                    source_at=NOW,
                    withdrawn_at=NOW,
                )
            )
            conn.execute(insert(t.ask_source).values(question_id=ids["questionId"], **source))
        else:
            conn.execute(
                insert(t.ask_question_project).values(question_id=ids["questionId"], project_id=project)
            )
            conn.execute(
                delete(t.project_member).where(
                    t.project_member.c.project_id == project, t.project_member.c.actor_id == owner
                )
            )
    response = client.get(PATH.format(ids["questionId"]), headers=signed_in)
    assert response.status_code == 409 and response.json()["code"] == "answer_unavailable"
    assert word not in response.text


@pytest.mark.parametrize(
    ("language", "source", "withheld"),
    [("en", "No source", "The draft was withheld"), ("vi", "Không có nguồn", "Bản soạn đã bị giữ lại")],
)
def test_missing_source_and_withheld_draft_are_said(language, source, withheld):
    from aegisflow.ask_manager.markdown import render

    q = question(language)
    assert source not in render(q, "https://console.test")
    q["answer"] |= {
        "noSource": True,
        "sources": [],
        "blocks": [{"kind": "draft", "text": "secretword", "reason": "secret"}],
    }
    result = render(q, "https://console.test")
    assert source in result and withheld in result and "secretword" not in result


def test_line_separators_of_unicode_do_not_start_a_line():
    from aegisflow.ask_manager.markdown import _text

    assert _text("a\u2028# b\x85c\x0bd\r\n    e") == r"a \# b c d e"


def test_cells_that_hold_json_become_words():
    from aegisflow.ask_manager.markdown import _cell

    assert _cell("{}", False) == _cell("[]", False) == _cell(None, False) == "No data"
    assert _cell("{}", True) == "Chưa có số liệu"
    assert (
        _cell('{"running":2,"projects":["Notes","Shop"]}', False) == "running\\: 2 · projects\\: Notes, Shop"
    )
    assert _cell("too_few", False) == "Too few runs" and _cell("too_few", True) == "Chưa đủ lượt"
    assert _cell("{not json", False) == "\\{not json"
    assert _cell('{"a":"<b>|"}', False) == "a\\: &lt;b&gt;\\|"
    assert _cell(0, False) == "0" and _cell(False, False) == "False"
