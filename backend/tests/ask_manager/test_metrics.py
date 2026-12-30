from datetime import UTC, datetime, timedelta

from sqlalchemy import event, insert, select

from aegisflow.api.sessions import Actor
from aegisflow.ask_manager.metrics import metric, metrics
from aegisflow.db import tables as t

NOW = datetime(2026, 12, 27, 3, tzinfo=UTC)


def _question(
    conn, actor, key, kind, *, state="done", when=NOW - timedelta(minutes=1), reused_from=None, answer=None
):
    if state == "done" and answer is None:
        answer = {"blocks": []}
    conn.execute(
        insert(t.ask_conversation).values(
            id=f"chat-{key}",
            actor_id=actor,
            screen="manager",
            title="hidden",
            expires_at=when + timedelta(days=1),
        )
    )
    conn.execute(
        insert(t.ask_question).values(
            id=key,
            conversation_id=f"chat-{key}",
            position=1,
            kind=kind,
            language="en",
            text="private question",
            state=state,
            reason="failed" if state == "failed" else None,
            answer=answer,
            reused_from=reused_from,
            created_at=when,
            ended_at=when if state in ("done", "failed", "cancelled") else None,
        )
    )


def _call(conn, key, number, *, actor="owner", spent, status="settled", send_state="answered"):
    conn.execute(
        insert(t.ask_call).values(
            id=f"call-{key}-{number}",
            question_id=key,
            actor_id=actor,
            number=number,
            generation=0,
            account_id="account",
            provider="fake",
            model="fake",
            tier="cheap",
            send_state=send_state,
            deadline_at=NOW + timedelta(minutes=1),
            sent_at=NOW,
            status=status,
            reserved_tokens=1000,
            spent_tokens=spent,
            pending_since=NOW if status == "pending" else None,
            settled_at=NOW if status == "settled" else None,
        )
    )


def test_metrics_group_by_kind_scope_period_and_library_without_loading_text(engine, owner):
    answer = {
        "blocks": [],
        "sources": [],
        "no_source": True,
        "results": [],
        "calls": [{"name": "search_library", "args": {}, "digest": "d", "tokens": 7}],
    }
    with engine.begin() as conn:
        conn.execute(insert(t.actor).values(id="other", kind="manager", name="Other"))
        conn.execute(
            insert(t.runtime_account).values(
                id="account", provider="openai", label="Fake", status="active", kind="api_key"
            )
        )
        _question(conn, owner, "chat", "chat", answer=answer)
        _call(conn, "chat", 1, actor=owner, spent=11)
        _question(conn, owner, "explain", "explain")
        _question(conn, owner, "draft", "draft", reused_from="chat")
        _question(conn, owner, "report", "report")
        _call(conn, "report", 1, actor=owner, spent=13, status="pending", send_state="unknown")
        _question(conn, owner, "quick", "quick")
        _question(conn, owner, "failed", "quick", state="failed")
        _question(conn, owner, "old", "quick", when=NOW - timedelta(days=31))
        _question(conn, "other", "other", "chat")

    with engine.connect() as conn:
        assert conn.scalar(select(t.ask_question.c.id).where(t.ask_question.c.id == "chat")) == "chat"
        result = metrics(conn, owner, days=30, now=NOW)

    assert result.total.questions == 5
    assert result.total.without_model_call == metric(3, 5)
    assert result.total.reused == metric(1, 5)
    assert result.total.known_tokens == 11
    assert result.total.unknown_tokens == 1
    assert result.total.median_tokens == 11
    assert result.by_kind[0].kind == "chat"
    assert next(row for row in result.by_kind if row.kind == "report").median_tokens is None
    assert result.library.answers == 1
    assert result.library.estimated_tokens == 7


def test_metrics_empty_and_fixed_query_count(engine, owner):
    queries = []

    def count(_, __, statement, ___, ____, _____):
        queries.append(statement)

    with engine.connect() as conn:
        event.listen(conn, "before_cursor_execute", count)
        try:
            result = metrics(conn, owner, days=30, now=NOW)
        finally:
            event.remove(conn, "before_cursor_execute", count)
    assert len(queries) == 1
    assert result.total.questions == 0
    assert result.total.median_tokens is None
    assert result.library.answers == 0


def test_metrics_route_is_owner_only(client, signed_in, app, owner):
    from aegisflow.api.security import require_actor

    app.dependency_overrides[require_actor] = lambda: Actor(id=owner, kind="manager")
    try:
        response = client.get("/api/v1/ask-manager/metrics")
    finally:
        app.dependency_overrides.clear()
    assert response.status_code == 404


def test_metrics_route_names_and_limits(client, signed_in, engine, owner):
    with engine.begin() as conn:
        _question(conn, owner, "quick", "quick", when=datetime.now(UTC) - timedelta(minutes=1))
    body = client.get("/api/v1/ask-manager/metrics?days=1").json()
    assert body["total"]["withoutModelCall"] == {"numerator": 1, "denominator": 1}
    assert body["total"]["medianTokens"] is None and body["library"] == {"answers": 0, "estimatedTokens": 0}
    assert [row["kind"] for row in body["byKind"]] == ["chat", "explain", "draft", "report", "quick"]
    assert "private question" not in str(body)
    for days in (0, 31):
        assert client.get(f"/api/v1/ask-manager/metrics?days={days}").status_code == 422
