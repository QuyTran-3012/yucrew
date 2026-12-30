import pytest

from aegisflow.db.engine import etag_of
from tests.api.test_requests import versioned as versioned
from tests.context.test_agent_versions import product as product


def test_empty_follow_ups(client, signed_in, member_project, make_request):
    project = member_project("alpha")
    source = make_request(project)
    response = client.get(f"/api/v1/projects/{project}/requests/{source}/follow-ups", headers=signed_in)
    assert response.status_code == 200
    assert response.json() == {"items": []}


def test_create_follow_up(client, signed_in, member_project, seed_gate, add_artifact, engine):
    from sqlalchemy import select

    from aegisflow.contracts.artifacts import FollowUp
    from aegisflow.db import tables
    from aegisflow.quality.review import follow_up_key

    project = member_project("alpha")
    gate = seed_gate(project)
    item = {"title": "Improve coverage", "why": "Add tests"}
    artifact = add_artifact(gate, "review", {"verdict": "approve", "must_fix": [], "follow_up": [item, item]})
    url = f"/api/v1/projects/{project}/requests/{gate.request_id}/follow-ups"
    listing = client.get(url, headers=signed_in)
    assert listing.status_code == 200
    assert len(listing.json()["items"]) == 1
    assert listing.json()["items"][0]["reviewArtifactId"] == artifact
    key = follow_up_key(FollowUp(**item))
    headers = signed_in | {"If-Match": etag_of(gate.request_id, 1), "Idempotency-Key": "first"}
    first = client.post(f"{url}/{key}", headers=headers)
    assert first.status_code == 201
    again = client.post(f"{url}/{key}", headers=headers | {"Idempotency-Key": "second"})
    assert again.status_code == 200
    assert first.json()["value"] == again.json()["value"]
    with engine.connect() as conn:
        created = conn.execute(
            select(tables.request).where(tables.request.c.id == first.json()["value"]["id"])
        ).one()
        assert created.draft and created.status == "planning"
        assert "REQ-001" in created.description
        assert not conn.execute(
            select(tables.outbox).where(tables.outbox.c.payload["request_id"].astext == created.id)
        ).first()
        assert not conn.execute(
            select(tables.stage_run).where(tables.stage_run.c.request_id == created.id)
        ).first()
    assert client.get(url, headers=signed_in).json()["items"][0]["created"]["id"] == created.id


def test_stale_unknown_and_other_project(client, signed_in, member_project, seed_gate, add_artifact):
    from aegisflow.contracts.artifacts import FollowUp
    from aegisflow.quality.review import follow_up_key

    project = member_project("alpha")
    other = member_project("beta")
    gate = seed_gate(project, head_sha="a" * 40)
    item = {"title": "Old remark", "why": "Old reason"}
    add_artifact(
        gate, "review", {"verdict": "approve", "must_fix": [], "follow_up": [item]}, head_sha="b" * 40
    )
    key = follow_up_key(FollowUp(**item))
    url = f"/api/v1/projects/{project}/requests/{gate.request_id}/follow-ups"
    headers = signed_in | {"If-Match": etag_of(gate.request_id, 1), "Idempotency-Key": "unknown"}
    assert client.get(url, headers=signed_in).json() == {"items": []}
    assert client.post(f"{url}/{key}", headers=headers).status_code == 404
    assert (
        client.post(f"{url}/{key}", headers=headers | {"If-Match": etag_of(gate.request_id, 2)}).status_code
        == 412
    )
    wrong = f"/api/v1/projects/{other}/requests/{gate.request_id}/follow-ups"
    assert client.get(wrong, headers=signed_in).status_code == 404
    assert client.post(f"{wrong}/{key}", headers=headers | {"Idempotency-Key": "other"}).status_code == 404


def _seed(project, seed_gate, add_artifact, title="Remark", why="Reason"):
    from aegisflow.contracts.artifacts import FollowUp
    from aegisflow.quality.review import follow_up_key

    gate = seed_gate(project)
    item = {"title": title, "why": why}
    add_artifact(gate, "review", {"verdict": "approve", "must_fix": [], "follow_up": [item]})
    url = f"/api/v1/projects/{project}/requests/{gate.request_id}/follow-ups"
    return gate, url, follow_up_key(FollowUp(**item))


def _count(engine, project):
    from sqlalchemy import func, select

    from aegisflow.db import tables as t

    with engine.connect() as conn:
        return conn.scalar(
            select(func.count()).select_from(t.request).where(t.request.c.project_id == project)
        )


def test_two_connections_create_one(client, signed_in, member_project, seed_gate, add_artifact, engine):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Barrier

    project = member_project("alpha")
    gate, url, key = _seed(project, seed_gate, add_artifact)
    barrier = Barrier(2, timeout=10)

    def post(name):
        barrier.wait()
        headers = signed_in | {"If-Match": etag_of(gate.request_id, 1), "Idempotency-Key": name}
        return client.post(f"{url}/{key}", headers=headers)

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(post, ("one", "two")))
    assert sorted(r.status_code for r in results) == [200, 201]
    assert results[0].json()["value"] == results[1].json()["value"]
    assert _count(engine, project) == 2


def test_cancelled_result_stays_and_source_is_unchanged(
    client, signed_in, member_project, seed_gate, add_artifact, engine
):
    from sqlalchemy import select, update

    from aegisflow.db import tables as t

    project = member_project("alpha")
    gate, url, key = _seed(project, seed_gate, add_artifact)
    source = select(t.request).where(t.request.c.id == gate.request_id)
    with engine.connect() as conn:
        before = conn.execute(source).one()
    headers = signed_in | {"If-Match": etag_of(gate.request_id, 1)}
    first = client.post(f"{url}/{key}", headers=headers | {"Idempotency-Key": "one"}).json()["value"]
    with engine.begin() as conn:
        assert conn.execute(source).one() == before
        conn.execute(update(t.request).where(t.request.c.id == first["id"]).values(status="cancelled"))
    again = client.post(f"{url}/{key}", headers=headers | {"Idempotency-Key": "two"}).json()["value"]
    assert again == first | {"status": "cancelled"}
    assert _count(engine, project) == 2


def test_long_text_is_cut_and_keeps_the_source(
    client, signed_in, member_project, seed_gate, add_artifact, engine
):
    from sqlalchemy import select

    from aegisflow.api.requests import MAX_DESCRIPTION, MAX_TITLE
    from aegisflow.db import tables as t

    project = member_project("alpha")
    gate, url, key = _seed(project, seed_gate, add_artifact, "<b>" + "t" * 400, "w" * 12_000)
    headers = signed_in | {"If-Match": etag_of(gate.request_id, 1), "Idempotency-Key": "long"}
    made = client.post(f"{url}/{key}", headers=headers)
    assert made.status_code == 201
    with engine.connect() as conn:
        source = conn.scalar(select(t.request.c.key).where(t.request.c.id == gate.request_id))
        row = conn.execute(select(t.request).where(t.request.c.id == made.json()["value"]["id"])).one()
    assert len(row.title) == MAX_TITLE and row.title.startswith("<b>")
    assert len(row.description) == MAX_DESCRIPTION
    assert row.description.endswith(f"\nSource request: {source}")


def test_member_cannot_create(client, signed_in, member_project, seed_gate, add_artifact, engine, app):
    import uuid

    from sqlalchemy import insert

    from aegisflow.api.security import require_actor
    from aegisflow.api.sessions import Actor
    from aegisflow.db import tables as t

    project = member_project("alpha")
    gate, url, key = _seed(project, seed_gate, add_artifact)
    member = uuid.uuid4().hex
    with engine.begin() as conn:
        conn.execute(insert(t.actor).values(id=member, kind="manager", name="Manager"))
        conn.execute(insert(t.project_member).values(project_id=project, actor_id=member))
    app.dependency_overrides[require_actor] = lambda: Actor(id=member, kind="manager")
    headers = signed_in | {"If-Match": etag_of(gate.request_id, 1), "Idempotency-Key": "member"}
    try:
        assert client.post(f"{url}/{key}", headers=headers).status_code == 403
    finally:
        app.dependency_overrides.clear()
    assert _count(engine, project) == 1


def test_follow_up_of_a_scaffold_is_an_ordinary_change(
    client, signed_in, member_project, seed_gate, add_artifact, engine
):
    from sqlalchemy import select

    from aegisflow.contracts.artifacts import FollowUp
    from aegisflow.db import tables
    from aegisflow.quality.review import follow_up_key

    project = member_project("alpha")
    gate = seed_gate(project, workflow="scaffold")
    item = {"title": "Improve coverage", "why": "Add tests"}
    add_artifact(gate, "review", {"verdict": "approve", "must_fix": [], "follow_up": [item]})
    response = client.post(
        f"/api/v1/projects/{project}/requests/{gate.request_id}/follow-ups/{follow_up_key(FollowUp(**item))}",
        headers=signed_in | {"If-Match": etag_of(gate.request_id, 1), "Idempotency-Key": "first"},
    )
    assert response.status_code == 201
    with engine.connect() as conn:
        created = response.json()["value"]["id"]
        assert (
            conn.scalar(select(tables.request.c.workflow).where(tables.request.c.id == created))
            == "small-change"
        )


def test_follow_up_pins_active_edited_rules(
    client, signed_in, member_project, seed_gate, add_artifact, engine, versioned
):
    from sqlalchemy import select

    from aegisflow.context import agent_versions as av
    from aegisflow.db import tables as t
    from tests.context.test_agent_versions import row

    project = member_project("versioned")
    gate, url, key = _seed(project, seed_gate, add_artifact)
    response = client.post(
        f"{url}/{key}",
        headers=signed_in
        | {
            "If-Match": etag_of(gate.request_id, 1),
            "Idempotency-Key": "versioned",
        },
    )
    assert response.status_code == 201
    _, edited = versioned
    with engine.connect() as conn:
        created = conn.execute(
            select(t.request).where(t.request.c.id == response.json()["value"]["id"])
        ).one()
    assert created.draft and created.agent_version == edited.version
    rules = av.load(row(edited)).registry.route_rules
    assert rules is not None
    assert created.route_rules == rules.model_dump(mode="json")


@pytest.mark.parametrize("failure", ["moved", "corrupt"])
def test_follow_up_version_failure_rolls_back(
    client, signed_in, member_project, seed_gate, add_artifact, engine, versioned, monkeypatch, failure
):
    from sqlalchemy import insert, select, text

    from aegisflow.context import agent_pins
    from aegisflow.db import tables as t

    project = member_project("conflict")
    gate, url, key = _seed(project, seed_gate, add_artifact)
    bundle, edited = versioned
    original = agent_pins.prepare

    def move(*args):
        loaded = original(*args)
        with engine.begin() as conn:
            conn.execute(
                insert(t.evaluation_version).values(
                    scope="global",
                    revision=2,
                    subject_version=bundle.version,
                    subject={},
                    action="rollback",
                    profile="linux",
                    reason="test",
                    command_key="2",
                    actor_id=conn.scalar(select(t.actor.c.id)),
                )
            )
        return loaded

    if failure == "moved":
        monkeypatch.setattr(agent_pins, "prepare", move)
    else:
        with engine.begin() as conn:
            conn.execute(text("ALTER TABLE agent_snapshot DISABLE TRIGGER USER"))
            conn.execute(
                t.agent_snapshot.update()
                .where(t.agent_snapshot.c.version == edited.version)
                .values(content={})
            )
            conn.execute(text("ALTER TABLE agent_snapshot ENABLE TRIGGER USER"))
    response = client.post(
        f"{url}/{key}",
        headers=signed_in
        | {
            "If-Match": etag_of(gate.request_id, 1),
            "Idempotency-Key": "conflict",
        },
    )
    assert response.status_code == 409
    assert response.json()["code"] == ("agent_version_changed" if failure == "moved" else "snapshot_corrupt")
    assert _count(engine, project) == 1
