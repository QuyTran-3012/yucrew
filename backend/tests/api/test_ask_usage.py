from datetime import UTC, datetime

from sqlalchemy import insert

from aegisflow.db import tables as t


def test_ask_usage_scope_groups_and_pages(client, signed_in, owner, member_project, make_project, engine):
    project = member_project("Ask cost")
    other = make_project("Other")
    shared = member_project("Shared")
    fleet_before = client.get("/api/v1/fleet", params={"projectId": project}).json()
    now = datetime(2026, 1, 1, 17, tzinfo=UTC)
    with engine.begin() as conn:
        conn.execute(
            insert(t.runtime_account).values(
                id="cost-account", provider="openai", label="Fake", status="active", kind="api_key"
            )
        )
        conn.execute(
            insert(t.tariff).values(
                provider="openai",
                model="fake",
                revision="v1",
                effective_from=datetime(2025, 1, 1, tzinfo=UTC),
                currency="USD",
                prices=dict(input="1", cache_read="1", cache_write="1", output="2"),
            )
        )
        for number, status, send, projects in (
            (1, "settled", "answered", (project,)),
            (2, "settled", "answered", (project, shared)),
            (3, "pending", "unknown", (project,)),
            (4, "held", "sent", (project,)),
            (5, "settled", "prepared", (project,)),
            (6, "settled", "answered", (other,)),
        ):
            usage = (
                dict(
                    provider="openai",
                    adapter_namespace="ask",
                    adapter_call_key=str(number),
                    model="fake",
                    input_total=10,
                    output_total=2,
                    observed_at=now.isoformat(),
                )
                if number in (1, 2)
                else None
            )
            conn.execute(
                insert(t.ask_call).values(
                    id=f"ask-{number}",
                    question_id=f"q-{number}",
                    actor_id=owner,
                    number=1,
                    generation=1,
                    account_id="cost-account",
                    provider="openai",
                    model="fake",
                    tier="strong",
                    send_state=send,
                    deadline_at=now,
                    sent_at=now if send != "prepared" else None,
                    status=status,
                    reserved_tokens=100,
                    usage=usage,
                    pending_since=now if status == "pending" else None,
                    settled_at=now if status == "settled" else None,
                )
            )
            conn.execute(
                insert(t.ask_call_project), [dict(call_id=f"ask-{number}", project_id=p) for p in projects]
            )
    fleet_after = client.get("/api/v1/fleet", params={"projectId": project}).json()
    assert fleet_before.pop("asOf") <= fleet_after.pop("asOf")
    assert fleet_after == fleet_before
    base = f"/api/v1/projects/{project}/usage"
    for by in ("stage", "task", "request", "cli", "provider", "model", "day"):
        data = client.get(f"{base}/summary", params={"by": by}).json()
        assert data["total"]["calls"] == 2
        assert data["total"]["spent"] == 12
        assert data["total"]["missingCalls"] == 1
        assert data["total"]["unpricedCalls"] == 1
        assert data["total"]["cost"] == {"USD": "0.000014"}
        assert sum(row["calls"] for row in data["items"]) == 2
        for row in data["items"]:
            page = client.get(f"{base}/calls", params={"by": by, "key": row["key"], "limit": 1}).json()
            items = page["items"]
            while page["nextCursor"]:
                page = client.get(
                    f"{base}/calls",
                    params={"by": by, "key": row["key"], "limit": 1, "cursor": page["nextCursor"]},
                ).json()
                items += page["items"]
            assert len(items) == row["calls"]
            assert all(item["source"] == "ask_manager" for item in items)
            assert all(item["cost"] is None for item in items if item["recordId"] == "ask-3")
    assert (
        client.get(f"{base}/summary", params={"by": "day", "from": "2026-01-01", "to": "2026-01-01"}).json()[
            "total"
        ]["calls"]
        == 0
    )
    assert (
        client.get(f"{base}/summary", params={"by": "day", "from": "2026-01-02", "to": "2026-01-02"}).json()[
            "total"
        ]["calls"]
        == 2
    )
    # Lượt dùng hai project không thuộc riêng project nào, dù mã nào đứng trước.
    assert client.get(f"/api/v1/projects/{shared}/usage/summary?by=stage").json()["total"]["calls"] == 0
    system = client.get("/api/v1/usage/summary", params={"by": "project"}).json()
    assert system["total"]["calls"] == 4
    assert {row["key"]: row["calls"] for row in system["items"]} == {project: 2, other: 1, "ask-manager": 1}
    # Lượt đã tất toán mà không có số liệu vẫn có ngày, nên lọc theo ngày không làm nó biến mất.
    dated = {"by": "day", "from": "2026-01-02", "to": "2026-01-02"}
    assert client.get("/api/v1/usage/summary", params=dated).json()["total"]["calls"] == 4
    assert client.get(f"/api/v1/projects/{other}/usage/summary?by=stage").status_code == 404


def test_mixed_stage_and_ask_pages_and_constant_queries(
    client, signed_in, owner, member_project, seed_gate, engine
):
    from sqlalchemy import event, select

    project = member_project("Mixed cost")
    seed_gate(project)
    now = datetime(2026, 1, 1, 17, tzinfo=UTC)
    with engine.begin() as conn:
        attempt = conn.scalar(select(t.attempt.c.id).where(t.attempt.c.project_id == project))
        for n in range(2):
            conn.execute(
                insert(t.usage_record).values(
                    project_id=project,
                    id=f"stage-{n}",
                    attempt_id=attempt,
                    provider="openai",
                    source_namespace="test",
                    provider_call_id=f"stage-{n}",
                    payload=dict(
                        provider="openai",
                        source_namespace="test",
                        provider_call_id=f"stage-{n}",
                        model="fake",
                        observed_at=now.isoformat(),
                        input_total=3,
                        output_total=1,
                    ),
                )
            )
        conn.execute(
            insert(t.runtime_account).values(
                id="mixed-account", provider="openai", label="Fake", status="active", kind="api_key"
            )
        )

        def add(n):
            conn.execute(
                insert(t.ask_call).values(
                    id=f"mixed-{n}",
                    question_id=f"mixed-q-{n}",
                    actor_id=owner,
                    number=1,
                    generation=1,
                    account_id="mixed-account",
                    provider="openai",
                    model="fake",
                    tier="cheap",
                    send_state="unknown",
                    deadline_at=now,
                    sent_at=now,
                    status="pending",
                    pending_since=now,
                    reserved_tokens=100,
                )
            )
            conn.execute(insert(t.ask_call_project).values(call_id=f"mixed-{n}", project_id=project))

        add(0)
        add(1)
    base = f"/api/v1/projects/{project}/usage"
    counts = []

    def count(*args):
        counts[-1] += 1

    event.listen(engine, "before_cursor_execute", count)
    try:
        counts.append(0)
        summary = client.get(f"{base}/summary?by=provider").json()
        assert summary["total"]["calls"] == 4
        assert summary["total"]["spent"] == 8
        page = client.get(f"{base}/calls", params={"by": "provider", "key": "openai", "limit": 2}).json()
        first = page["items"]
        second = client.get(
            f"{base}/calls",
            params={"by": "provider", "key": "openai", "limit": 2, "cursor": page["nextCursor"]},
        ).json()["items"]
        assert len(first + second) == 4
        assert {item["source"] for item in first + second} == {"stage", "ask_manager"}
        first_count = counts[-1]
        event.remove(engine, "before_cursor_execute", count)
        with engine.begin() as conn:
            for n in range(2, 200):
                add(n)
        event.listen(engine, "before_cursor_execute", count)
        counts.append(0)
        assert client.get(f"{base}/summary?by=provider").json()["total"]["calls"] == 202
        page = client.get(f"{base}/calls", params={"by": "provider", "key": "openai", "limit": 2}).json()
        client.get(
            f"{base}/calls",
            params={"by": "provider", "key": "openai", "limit": 2, "cursor": page["nextCursor"]},
        )
        assert counts[-1] == first_count
    finally:
        event.remove(engine, "before_cursor_execute", count)
