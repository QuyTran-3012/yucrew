from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime
from threading import Barrier

from sqlalchemy import func, select, update

from aegisflow.db import tables as t
from aegisflow.db.engine import etag_of


def test_project_budget_policy_round_trip(client, signed_in, member_project, engine):
    project = member_project("policy")
    url = f"/api/v1/projects/{project}/budget-policy"
    current = client.get(url)
    assert current.status_code == 200
    data = current.json()
    assert data["revision"] == 0
    assert data["dayTokensSource"] == data["alertPercentSource"] == "settings"
    assert current.headers["etag"] == etag_of(f"budget-policy:project:{project}", 0)

    headers = signed_in | {"Idempotency-Key": "policy-one", "If-Match": current.headers["etag"]}
    body = {"dayTokens": 12345, "alertPercent": 75, "reason": "daily cap", "revision": 0}
    changed = client.post(url, json=body, headers=headers)
    assert changed.status_code == 200
    assert client.post(url, json=body, headers=headers).json() == changed.json()
    after = client.get(url)
    assert after.headers["etag"] == etag_of(f"budget-policy:project:{project}", 1)
    assert after.json()["dayTokens"] == 12345
    assert after.json()["dayTokensSource"] == after.json()["alertPercentSource"] == "row"
    assert after.json()["history"][0]["reason"] == "daily cap"
    assert client.post(url, json=body, headers=headers | {"Idempotency-Key": "policy-two"}).status_code == 412

    with engine.connect() as conn:
        assert (
            conn.scalar(
                select(func.count())
                .select_from(t.budget_policy)
                .where(t.budget_policy.c.project_id == project)
            )
            == 1
        )
        assert (
            conn.scalar(
                select(func.count())
                .select_from(t.idempotency_record)
                .where(t.idempotency_record.c.project_id == project)
            )
            == 1
        )


def test_global_budget_policy_idempotency(client, signed_in, engine, member_project):
    url = "/api/v1/budget-policy"
    current = client.get(url)
    assert current.status_code == 200
    headers = signed_in | {"Idempotency-Key": "global-one", "If-Match": current.headers["etag"]}
    body = {"dayTokens": 54321, "alertPercent": 80, "reason": "global cap", "revision": 0}
    project_id = member_project("global-etag")
    project_etag = client.get(f"/api/v1/projects/{project_id}/budget-policy").headers["etag"]
    wrong_scope = client.post(
        url,
        json=body,
        headers=signed_in | {"Idempotency-Key": "global-project-etag", "If-Match": project_etag},
    )
    assert wrong_scope.status_code == 412
    first = client.post(url, json=body, headers=headers)
    assert first.status_code == 200
    assert client.post(url, json=body, headers=headers).json() == first.json()
    assert client.post(url, json=body | {"dayTokens": 54322}, headers=headers).status_code == 409
    assert client.get(url).json()["history"][0]["reason"] == "global cap"
    with engine.connect() as conn:
        assert (
            conn.scalar(
                select(func.count())
                .select_from(t.budget_policy)
                .where(t.budget_policy.c.project_id.is_(None))
            )
            == 1
        )
        details = (
            conn.execute(select(t.audit_log.c.detail).where(t.audit_log.c.action == "budget.policy_changed"))
            .scalars()
            .all()
        )
        assert all("global cap" not in str(detail) for detail in details)


def test_budget_policy_preconditions_and_missing_project(client, signed_in):
    url = "/api/v1/projects/missing-project/budget-policy"
    body = {"dayTokens": 10, "alertPercent": 80, "reason": "cap", "revision": 0}
    assert client.get(url).status_code == 404
    assert client.post(url, json=body, headers=signed_in | {"Idempotency-Key": "missing"}).status_code == 404


def test_budget_policy_requires_matching_etag_and_strict_values(client, signed_in, member_project):
    project = member_project("preconditions")
    url = f"/api/v1/projects/{project}/budget-policy"
    body = {"dayTokens": 10, "alertPercent": 80, "reason": "cap", "revision": 0}
    key = signed_in | {"Idempotency-Key": "policy-precondition"}
    assert client.post(url, json=body, headers=key).status_code == 428
    stale = client.post(url, json=body, headers=key | {"If-Match": etag_of("wrong-scope", 0)})
    assert stale.status_code == 412
    assert stale.json()["current_revision"] == 0
    for invalid in (
        body | {"dayTokens": True},
        body | {"alertPercent": 101},
        body | {"reason": "   "},
        body | {"revision": -1},
    ):
        assert (
            client.post(
                url, json=invalid, headers=key | {"If-Match": etag_of(f"budget-policy:project:{project}", 0)}
            ).status_code
            == 422
        )


def test_two_tabs_only_one_revision_wins(client, signed_in, member_project, engine):
    project = member_project("race-policy")
    url = f"/api/v1/projects/{project}/budget-policy"
    etag = client.get(url).headers["etag"]
    barrier = Barrier(2, timeout=10)

    def post(number):
        barrier.wait()
        return client.post(
            url,
            json={"dayTokens": 1000 + number, "alertPercent": 80, "reason": "race", "revision": 0},
            headers=signed_in | {"Idempotency-Key": f"race-policy-{number}", "If-Match": etag},
        ).status_code

    with ThreadPoolExecutor(max_workers=2) as pool:
        assert sorted(pool.map(post, (1, 2))) == [200, 412]
    with engine.connect() as conn:
        assert (
            conn.scalar(
                select(func.count())
                .select_from(t.budget_policy)
                .where(t.budget_policy.c.project_id == project)
            )
            == 1
        )


def test_lower_limit_keeps_funds_and_reason_is_history_only(client, signed_in, member_project, app, engine):
    from aegisflow.usage.funds import day_fund, lock_rows
    from aegisflow.usage.policy import day_of

    project = member_project("lower-policy")
    today = day_of(app.state.budget_policy, datetime.now(UTC))
    with engine.begin() as conn:
        fund = lock_rows(conn, (day_fund(project, today, app.state.budget_policy),), create=True)[0]
        conn.execute(
            update(t.budget_fund).where(t.budget_fund.c.id == fund.id).values(spent_tokens=70, held_tokens=20)
        )
    url = f"/api/v1/projects/{project}/budget-policy"
    current = client.get(url)
    response = client.post(
        url,
        json={"dayTokens": 10, "alertPercent": 50, "reason": "lower cap", "revision": 0},
        headers=signed_in | {"Idempotency-Key": "lower-policy", "If-Match": current.headers["etag"]},
    )
    assert response.status_code == 200
    view = client.get(url).json()
    assert (view["spent"], view["held"], view["dayTokens"]) == (70, 20, 10)
    assert view["history"][0]["reason"] == "lower cap"
    with engine.connect() as conn:
        event_data = (
            conn.execute(select(t.event.c.payload).where(t.event.c.project_id == project)).scalars().all()
        )
        assert all("lower cap" not in str(data) for data in event_data)
        assert (
            conn.scalar(
                select(func.count()).select_from(t.audit_log).where(t.audit_log.c.project_id == project)
            )
            == 0
        )


def test_policy_history_pages_without_repeats(client, signed_in, member_project):
    project = member_project("page-policy")
    url = f"/api/v1/projects/{project}/budget-policy"
    for revision in range(3):
        current = client.get(url)
        result = client.post(
            url,
            json={
                "dayTokens": 100 + revision,
                "alertPercent": 80,
                "reason": f"revision {revision}",
                "revision": revision,
            },
            headers=signed_in
            | {"Idempotency-Key": f"page-policy-{revision}", "If-Match": current.headers["etag"]},
        )
        assert result.status_code == 200
    first = client.get(url, params={"limit": 2}).json()
    second = client.get(url, params={"limit": 2, "cursor": first["nextCursor"]}).json()
    revisions = [item["revision"] for item in first["history"] + second["history"]]
    assert revisions == [3, 2, 1]


def test_project_alert_source_inherits_global_row(client, signed_in, member_project):
    project = member_project("inherited-policy")
    url = "/api/v1/budget-policy"
    current = client.get(url)
    changed = client.post(
        url,
        json={"dayTokens": 50000, "alertPercent": 60, "reason": "global alert", "revision": 0},
        headers=signed_in | {"Idempotency-Key": "inherited-global", "If-Match": current.headers["etag"]},
    )
    assert changed.status_code == 200
    policy = client.get(f"/api/v1/projects/{project}/budget-policy").json()
    assert policy["dayTokensSource"] == "settings"
    assert policy["alertPercentSource"] == "row"
    assert policy["alertPercent"] == 60


def test_global_same_key_race_writes_one_row(client, signed_in, engine):
    url = "/api/v1/budget-policy"
    etag = client.get(url).headers["etag"]
    barrier = Barrier(2, timeout=10)
    body = {"dayTokens": 34567, "alertPercent": 65, "reason": "global race", "revision": 0}

    def post(_):
        barrier.wait()
        return client.post(
            url,
            json=body,
            headers=signed_in | {"Idempotency-Key": "global-race", "If-Match": etag},
        )

    with ThreadPoolExecutor(max_workers=2) as pool:
        first, second = pool.map(post, (1, 2))
    assert first.status_code == second.status_code == 200
    assert first.json() == second.json()
    with engine.connect() as conn:
        assert (
            conn.scalar(
                select(func.count())
                .select_from(t.budget_policy)
                .where(t.budget_policy.c.project_id.is_(None), t.budget_policy.c.command_key == "global-race")
            )
            == 1
        )


def test_member_gets_same_404_for_every_policy_route(client, signed_in, owner, member_project, app):
    from aegisflow.api.security import require_actor
    from aegisflow.api.sessions import Actor

    project = member_project("member-policy")
    app.dependency_overrides[require_actor] = lambda: Actor(id=owner, kind="manager")
    headers = signed_in | {
        "Idempotency-Key": "member-policy",
        "If-Match": etag_of(f"budget-policy:project:{project}", 0),
    }
    body = {"dayTokens": 10, "alertPercent": 80, "reason": "cap", "revision": 0}
    project_get = client.get(f"/api/v1/projects/{project}/budget-policy")
    missing_get = client.get("/api/v1/projects/no-such-project/budget-policy")
    responses = (
        project_get,
        client.post(f"/api/v1/projects/{project}/budget-policy", json=body, headers=headers),
        client.get("/api/v1/budget-policy"),
        client.post("/api/v1/budget-policy", json=body, headers=headers),
    )
    assert all(response.status_code == 404 for response in responses)
    assert {key: project_get.json()[key] for key in ("code", "message")} == {
        key: missing_get.json()[key] for key in ("code", "message")
    }
