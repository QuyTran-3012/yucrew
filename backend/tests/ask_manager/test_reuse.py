from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import select, update

from aegisflow.ask_manager import catalogue, jobs
from aegisflow.ask_manager.history import NewQuestion
from aegisflow.ask_manager.output import StoredAnswer
from aegisflow.ask_manager.tool_types import ToolResult
from aegisflow.db import tables as t
from tests.ask_manager.test_jobs import question as question
from tests.ask_manager.test_model_loop import ANSWER, TOOLS, Fake, run
from tests.ask_manager.test_model_loop import setup as setup
from tests.usage import NOW


def test_again_and_prompt_contract():
    assert NewQuestion(text="Hello", kind="chat", language="en", again=True).again
    assert StoredAnswer(blocks=(), sources=(), no_source=True).prompt is None


@pytest.mark.parametrize("again", [False, True])
def test_reuse_or_ask_again(engine, setup, question, again, monkeypatch):
    result = ToolResult(name="project_figures", columns=(), rows=(), sources=(), as_of=NOW)
    monkeypatch.setattr(catalogue, "run", lambda *a, **k: catalogue.Outcome(result=result))
    project, claimed, context = setup
    first = Fake(TOOLS, ANSWER)
    original = run(engine, setup, first)
    assert original.state == "done" and len(first.messages) == 2
    question("second")
    with engine.begin() as conn:
        conn.execute(
            update(t.ask_conversation).where(t.ask_conversation.c.id == "second").values(project_id=project)
        )
        if again:
            conn.execute(
                update(t.ask_question).where(t.ask_question.c.id == "second").values(reused_from="second")
            )
    next_claim = jobs.claim(engine, "loop", now=NOW)
    assert next_claim is not None
    fake = Fake(ANSWER)
    row = run(engine, (project, next_claim, context), fake)
    assert row.state == "done"
    assert len(fake.messages) == int(again)
    assert row.reused_from == (None if again else claimed.id)
    with engine.connect() as conn:
        assert len(conn.execute(select(t.ask_call).where(t.ask_call.c.question_id == "second")).all()) == int(
            again
        )


@pytest.mark.parametrize("change", ["data", "refused", "day", "language", "model", "prompt", "second"])
def test_changed_conditions_call_model(engine, setup, question, monkeypatch, change):
    project, _, context = setup
    state = {"value": 1, "refused": False}

    def read(*args, **kwargs):
        if state["refused"]:
            return catalogue.Outcome(refused="not_found")
        return catalogue.Outcome(
            result=ToolResult(
                name="project_figures", columns=("n",), rows=((state["value"],),), sources=(), as_of=NOW
            )
        )

    monkeypatch.setattr(catalogue, "run", read)
    original = run(engine, setup, Fake(TOOLS, ANSWER))
    assert original.state == "done"
    question("second")
    with engine.begin() as conn:
        conn.execute(
            update(t.ask_conversation).where(t.ask_conversation.c.id == "second").values(project_id=project)
        )
        if change == "language":
            conn.execute(update(t.ask_question).where(t.ask_question.c.id == "second").values(language="vi"))
        elif change == "day":
            conn.execute(
                update(t.ask_question)
                .where(t.ask_question.c.id == "second")
                .values(created_at=NOW + timedelta(days=1))
            )
        elif change == "model":
            conn.execute(
                update(t.ask_question).where(t.ask_question.c.id == original.id).values(model="other")
            )
        elif change == "prompt":
            answer = dict(original.answer)
            answer["prompt"] = "different"
            conn.execute(
                update(t.ask_question).where(t.ask_question.c.id == original.id).values(answer=answer)
            )
        elif change == "second":
            conn.execute(update(t.ask_question).where(t.ask_question.c.id == "second").values(position=2))
    state["value"] = 2 if change == "data" else 1
    state["refused"] = change == "refused"
    claimed = jobs.claim(engine, "loop", now=NOW)
    assert claimed is not None
    fake = Fake(ANSWER)
    row = run(engine, (project, claimed, context), fake)
    assert row.state == "done" and row.reused_from is None
    assert len(fake.messages) == 1


def test_original_deleted_during_recheck_calls_model(engine, setup, question, monkeypatch):
    from aegisflow.ask_manager import history

    project, _, context = setup
    calls = []
    result = ToolResult(name="project_figures", columns=(), rows=(), sources=(), as_of=NOW)

    def read(*args, **kwargs):
        calls.append(1)
        if len(calls) == 2:
            with engine.begin() as conn:
                history.delete_conversation(conn, "question", now=NOW)
        return catalogue.Outcome(result=result)

    monkeypatch.setattr(catalogue, "run", read)
    assert run(engine, setup, Fake(TOOLS, ANSWER)).state == "done"
    question("second")
    with engine.begin() as conn:
        conn.execute(
            update(t.ask_conversation).where(t.ask_conversation.c.id == "second").values(project_id=project)
        )
    claimed = jobs.claim(engine, "loop", now=NOW)
    assert claimed is not None
    fake = Fake(ANSWER)
    row = run(engine, (project, claimed, context), fake)
    assert row.state == "done" and row.reused_from is None and len(fake.messages) == 1


def _twice(engine, setup, question, monkeypatch, change):
    """Hỏi cùng một câu hai lần; `change(conn, first)` chạy trước khi worker nhận câu thứ hai."""
    project, _, context = setup
    result = ToolResult(name="project_figures", columns=("n",), rows=((1,),), sources=(), as_of=NOW)
    monkeypatch.setattr(catalogue, "run", lambda *a, **k: catalogue.Outcome(result=result))
    first = run(engine, setup, Fake(TOOLS, ANSWER))
    question("second")
    with engine.begin() as conn:
        conn.execute(
            update(t.ask_conversation).where(t.ask_conversation.c.id == "second").values(project_id=project)
        )
        change(conn, first)
    claimed = jobs.claim(engine, "loop", now=NOW)
    assert claimed is not None
    fake = Fake(ANSWER)
    row = run(engine, (project, claimed, context), fake)
    assert row.id == "second" and row.state == "done"
    return row, len(fake.messages)


@pytest.mark.parametrize("change", ["project", "all", "person", "screen", "text", "withdrawn", "membership"])
def test_other_scope_or_lost_right_calls_model(
    engine, setup, question, monkeypatch, member_project, owner, change
):
    from sqlalchemy import delete, insert

    other = member_project("Other project")

    def apply(conn, first):
        chat = update(t.ask_conversation).where(t.ask_conversation.c.id == "second")
        if change == "project":
            conn.execute(chat.values(project_id=other))
        elif change == "all":
            conn.execute(chat.values(project_id=None))
        elif change == "person":
            conn.execute(insert(t.actor).values(id="other-person", kind="owner", name="Other"))
            conn.execute(insert(t.project_member).values(project_id=setup[0], actor_id="other-person"))
            conn.execute(chat.values(actor_id="other-person"))
        elif change == "screen":
            conn.execute(chat.values(screen="cost"))
        elif change == "text":
            conn.execute(update(t.ask_question).where(t.ask_question.c.id == "second").values(text="Else?"))
        elif change == "withdrawn":
            conn.execute(
                insert(t.ask_library).values(
                    id="piece",
                    kind="document",
                    project_id=None,
                    source_id="doc",
                    part=0,
                    version="1",
                    digest="d",
                    title="t",
                    body="b",
                    tags=[],
                    source_at=NOW,
                    withdrawn_at=NOW,
                )
            )
            conn.execute(
                insert(t.ask_source).values(
                    question_id=first.id, kind="document", source_id="piece", digest="d"
                )
            )
        else:
            conn.execute(insert(t.ask_question_project).values(question_id=first.id, project_id=other))
            conn.execute(
                delete(t.project_member).where(
                    t.project_member.c.project_id == other, t.project_member.c.actor_id == owner
                )
            )

    row, calls = _twice(engine, setup, question, monkeypatch, apply)
    assert calls == 1 and row.reused_from is None


def test_reused_answer_keeps_time_sources_and_zero_tokens(engine, setup, question, monkeypatch, owner):
    from aegisflow.ask_manager import history, reading
    from aegisflow.ask_manager.sources import Source

    project, _, _ = setup
    secret = "sk-" + "a1B2" * 8

    def apply(conn, first):
        # Câu gốc đã lưu bản che; câu mới dán lại nguyên secret và thừa khoảng trắng.
        conn.execute(
            update(t.ask_question).where(t.ask_question.c.id == first.id).values(text="Why  [line withheld]")
        )
        conn.execute(
            update(t.ask_question).where(t.ask_question.c.id == "second").values(text=f"Why\n{secret}")
        )
        # Phần đọc so hạn với giờ thật của Postgres, không phải NOW.
        conn.execute(update(t.ask_conversation).values(expires_at=datetime.now(UTC) + timedelta(days=1)))
        source = Source(kind="project_figures", project_id=project, source_id=project)
        conn.execute(t.ask_source.insert().values(question_id=first.id, **source.model_dump()))

    row, calls = _twice(engine, setup, question, monkeypatch, apply)
    assert calls == 0 and secret not in row.text
    with engine.begin() as conn:
        sources = conn.execute(select(t.ask_source).where(t.ask_source.c.question_id == "second")).all()
        assert [item.source_id for item in sources] == [project]
        first = conn.scalar(select(t.ask_question.c.as_of).where(t.ask_question.c.id == row.reused_from))
        shown = reading.question(conn, owner, "second")
        assert shown["reusedAt"] == first and shown["tokens"] == 0
        history.delete_conversation(conn, "question", now=NOW)
        assert reading.question(conn, owner, "second")["reusedAt"] == first
