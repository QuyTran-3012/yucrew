from aegisflow.db.engine import etag_of
from tests.usage import assert_invariant


def test_raise_budget(client, signed_in, member_project, make_request, engine):
    project = member_project("project")
    request = make_request(project, workflow="small-change")
    headers = signed_in | {"Idempotency-Key": "raise-one", "If-Match": etag_of(request, 1)}
    url = f"/api/v1/projects/{project}/requests/{request}/budget"
    body = {"limitTokens": 900000, "limitMinutes": 100, "revision": 1}
    response = client.post(url, json=body, headers=headers)
    assert response.status_code == 200
    assert client.post(url, json=body, headers=headers).json() == response.json()
    with engine.connect() as conn:
        assert_invariant(conn)


def test_validation_and_scope(client, signed_in, member_project, make_project, make_request, engine):
    project = member_project("project")
    other = make_project("other")
    request = make_request(project, workflow="small-change")
    url = f"/api/v1/projects/{project}/requests/{request}/budget"
    headers = signed_in | {"Idempotency-Key": "validation", "If-Match": etag_of(request, 1)}
    for body in (
        {"revision": 1},
        {"revision": 1, "limitTokens": 800000},
        {"revision": 1, "limitMinutes": 90},
    ):
        response = client.post(url, json=body, headers=headers)
        assert response.status_code == 422
        assert response.json()["code"]
    assert (
        client.post(
            url,
            json={"revision": 1, "limitTokens": 900000},
            headers=signed_in | {"Idempotency-Key": "missing"},
        ).status_code
        == 428
    )
    assert client.post(url, json={"revision": 2, "limitTokens": 900000}, headers=headers).status_code == 412
    assert (
        client.post(
            f"/api/v1/projects/{other}/requests/{request}/budget",
            json={"revision": 1, "limitTokens": 900000},
            headers=headers,
        ).status_code
        == 404
    )
    with engine.connect() as conn:
        assert_invariant(conn)


def test_reservations_and_resolve(client, signed_in, member_project, make_request, engine, app):
    from aegisflow.usage.funds import CallScope, lock_funds
    from aegisflow.usage.reserve import mark_unknown, reserve

    project = member_project("project")
    request = make_request(project, workflow="small-change")
    with engine.begin() as conn:
        funds = lock_funds(
            conn,
            CallScope(project_id=project, request_id=request, request_limit=800000),
            defaults=app.state.budget_policy,
        )
        reserve(conn, "call-one", funds, 100, project_id=project, request_id=request)
        mark_unknown(conn, project, "call-one")
    url = f"/api/v1/projects/{project}/reservations"
    response = client.get(url, params={"status": "pending", "limit": 1})
    assert response.status_code == 200
    assert response.json()["items"][0]["held"] == 100
    headers = signed_in | {"Idempotency-Key": "resolve-one"}
    response = client.post(url + "/call-one/resolve", json={"actualTokens": None}, headers=headers)
    assert response.status_code == 200
    assert response.json()["value"]["spent"] == 100
    assert (
        client.post(url + "/call-one/resolve", json={"actualTokens": None}, headers=headers).json()
        == response.json()
    )
    assert (
        client.post(
            url + "/call-one/resolve",
            json={"actualTokens": None},
            headers=signed_in | {"Idempotency-Key": "resolve-two"},
        ).status_code
        == 409
    )
    assert client.get(url, params={"status": "pending"}).json()["items"] == []
    with engine.connect() as conn:
        assert_invariant(conn)


def test_concurrent_raises(client, signed_in, member_project, make_request, engine):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Barrier

    project = member_project("project")
    request = make_request(project, workflow="small-change")
    barrier = Barrier(2, timeout=10)
    url = f"/api/v1/projects/{project}/requests/{request}/budget"

    def raise_limit(number):
        barrier.wait()
        return client.post(
            url,
            json={"revision": 1, "limitTokens": 900000 + number},
            headers=signed_in | {"Idempotency-Key": f"race-{number}", "If-Match": etag_of(request, 1)},
        ).status_code

    with ThreadPoolExecutor(max_workers=2) as pool:
        assert sorted(pool.map(raise_limit, (1, 2))) == [200, 412]
    with engine.connect() as conn:
        assert_invariant(conn)


def test_raise_concurrent_reserve(client, signed_in, member_project, make_request, engine, app):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Barrier

    from aegisflow.usage.funds import CallScope, Reservation, lock_funds
    from aegisflow.usage.reserve import reserve

    project = member_project("project")
    request = make_request(project, workflow="small-change")
    barrier = Barrier(2, timeout=10)

    def do_raise():
        barrier.wait()
        return client.post(
            f"/api/v1/projects/{project}/requests/{request}/budget",
            json={"revision": 1, "limitTokens": 900000},
            headers=signed_in | {"Idempotency-Key": "race-raise", "If-Match": etag_of(request, 1)},
        ).status_code

    def do_reserve():
        barrier.wait()
        with engine.begin() as conn:
            funds = lock_funds(
                conn,
                CallScope(project_id=project, request_id=request, request_limit=800000),
                defaults=app.state.budget_policy,
            )
            result = reserve(conn, "race-call", funds, 100, project_id=project, request_id=request)
            assert isinstance(result, Reservation)
            return result.status

    with ThreadPoolExecutor(max_workers=2) as pool:
        first, second = pool.submit(do_raise), pool.submit(do_reserve)
        assert first.result(timeout=15) == 200
        assert second.result(timeout=15) == "held"
    with engine.connect() as conn:
        assert_invariant(conn)


def test_manager_cannot_run_commands(client, signed_in, owner, member_project, make_request, engine):
    from sqlalchemy import update

    from aegisflow.db import tables

    project = member_project("project")
    request = make_request(project, workflow="small-change")
    with engine.begin() as conn:
        conn.execute(update(tables.actor).where(tables.actor.c.id == owner).values(kind="manager"))
    headers = signed_in | {"Idempotency-Key": "manager", "If-Match": etag_of(request, 1)}
    assert (
        client.post(
            f"/api/v1/projects/{project}/requests/{request}/budget",
            json={"revision": 1, "limitTokens": 900000},
            headers=headers,
        ).status_code
        == 403
    )
    assert (
        client.post(
            f"/api/v1/projects/{project}/reservations/missing/resolve",
            json={"actualTokens": None},
            headers=headers,
        ).status_code
        == 403
    )
    with engine.connect() as conn:
        assert_invariant(conn)


def _pending(engine, app, project, request, *calls):
    from aegisflow.usage.funds import CallScope, lock_funds
    from aegisflow.usage.reserve import mark_unknown, reserve

    for call in calls:
        with engine.begin() as conn:
            funds = lock_funds(
                conn,
                CallScope(project_id=project, request_id=request, request_limit=1000),
                defaults=app.state.budget_policy,
            )
            reserve(conn, call, funds, 100, project_id=project, request_id=request)
            mark_unknown(conn, project, call)


def test_raise_keeps_the_status_and_records_both_numbers(
    client, signed_in, member_project, make_request, engine
):
    from sqlalchemy import select

    from aegisflow.db import tables as t

    project = member_project("project")
    request = make_request(project, workflow="small-change")
    by_id = select(t.request).where(t.request.c.project_id == project, t.request.c.id == request)
    with engine.connect() as conn:
        before = conn.execute(by_id).one()
    response = client.post(
        f"/api/v1/projects/{project}/requests/{request}/budget",
        json={"revision": 1, "limitTokens": 900000},
        headers=signed_in | {"Idempotency-Key": "event", "If-Match": etag_of(request, 1)},
    )
    assert response.status_code == 200
    with engine.connect() as conn:
        after = conn.execute(by_id).one()
        assert (after.status, after.revision, after.budget_minutes) == (before.status, 2, None)
        event = conn.execute(select(t.event).where(t.event.c.type == "budget.raised")).one()
        assert event.actor_id is not None
        assert event.payload == {
            "requestId": request,
            "oldTokens": 800000,
            "newTokens": 900000,
            "oldMinutes": 90,
            "newMinutes": 90,
        }
        assert_invariant(conn)


def test_limit_cannot_go_below_what_is_already_used(
    client, signed_in, member_project, make_request, engine, app
):
    from sqlalchemy import update

    from aegisflow.db import tables as t

    project = member_project("project")
    request = make_request(project, workflow="small-change")
    _pending(engine, app, project, request, "one", "two")
    with engine.begin() as conn:  # dùng thực tế đã vượt hạn mức
        conn.execute(update(t.budget_fund).where(t.budget_fund.c.scope == "request").values(limit_tokens=150))
    url = f"/api/v1/projects/{project}/requests/{request}/budget"
    for tokens, status in ((199, 422), (2**70, 422), (200, 200)):
        response = client.post(
            url,
            json={"revision": 1, "limitTokens": tokens},
            headers=signed_in | {"Idempotency-Key": f"limit-{status}", "If-Match": etag_of(request, 1)},
        )
        assert response.status_code == status, tokens


def test_pages_exact_amount_and_other_projects(
    client, signed_in, member_project, make_project, make_request, engine, app
):
    project, hidden = member_project("project"), make_project("hidden")
    request = make_request(project, workflow="small-change")
    _pending(engine, app, project, request, "one", "two", "three")
    _pending(engine, app, hidden, make_request(hidden, workflow="small-change"), "secret")
    url = f"/api/v1/projects/{project}/reservations"
    seen, cursor = [], None
    for _ in range(3):
        params = {"status": "pending", "limit": 1} | ({"cursor": cursor} if cursor else {})
        body = client.get(url, params=params).json()
        seen += [item["id"] for item in body["items"]]
        cursor = body["nextCursor"]
    assert seen == ["three", "two", "one"] and cursor is None
    assert client.get(f"/api/v1/projects/{hidden}/reservations").status_code == 404

    def resolve(path, tokens, key):
        headers = signed_in | {"Idempotency-Key": key}
        return client.post(path, json={"actualTokens": tokens}, headers=headers)

    assert resolve(f"{url}/one/resolve", 2**70, "huge").status_code == 422
    result = resolve(f"{url}/one/resolve", 40, "exact")
    assert (result.json()["value"]["spent"], result.json()["value"]["released"]) == (40, 60)
    assert resolve(f"{url}/secret/resolve", 1, "foreign").status_code == 404
    assert resolve(f"/api/v1/projects/{hidden}/reservations/secret/resolve", 1, "hid").status_code == 404
    with engine.connect() as conn:
        assert_invariant(conn)


def test_budget_rejects_changed_agent_pin(client, signed_in, member_project, make_request, monkeypatch, app):
    from types import SimpleNamespace

    from aegisflow.context import agent_pins

    project = member_project("pin race")
    request = make_request(project, workflow="small-change")
    monkeypatch.setattr(
        agent_pins, "for_request", lambda *args: SimpleNamespace(version="old", registry=app.state.registry)
    )
    response = client.post(
        f"/api/v1/projects/{project}/requests/{request}/budget",
        json={"revision": 1, "limitTokens": 900000},
        headers=signed_in | {"Idempotency-Key": "pin-race", "If-Match": etag_of(request, 1)},
    )
    assert response.status_code == 409
    assert response.json()["code"] == "agent_version_changed"
