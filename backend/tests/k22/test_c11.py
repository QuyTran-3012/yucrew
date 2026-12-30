from pathlib import Path

import pytest

from aegisflow.context import agent_versions
from tests.api import conftest as api_fixtures

app = api_fixtures.app
cheap_setup = api_fixtures.cheap_setup
client = api_fixtures.client
clock = api_fixtures.clock
database_url = api_fixtures.database_url
db = api_fixtures.db
engine = api_fixtures.engine
owner = api_fixtures.owner
password = api_fixtures.password
settings = api_fixtures.settings
signed_in = api_fixtures.signed_in


@pytest.fixture
def registry(app, engine, settings):
    bundle = agent_versions.installed_bundle(Path(__file__).resolve().parents[3], settings)
    with engine.begin() as conn:
        agent_versions.save(conn, bundle, "installed", bundle.version)
    app.state.agent_bundle = bundle
    return next(
        key for key, stage in app.state.registry.stages.items() if stage.kind == "llm" and key != "plan"
    )


def test_library_conflicts_and_missing_check(client, signed_in, registry):
    body = {"stageId": "plan", "changes": {"library": {"global": {"library_digest": "a" * 64}}}}
    headers = signed_in | {"Idempotency-Key": "library-create"}
    created = client.post("/api/v1/agent-drafts", json=body, headers=headers)
    assert created.status_code == 200
    assert client.post("/api/v1/agent-drafts", json=body, headers=headers).json() == created.json()
    url = "/api/v1/agent-drafts/" + created.json()["value"]["id"]
    view = client.get(url)
    assert view.status_code == 200
    assert view.json()["diff"]["library"]["global"]["new"]["version"] is None
    other = client.post(
        "/api/v1/agent-drafts",
        json={"stageId": registry, "changes": {}},
        headers=signed_in | {"Idempotency-Key": "other"},
    )
    assert other.status_code == 409
    checked = client.post(
        url + "/check",
        json={"revision": 1},
        headers=signed_in | {"Idempotency-Key": "check", "If-Match": view.headers["etag"]},
    )
    assert checked.status_code == 200
    result = client.get(url).json()["checkResult"]
    assert (
        next(item for item in result["checks"] if item["code"] == "library_available")["errorCode"]
        == "missing"
    )


@pytest.fixture
def release(engine, owner):
    from sqlalchemy import func, insert

    from aegisflow.db import tables as t
    from aegisflow.library.loader import read_library

    snapshot = read_library(Path(__file__).resolve().parents[3] / "library")
    with engine.begin() as conn:
        conn.execute(
            insert(t.library_release).values(
                digest=snapshot.digest,
                version="r1",
                content={"files": dict(snapshot.files)},
                state="approved",
                revision=1,
                created_by=owner,
                approved_by=owner,
                approved_at=func.now(),
                receipt_digest="b" * 64,
            )
        )
    return snapshot.digest


def test_library_lifecycle(client, signed_in, registry, release):
    body = {"stageId": "plan", "changes": {"library": {"global": {"library_digest": release}}}}
    created = client.post(
        "/api/v1/agent-drafts", json=body, headers=signed_in | {"Idempotency-Key": "create"}
    )
    assert created.status_code == 200
    url = "/api/v1/agent-drafts/" + created.json()["value"]["id"]
    view = client.get(url)
    assert view.json()["diff"]["library"]["global"]["old"] is None
    assert view.json()["diff"]["library"]["global"]["new"]["version"] == "r1"
    from aegisflow.library.registry import default_policy

    assert view.json()["diff"]["library"]["global"]["new"]["stages"] == [
        stage.model_dump(mode="json") for stage in default_policy(release).stages
    ]
    assert client.get("/api/v1/agent-drafts").json()["items"][0] == view.json()
    headers = signed_in | {"Idempotency-Key": "check", "If-Match": view.headers["etag"]}
    assert client.post(url + "/check", json={"revision": 1}, headers=headers).status_code == 200
    assert client.post(url + "/check", json={"revision": 1}, headers=headers).status_code == 200
    checked = client.get(url)
    assert checked.json()["checkResult"]["passed"] is True
    assert (
        client.post(
            url,
            json={"revision": 1, "changes": body["changes"]},
            headers=signed_in | {"Idempotency-Key": "stale", "If-Match": view.headers["etag"]},
        ).status_code
        == 412
    )
    assert (
        client.post(
            url,
            json={"revision": checked.json()["revision"], "changes": body["changes"]},
            headers=signed_in | {"Idempotency-Key": "edit", "If-Match": checked.headers["etag"]},
        ).status_code
        == 200
    )
    edited = client.get(url)
    assert (
        client.post(
            url + "/rebase",
            json={"revision": edited.json()["revision"]},
            headers=signed_in | {"Idempotency-Key": "rebase", "If-Match": edited.headers["etag"]},
        ).status_code
        == 200
    )
    rebased = client.get(url)
    assert (
        client.post(
            url + "/discard",
            json={"revision": rebased.json()["revision"]},
            headers=signed_in | {"Idempotency-Key": "discard", "If-Match": rebased.headers["etag"]},
        ).status_code
        == 200
    )


def test_other_draft_conflicts_and_mixed_changes_rejected(client, signed_in, registry, release):
    library = {"library": {"global": {"library_digest": release}}}
    bad = {**library, "prompts": {"plan": "A prompt"}}
    assert (
        client.post(
            "/api/v1/agent-drafts",
            json={"stageId": "plan", "changes": bad},
            headers=signed_in | {"Idempotency-Key": "mixed"},
        ).status_code
        == 422
    )
    assert (
        client.post(
            "/api/v1/agent-drafts",
            json={"stageId": registry, "changes": {}},
            headers=signed_in | {"Idempotency-Key": "other"},
        ).status_code
        == 200
    )
    result = client.post(
        "/api/v1/agent-drafts",
        json={"stageId": "plan", "changes": library},
        headers=signed_in | {"Idempotency-Key": "library"},
    )
    assert result.status_code == 409


def test_release_changes_after_candidate_before_lock(
    client, signed_in, registry, release, engine, monkeypatch
):
    from sqlalchemy import update

    from aegisflow.db import tables as t
    from aegisflow.library import registry as lib

    body = {"stageId": "plan", "changes": {"library": {"global": {"library_digest": release}}}}
    created = client.post(
        "/api/v1/agent-drafts", json=body, headers=signed_in | {"Idempotency-Key": "create"}
    )
    url = "/api/v1/agent-drafts/" + created.json()["value"]["id"]
    view = client.get(url)
    original = lib.candidate

    def changed(conn, change):
        result = original(conn, change)
        with engine.begin() as other:
            other.execute(
                update(t.library_release).where(t.library_release.c.digest == release).values(revision=2)
            )
        return result

    monkeypatch.setattr(lib, "candidate", changed)
    assert (
        client.post(
            url + "/check",
            json={"revision": 1},
            headers=signed_in | {"Idempotency-Key": "check", "If-Match": view.headers["etag"]},
        ).status_code
        == 200
    )
    result = client.get(url).json()["checkResult"]
    assert result["passed"] is False
    assert (
        next(item for item in result["checks"] if item["code"] == "library_available")["errorCode"] == "stale"
    )


@pytest.mark.parametrize(
    ("overrides", "code"),
    [
        ({"cases_stacks": ["nonexistent"]}, "unknown_stack"),
        ({"cases_stacks": ["nestjs"]}, "cases_not_proven"),
        ({"stages": [{"stage_id": "nonexistent"}]}, "invalid"),
    ],
)
def test_check_reports_library_refusals(client, signed_in, registry, release, overrides, code):
    change = {"library_digest": release, **overrides}
    body = {"stageId": "plan", "changes": {"library": {"global": change}}}
    created = client.post(
        "/api/v1/agent-drafts", json=body, headers=signed_in | {"Idempotency-Key": "create"}
    )
    url = "/api/v1/agent-drafts/" + created.json()["value"]["id"]
    view = client.get(url)
    result = client.post(
        url + "/check",
        json={"revision": 1},
        headers=signed_in | {"Idempotency-Key": "check", "If-Match": view.headers["etag"]},
    )
    assert result.status_code == 200
    checks = client.get(url).json()["checkResult"]["checks"]
    assert next(item for item in checks if item["code"] == "library_available")["errorCode"] == code


def test_revocation_after_candidate_before_lock(
    client, signed_in, registry, release, engine, owner, monkeypatch
):
    from sqlalchemy import insert

    from aegisflow.db import tables as t
    from aegisflow.library import registry as lib

    source = "f" * 64
    with engine.begin() as conn:
        conn.execute(
            insert(t.library_item).values(
                release_digest=release,
                item_id="test-rule",
                item_digest="d" * 64,
                kind="rule",
                source_digests=[source],
                parent_digests=[],
            )
        )
    body = {"stageId": "plan", "changes": {"library": {"global": {"library_digest": release}}}}
    created = client.post(
        "/api/v1/agent-drafts", json=body, headers=signed_in | {"Idempotency-Key": "create"}
    )
    url = "/api/v1/agent-drafts/" + created.json()["value"]["id"]
    view = client.get(url)
    original = lib.candidate

    def revoke(conn, change):
        result = original(conn, change)
        with engine.begin() as other:
            other.execute(
                insert(t.library_revocation).values(
                    source_digest=source, reason="rights", revision=1, actor_id=owner
                )
            )
        return result

    monkeypatch.setattr(lib, "candidate", revoke)
    response = client.post(
        url + "/check",
        json={"revision": 1},
        headers=signed_in | {"Idempotency-Key": "check", "If-Match": view.headers["etag"]},
    )
    assert response.status_code == 200
    checked = client.get(url).json()
    assert checked["state"] == "open" and checked["checkResult"]["passed"] is False
    assert (
        next(item for item in checked["checkResult"]["checks"] if item["code"] == "library_available")[
            "errorCode"
        ]
        == "library_revoked"
    )
    with engine.connect() as conn:
        from sqlalchemy import func, select

        assert conn.scalar(select(func.count()).select_from(t.agent_snapshot)) == 1


def test_list_statement_count_is_constant(client, signed_in, registry, release, engine, owner, app):
    from sqlalchemy import event, insert

    from aegisflow.db import tables as t

    data = {"stageId": "plan", "data": {"library": {"global": {"library_digest": release}}}}
    with engine.begin() as conn:
        conn.execute(
            insert(t.agent_draft),
            [
                {
                    "id": f"draft-{index}",
                    "base_version": app.state.agent_bundle.version,
                    "changes": data,
                    "state": "discarded",
                    "author_id": owner,
                }
                for index in range(50)
            ],
        )
    statements = []

    def count(conn, cursor, statement, parameters, context, executemany):
        statements.append(statement)

    event.listen(engine, "before_cursor_execute", count)
    try:
        small = client.get("/api/v1/agent-drafts", params={"limit": 1})
        small_count = len(statements)
        statements.clear()
        large = client.get("/api/v1/agent-drafts", params={"limit": 50})
        large_count = len(statements)
    finally:
        event.remove(engine, "before_cursor_execute", count)
    assert small.status_code == large.status_code == 200
    assert len(large.json()["items"]) == 50
    assert small_count == large_count


def test_library_draft_hidden_from_non_owner(client, signed_in, registry, release, app, owner):
    from aegisflow.api.security import require_actor
    from aegisflow.api.sessions import Actor

    body = {"stageId": "plan", "changes": {"library": {"global": {"library_digest": release}}}}
    created = client.post(
        "/api/v1/agent-drafts", json=body, headers=signed_in | {"Idempotency-Key": "create"}
    )
    url = "/api/v1/agent-drafts/" + created.json()["value"]["id"]
    app.dependency_overrides[require_actor] = lambda: Actor(id=owner, kind="manager")
    try:
        assert client.get(url).status_code == 404
        assert client.get("/api/v1/agent-drafts").status_code == 404
    finally:
        app.dependency_overrides.pop(require_actor, None)


def test_old_draft_without_library_has_identical_view(client, signed_in, registry, engine):
    from sqlalchemy import select, update

    from aegisflow.db import tables as t

    created = client.post(
        "/api/v1/agent-drafts",
        json={"stageId": registry, "changes": {}},
        headers=signed_in | {"Idempotency-Key": "old"},
    )
    identifier = created.json()["value"]["id"]
    url = "/api/v1/agent-drafts/" + identifier
    before = client.get(url).content
    with engine.begin() as conn:
        stored = conn.scalar(select(t.agent_draft.c.changes).where(t.agent_draft.c.id == identifier))
        stored["data"]["library"] = {}
        conn.execute(update(t.agent_draft).where(t.agent_draft.c.id == identifier).values(changes=stored))
    assert client.get(url).content == before


def test_edit_into_library_conflicts_with_other_draft(client, signed_in, registry, release):
    url = ""
    for stage in ("plan", registry):
        response = client.post(
            "/api/v1/agent-drafts",
            json={"stageId": stage, "changes": {}},
            headers=signed_in | {"Idempotency-Key": "create-" + stage},
        )
        assert response.status_code == 200
        if stage == "plan":
            url = "/api/v1/agent-drafts/" + response.json()["value"]["id"]
    view = client.get(url)
    change = {"library": {"global": {"library_digest": release}}}
    response = client.post(
        url,
        json={"revision": 1, "changes": change},
        headers=signed_in | {"Idempotency-Key": "edit", "If-Match": view.headers["etag"]},
    )
    assert response.status_code == 409 and response.json()["code"] == "draft_exists"


def test_unapproved_release_can_be_drafted_but_not_checked(client, signed_in, registry, engine, owner):
    from sqlalchemy import insert

    from aegisflow.db import tables as t

    digest = "e" * 64
    with engine.begin() as conn:
        conn.execute(
            insert(t.library_release).values(
                digest=digest,
                version="r2",
                content={"files": {}},
                state="draft",
                revision=1,
                created_by=owner,
            )
        )
    body = {"stageId": "plan", "changes": {"library": {"global": {"library_digest": digest}}}}
    created = client.post(
        "/api/v1/agent-drafts", json=body, headers=signed_in | {"Idempotency-Key": "create"}
    )
    assert created.status_code == 200
    url = "/api/v1/agent-drafts/" + created.json()["value"]["id"]
    view = client.get(url)
    response = client.post(
        url + "/check",
        json={"revision": 1},
        headers=signed_in | {"Idempotency-Key": "check", "If-Match": view.headers["etag"]},
    )
    assert response.status_code == 200
    checks = client.get(url).json()["checkResult"]["checks"]
    assert next(item for item in checks if item["code"] == "library_available")["errorCode"] == "missing"


def test_unreadable_library_part_is_a_failed_check(client, signed_in, registry, engine):
    from sqlalchemy import select, update

    from aegisflow.db import tables as t

    created = client.post(
        "/api/v1/agent-drafts",
        json={"stageId": "plan", "changes": {}},
        headers=signed_in | {"Idempotency-Key": "create"},
    )
    identifier = created.json()["value"]["id"]
    url = "/api/v1/agent-drafts/" + identifier
    etag = client.get(url).headers["etag"]
    with engine.begin() as conn:
        stored = conn.scalar(select(t.agent_draft.c.changes).where(t.agent_draft.c.id == identifier))
        stored["data"]["library"] = {"global": {"library_digest": "short"}}
        conn.execute(update(t.agent_draft).where(t.agent_draft.c.id == identifier).values(changes=stored))
    response = client.post(
        url + "/check",
        json={"revision": 1},
        headers=signed_in | {"Idempotency-Key": "check", "If-Match": etag},
    )
    assert response.status_code == 200
    with engine.connect() as conn:
        result = conn.scalar(select(t.agent_draft.c.check_result).where(t.agent_draft.c.id == identifier))
    assert result["passed"] is False
    assert {"library_available": "invalid"}.items() <= {
        item["code"]: item.get("errorCode") for item in result["checks"]
    }.items()
