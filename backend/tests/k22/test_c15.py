from pathlib import Path

import pytest
from sqlalchemy import select

from aegisflow.context import agent_versions
from aegisflow.contracts.library import LibraryPolicy, LibraryScope
from aegisflow.db import tables as t
from aegisflow.db.engine import etag_of
from aegisflow.library import bindings, loader
from aegisflow.library.loader import LibraryError
from tests.api.conftest import *  # noqa: F403
from tests.api.test_bootstrap_link import finished  # noqa: F401
from tests.api.test_bootstrap_scaffold import project as scaffold_project  # noqa: F401
from tests.api.test_bootstrap_scaffold import start

ROOT = Path(__file__).resolve().parents[3]


@pytest.fixture
def serve(app, engine, settings):
    """Bản agent đang dùng, có hoặc không có thư viện."""

    def install(library: bool):
        bundle = agent_versions.installed_bundle(ROOT, settings)
        if library:
            release = loader.read_library(ROOT / "library")
            policy = LibraryPolicy(library_digest=release.digest, stages=())
            bundle = agent_versions.with_library(bundle, release.files, policy)
        with engine.begin() as conn:
            agent_versions.save(conn, bundle, "installed", bundle.version)
        app.state.agent_bundle = bundle

    return install


def _confirm(engine, project, owner):
    with engine.begin() as conn:
        return bindings.confirm(conn, project, (), stacks=(), expected_revision=0, actor_id=owner)


def _pinned(engine, project, request_id):
    with engine.connect() as conn:
        return bindings.pinned(conn, project, request_id)


def test_follow_up_takes_the_present_binding(
    client, engine, owner, signed_in, member_project, seed_gate, add_artifact, serve
):
    from aegisflow.contracts.artifacts import FollowUp
    from aegisflow.quality.review import follow_up_key

    serve(True)
    project = member_project("follow")
    gate = seed_gate(project)
    item = {"title": "Improve coverage", "why": "Add tests"}
    add_artifact(gate, "review", {"verdict": "approve", "must_fix": [], "follow_up": [item]})
    binding = _confirm(engine, project, owner)
    response = client.post(
        f"/api/v1/projects/{project}/requests/{gate.request_id}/follow-ups/{follow_up_key(FollowUp(**item))}",
        headers=signed_in | {"If-Match": etag_of(gate.request_id, 1), "Idempotency-Key": "follow"},
    )
    assert response.status_code == 201
    assert _pinned(engine, project, response.json()["value"]["id"]) == binding
    assert _pinned(engine, project, gate.request_id) is None


def test_generated_request_takes_the_present_binding(
    client,
    engine,
    owner,
    signed_in,
    scaffold_project,  # noqa: F811
    serve,
):
    serve(True)
    binding = _confirm(engine, scaffold_project, owner)
    response = start(client, signed_in, scaffold_project)
    assert response.status_code == 201
    assert _pinned(engine, scaffold_project, response.json()["value"]["requestId"]) == binding


@pytest.mark.parametrize("library,confirmed", [(False, True), (True, False)])
def test_nothing_is_pinned_without_a_library_or_a_confirmation(
    client, engine, owner, signed_in, member_project, bind_repository, serve, library, confirmed
):
    from tests.api.test_requests import create

    serve(library)
    project = member_project("plain")
    bind_repository(project)
    if confirmed:
        _confirm(engine, project, owner)
    assert create(client, signed_in, project).status_code == 201
    with engine.connect() as conn:
        row = conn.execute(select(t.request).where(t.request.c.project_id == project)).one()
    assert row.agent_version is not None and row.library_binding is None


def test_confirmation_revision_and_snapshot(engine, make_project, owner):
    project = make_project("binding")
    with engine.begin() as conn:
        assert bindings.current(conn, project) is None
        first = bindings.confirm(conn, project, (), stacks=(), expected_revision=0, actor_id=owner)
        assert first.revision == 1
        assert bindings.confirm(conn, project, (), stacks=(), expected_revision=1, actor_id=owner) == first
        with pytest.raises(LibraryError, match="stale"):
            bindings.confirm(conn, project, (), stacks=(), expected_revision=0, actor_id=owner)
        with pytest.raises(LibraryError, match="unknown_stack"):
            bindings.confirm(
                conn,
                project,
                (LibraryScope(path=".", stack_id="missing", versions={}),),
                stacks=(),
                expected_revision=1,
                actor_id=owner,
            )


def test_first_confirmation_race(engine, make_project, owner):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Barrier

    project = make_project("race")
    barrier = Barrier(2, timeout=10)

    def attempt():
        with engine.begin() as conn:
            barrier.wait()
            try:
                return bindings.confirm(
                    conn, project, (), stacks=(), expected_revision=0, actor_id=owner
                ).revision
            except LibraryError as error:
                return error.code

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(lambda _: attempt(), range(2)))
    assert sorted(map(str, results)) == ["1", "stale"]


def test_pinned_copy_and_project_isolation(engine, make_project, make_request, owner):
    from sqlalchemy import select

    from aegisflow.db import tables

    project = make_project("one")
    other = make_project("two")
    with engine.begin() as conn:
        first = bindings.confirm(conn, project, (), stacks=(), expected_revision=0, actor_id=owner)
    request_id = make_request(project, library_binding=first.model_dump(mode="json"))
    with engine.begin() as conn:
        assert bindings.pinned(conn, project, request_id) == first
        assert bindings.pinned(conn, other, request_id) is None
        assert bindings.pin(conn, project, None) is None
        assert bindings.current(conn, other) is None
        assert conn.execute(
            select(tables.audit_log).where(tables.audit_log.c.project_id == project)
        ).one().detail == {"scopes": 0, "revision": 1}


def test_create_route_pins_and_replays(
    client, app, engine, owner, signed_in, member_project, bind_repository, settings
):
    from pathlib import Path

    from sqlalchemy import select

    from aegisflow.context import agent_versions
    from aegisflow.contracts.library import LibraryPolicy
    from aegisflow.db import tables
    from aegisflow.library import loader
    from tests.api.test_requests import create

    root = Path(__file__).resolve().parents[3]
    release = loader.read_library(root / "library")
    base = agent_versions.installed_bundle(root, settings)
    bundle = agent_versions.with_library(
        base, release.files, LibraryPolicy(library_digest=release.digest, stages=())
    )
    with engine.begin() as conn:
        agent_versions.save(conn, bundle, "installed", bundle.version)
    app.state.agent_bundle = bundle
    project = member_project("route")
    bind_repository(project)
    with engine.begin() as conn:
        first = bindings.confirm(conn, project, (), stacks=(), expected_revision=0, actor_id=owner)
    response = create(client, signed_in, project, key="c15-create")
    assert response.status_code == 201
    with engine.begin() as conn:
        row = conn.execute(select(tables.request).where(tables.request.c.project_id == project)).one()
        assert bindings.pinned(conn, project, row.id) == first
    content = loader.parse(release.files, release.digest)
    stacks = tuple(item.metadata for item in content.stacks)
    scope = LibraryScope(path=".", stack_id=stacks[0].id, versions={})
    with engine.begin() as conn:
        second = bindings.confirm(conn, project, (scope,), stacks=stacks, expected_revision=1, actor_id=owner)
    assert create(client, signed_in, project, key="c15-create").json() == response.json()
    assert create(client, signed_in, project, draft=True).status_code == 201
    with engine.begin() as conn:
        rows = conn.execute(
            select(tables.request)
            .where(tables.request.c.project_id == project)
            .order_by(tables.request.c.key)
        ).all()
        assert len(rows) == 2
        assert bindings.pinned(conn, project, rows[0].id) == first
        assert bindings.pinned(conn, project, rows[1].id) == second
        draft_id = rows[1].id
    from tests.api.test_controls import command

    assert (
        command(
            client, signed_in, f"/api/v1/projects/{project}/requests/{draft_id}/resume", draft_id, 1
        ).status_code
        == 200
    )
    with engine.begin() as conn:
        assert bindings.pinned(conn, project, draft_id) == second

    from concurrent.futures import ThreadPoolExecutor
    from threading import Barrier

    barrier = Barrier(2, timeout=10)

    def create_racing():
        barrier.wait()
        return create(client, signed_in, project, key="c15-race").status_code

    def confirm_racing():
        with engine.begin() as conn:
            barrier.wait()
            return bindings.confirm(conn, project, (), stacks=stacks, expected_revision=2, actor_id=owner)

    with ThreadPoolExecutor(max_workers=2) as pool:
        creating = pool.submit(create_racing)
        confirming = pool.submit(confirm_racing)
        assert creating.result(timeout=20) == 201
        third = confirming.result(timeout=20)
    with engine.begin() as conn:
        latest = conn.execute(
            select(tables.request)
            .where(tables.request.c.project_id == project)
            .order_by(tables.request.c.key.desc())
        ).first()
        assert latest is not None
        assert bindings.pinned(conn, project, latest.id) in (second, third)


def test_versions_and_immutable_copy(engine, make_project, make_request, owner):
    from pathlib import Path

    from aegisflow.library import loader

    release = loader.read_library(Path(__file__).resolve().parents[3] / "library")
    content = loader.parse(release.files, release.digest)
    stacks = tuple(item.metadata for item in content.stacks)
    stack = next(item for item in stacks if item.supports)
    key = next(iter(stack.supports))
    scope = LibraryScope(path=".", stack_id=stack.id, versions={key: "9999.0.0"})
    project = make_project("versions")
    with engine.begin() as conn:
        first = bindings.confirm(conn, project, (scope,), stacks=stacks, expected_revision=0, actor_id=owner)
    request_id = make_request(project, library_binding=first.model_dump(mode="json"))
    with engine.begin() as conn:
        with pytest.raises(LibraryError, match="invalid"):
            bindings.confirm(
                conn,
                project,
                (LibraryScope(path=".", stack_id=stack.id, versions={"not-a-version-key": "1"}),),
                stacks=stacks,
                expected_revision=1,
                actor_id=owner,
            )
        second = bindings.confirm(conn, project, (), stacks=stacks, expected_revision=1, actor_id=owner)
        assert second.revision == 2
        assert bindings.pinned(conn, project, request_id) == first


def test_unreadable_pin_fails_closed(engine, make_project, make_request):
    project = make_project("bad-copy")
    request_id = make_request(project, library_binding={"broken": True})
    with engine.connect() as conn:
        with pytest.raises(LibraryError, match="invalid"):
            bindings.pinned(conn, project, request_id)
