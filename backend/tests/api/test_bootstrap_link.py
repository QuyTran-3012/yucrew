import threading
from concurrent.futures import ThreadPoolExecutor

import httpx
import pytest
from alembic import command
from alembic.script import ScriptDirectory
from fastapi.testclient import TestClient
from sqlalchemy import event, func, insert, select, text, update
from sqlalchemy.exc import IntegrityError

from aegisflow.api.security import require_actor
from aegisflow.api.sessions import Actor
from aegisflow.db import tables as t
from aegisflow.db.migrate import alembic_config
from aegisflow.delivery.credentials import credential_ref, save_token
from aegisflow.delivery.github_api import GitHubClient
from aegisflow.delivery.repositories import run_repository_operation
from tests.api.test_bootstrap_intents import agree, consent, enable

URL = "/api/v1/bootstrap/intents/"
SHA = "a" * 40


@pytest.fixture
def finished(client, signed_in, app, engine):
    enable(app)
    identifier = agree(client, signed_in, consent(client, signed_in)).json()["value"]["intentId"]
    with engine.begin() as conn:
        for kind, receipt in (
            (
                "create_repository",
                {"repository_id": 42, "full_name": "Example/demo", "default_branch": "main"},
            ),
            ("create_seed", {"commit_sha": SHA}),
        ):
            conn.execute(
                insert(t.bootstrap_operation).values(
                    intent_id=identifier, kind=kind, status="confirmed", receipt=receipt
                )
            )
        conn.execute(
            update(t.bootstrap_intent).where(t.bootstrap_intent.c.id == identifier).values(status="done")
        )
    return identifier


def link(client, headers, identifier, key="link", **body):
    return client.post(
        URL + identifier + "/project",
        json={"name": "Demo"} | body,
        headers=headers | {"Idempotency-Key": key},
    )


def count(engine, table):
    with engine.connect() as conn:
        return conn.scalar(select(func.count()).select_from(table))


def test_seed_waits_for_first_content(client, signed_in, finished, engine, bind_repository):
    from aegisflow.orchestration.code_graph import discover, queue

    project = link(client, signed_in, finished).json()["value"]["projectId"]
    repo = bind_repository(project, remote_sha=SHA)
    with engine.begin() as conn:
        queue(conn, project, repo, SHA, "connected")
        assert not discover(conn)
        assert conn.execute(select(t.code_graph)).all() == []
        conn.execute(
            update(t.repository_binding).where(t.repository_binding.c.id == repo).values(remote_sha="b" * 40)
        )
        queue(conn, project, repo, "b" * 40, "base_moved")
        row = conn.execute(select(t.code_graph)).one()
        assert (row.commit_sha, row.state) == ("b" * 40, "queued")


def test_scaffold_merge_queues_first_content_atomically(
    client, signed_in, finished, engine, bind_repository, make_request
):
    from datetime import UTC, datetime

    from aegisflow.delivery.merge_state import record_merged

    project = link(client, signed_in, finished).json()["value"]["projectId"]
    repo = bind_repository(project, remote_sha=SHA)
    request_id = make_request(project, status="pr_open")
    with engine.begin() as conn:
        conn.execute(update(t.bootstrap_link).values(request_id=request_id))
        request = conn.execute(select(t.request).where(t.request.c.id == request_id)).one()
        record_merged(
            conn,
            request,
            sha="b" * 40,
            source="external",
            verification="verified",
            at=datetime.now(UTC),
            actor_id=None,
        )
        record_merged(
            conn,
            request,
            sha="b" * 40,
            source="external",
            verification="verified",
            at=datetime.now(UTC),
            actor_id=None,
        )
        graph = conn.execute(select(t.code_graph)).one()
        assert (graph.repository_id, graph.commit_sha, graph.reason, graph.state) == (
            repo,
            "b" * 40,
            "base_moved",
            "queued",
        )


@pytest.mark.parametrize("status", ["agreed", "active", "stopped"])
def test_unfinished_has_zero_project_rows(client, signed_in, finished, engine, status):
    with engine.begin() as conn:
        conn.execute(update(t.bootstrap_intent).values(status=status))
    tables = (t.project, t.project_member, t.stream_counter, t.audit_log)
    before = tuple(count(engine, table) for table in tables)
    assert link(client, signed_in, finished).json()["reasons"] == ["bootstrap_not_done"]
    assert tuple(count(engine, table) for table in tables) == before
    assert count(engine, t.bootstrap_link) == 0


def test_link_replay_and_other_key(client, signed_in, finished, engine):
    first = link(client, signed_in, finished)
    assert first.status_code == 200
    project = first.json()["value"]["projectId"]
    assert link(client, signed_in, finished).json() == first.json()
    assert link(client, signed_in, finished, name="Other").json()["code"] == "idempotency_conflict"
    assert link(client, signed_in, finished, "second").json()["reasons"] == ["already_linked"]
    with engine.connect() as conn:
        assert conn.scalar(select(t.bootstrap_link.c.project_id)) == project
        assert conn.scalar(select(t.project.c.name).where(t.project.c.id == project)) == "Demo"
        assert (
            conn.scalar(select(t.project_member.c.actor_id).where(t.project_member.c.project_id == project))
            is not None
        )
        assert (
            conn.scalar(select(t.stream_counter.c.project_id).where(t.stream_counter.c.project_id == project))
            == project
        )
        assert (
            conn.scalar(select(t.audit_log.c.action).where(t.audit_log.c.project_id == project))
            == "project.create"
        )
    view = client.get(URL + finished).json()
    assert (view["projectId"], view["repository"], view["baseMatchesSeed"]) == (project, "none", None)


def test_two_connections_link_one_project(client, signed_in, finished, engine, app, settings):
    barrier = threading.Barrier(2, timeout=10)
    connections = set()
    before = count(engine, t.project)

    def synchronize(conn, cursor, statement, parameters, context, executemany):
        if "FROM bootstrap_intent" in statement and "FOR UPDATE" in statement:
            connections.add(id(conn.connection.driver_connection))
            barrier.wait()

    def submit(index):
        other = TestClient(app, base_url=settings.console_origin, cookies=client.cookies)
        return link(other, signed_in, finished, f"race-{index}")

    event.listen(engine, "before_cursor_execute", synchronize)
    try:
        with ThreadPoolExecutor(max_workers=2) as pool:
            responses = list(pool.map(submit, range(2)))
    finally:
        event.remove(engine, "before_cursor_execute", synchronize)
    assert len(connections) == 2
    assert sorted(r.status_code for r in responses) == [200, 422]
    assert next(r for r in responses if r.status_code == 422).json()["reasons"] == ["already_linked"]
    assert count(engine, t.project) == before + 1


def test_audit_failure_rolls_back_project(client, signed_in, finished, engine):
    before = count(engine, t.project)
    tables = (t.project_member, t.stream_counter, t.audit_log)
    related_before = tuple(count(engine, table) for table in tables)

    def reject(conn, cursor, statement, parameters, context, executemany):
        if statement.startswith("INSERT INTO audit_log"):
            raise RuntimeError("audit_unavailable")

    event.listen(engine, "before_cursor_execute", reject)
    try:
        result = link(client, signed_in, finished)
        assert result.status_code == 500
        assert "audit_unavailable" not in result.text
    finally:
        event.remove(engine, "before_cursor_execute", reject)
    assert count(engine, t.project) == before
    assert tuple(count(engine, table) for table in tables) == related_before
    assert count(engine, t.bootstrap_link) == 0


def register(client, headers, project, **body):
    return client.post(
        f"/api/v1/projects/{project}/bootstrap/repository",
        json={"profileRef": "default"} | body,
        headers=headers | {"Idempotency-Key": "register"},
    )


def test_manager_and_missing_intent(client, signed_in, finished, app, owner):
    assert link(client, signed_in, "missing").status_code == 404
    app.dependency_overrides[require_actor] = lambda: Actor(id=owner, kind="manager")
    assert link(client, signed_in, finished).status_code == 403


def test_repository_link_profile_and_untrusted_body(client, signed_in, finished, engine, make_project):
    project = link(client, signed_in, finished).json()["value"]["projectId"]
    assert register(client, signed_in, project).json()["reasons"] == ["profile_unavailable"]
    for field, value in [
        ("url", "https://github.com/other/repo"),
        ("defaultBranch", "other"),
        ("githubRepoId", 99),
    ]:
        rejected = register(client, signed_in, project, **{field: value})
        assert rejected.status_code == 422
        assert rejected.json()["code"] == "invalid_request"
    assert count(engine, t.repository_binding) == 0
    with engine.begin() as conn:
        conn.execute(
            insert(t.repository_profile).values(
                project_id=project, ref="default", can_read=True, can_push=True, can_open_pr=True
            )
        )
    result = register(client, signed_in, project)
    assert result.status_code == 201
    assert register(client, signed_in, project).json() == result.json()
    with engine.connect() as conn:
        row = conn.execute(select(t.repository_binding)).one()
        assert (row.url, row.identity, row.default_branch, row.github_repo_id) == (
            "https://github.com/example/demo",
            "https://github.com/example/demo",
            "main",
            42,
        )
    for status, sha, expected, matches in [
        ("checking", None, "checking", None),
        ("ready", SHA, "ready", True),
        ("ready", "b" * 40, "ready", False),
        ("permission_denied", None, "failed", None),
        ("registered", None, "checking", None),
        ("cloning", None, "checking", None),
        ("syncing", SHA, "checking", True),
        ("clone_failed", None, "failed", None),
        ("sync_failed", None, "failed", None),
        ("disabled", None, "failed", None),
        ("archived", None, "failed", None),
    ]:
        with engine.begin() as conn:
            conn.execute(update(t.repository_binding).values(status=status, remote_sha=sha))
        view = client.get(URL + finished).json()
        assert (view["repository"], view["baseMatchesSeed"]) == (expected, matches)
    other = make_project("Other")
    for identifier in (other, "missing"):
        assert register(client, signed_in, identifier).status_code == 404
    with engine.begin() as conn:
        conn.execute(
            insert(t.project_member).values(
                project_id=other, actor_id=conn.scalar(select(t.owner_credential.c.actor_id))
            )
        )
    assert register(client, signed_in, other).json()["reasons"] == ["not_bootstrapped"]


def test_recreated_repository_id_never_adopted(client, signed_in, finished, engine, tmp_path):
    project = link(client, signed_in, finished).json()["value"]["projectId"]
    with engine.begin() as conn:
        conn.execute(
            insert(t.repository_profile).values(
                project_id=project, ref="default", can_read=True, can_push=True, can_open_pr=True
            )
        )
    assert register(client, signed_in, project).status_code == 201
    save_token(tmp_path, credential_ref(project, "default"), "gh" + "s_" + "a" * 30)

    calls = []

    def response(request):
        calls.append(request.url.path)
        return httpx.Response(
            200,
            json={
                "id": 99,
                "default_branch": "main",
                "private": True,
                "archived": False,
                "permissions": {"pull": True, "push": True},
            },
        )

    def forbidden(_):
        raise AssertionError("transport must not run")

    with httpx.Client(transport=httpx.MockTransport(response)) as fake:
        assert run_repository_operation(
            engine,
            data_dir=tmp_path,
            transport_for=forbidden,
            github_for=lambda token: GitHubClient(token, client=fake),
        )
    assert calls == ["/repos/example/demo"]
    with engine.connect() as conn:
        row = conn.execute(select(t.repository_binding)).one()
        assert row.github_repo_id == 42
        assert row.status == "permission_denied"
        assert row.remote_sha is None
        assert all(value is None for value in row.permissions.values())
        assert conn.execute(select(t.repository_operation)).one().error_code == "repository_identity_changed"


def test_link_schema_guards_and_migration(client, signed_in, finished, engine, make_request, make_project):
    project = link(client, signed_in, finished).json()["value"]["projectId"]
    request = make_request(project)
    other = make_project("Other")
    wrong_request = make_request(other)
    for values in ({"project_id": other}, {"intent_id": "missing"}, {"request_id": wrong_request}):
        with pytest.raises(IntegrityError):
            with engine.begin() as conn:
                conn.execute(update(t.bootstrap_link).values(**values))
    with engine.begin() as conn:
        conn.execute(update(t.bootstrap_link).values(request_id=request))
    for value in (None, make_request(project)):
        with pytest.raises(IntegrityError):
            with engine.begin() as conn:
                conn.execute(update(t.bootstrap_link).values(request_id=value))
    with engine.begin() as conn:
        command.downgrade(alembic_config(conn), "0013_bootstrap")
        assert conn.scalar(text("SELECT to_regclass('bootstrap_link')")) is None
        command.upgrade(alembic_config(conn), "head")
        assert conn.scalar(select(t.bootstrap_intent.c.status)) == "done"
        assert conn.scalar(select(t.project.c.name).where(t.project.c.id == project)) == "Demo"
        latest = ScriptDirectory.from_config(alembic_config(conn)).get_current_head()
        assert conn.scalar(text("SELECT version_num FROM alembic_version")) == latest


def test_link_key_is_bound_to_intent(client, signed_in, finished):
    assert link(client, signed_in, finished).status_code == 200
    assert link(client, signed_in, "another-intent").json()["code"] == "idempotency_conflict"


@pytest.mark.parametrize("name", ["", "   ", "bad\x00name"])
def test_invalid_project_name_leaves_no_link(client, signed_in, finished, engine, name):
    before = count(engine, t.project)
    assert link(client, signed_in, finished, name=name).status_code == 422
    assert count(engine, t.project) == before
    assert count(engine, t.bootstrap_link) == 0


def test_unlinked_intent_view_has_no_repository(client, signed_in, finished):
    view = client.get(URL + finished).json()
    assert (view["projectId"], view["repository"], view["baseMatchesSeed"]) == (None, "none", None)


def test_repository_uses_confirmed_receipt(client, signed_in, finished, engine):
    project = link(client, signed_in, finished).json()["value"]["projectId"]
    with engine.begin() as conn:
        conn.execute(
            update(t.bootstrap_operation)
            .where(t.bootstrap_operation.c.kind == "create_repository")
            .values(receipt={"repository_id": 73, "full_name": "Example/created", "default_branch": "trunk"})
        )
        conn.execute(insert(t.repository_profile).values(project_id=project, ref="default", can_read=True))
    assert register(client, signed_in, project).status_code == 201
    with engine.connect() as conn:
        row = conn.execute(select(t.repository_binding)).one()
        assert (row.url, row.default_branch, row.github_repo_id) == (
            "https://github.com/example/created",
            "trunk",
            73,
        )


def test_late_scaffold_merge_keeps_newer_base(
    client, signed_in, finished, engine, bind_repository, make_request
):
    from datetime import UTC, datetime

    from aegisflow.delivery.merge_state import lock_scaffold_repository, record_merged
    from aegisflow.orchestration.code_graph import queue

    project = link(client, signed_in, finished).json()["value"]["projectId"]
    repo = bind_repository(project, remote_sha="c" * 40)
    request_id = make_request(project, status="pr_open")
    with engine.begin() as conn:
        conn.execute(update(t.bootstrap_link).values(request_id=request_id))
        queue(conn, project, repo, "c" * 40, "base_moved")
        lock_scaffold_repository(conn, project, request_id)
        request = conn.execute(select(t.request).where(t.request.c.id == request_id).with_for_update()).one()
        record_merged(
            conn,
            request,
            sha="b" * 40,
            source="external",
            verification="verified",
            at=datetime.now(UTC),
            actor_id=None,
        )
        graph = conn.execute(select(t.code_graph)).one()
        assert (graph.commit_sha, graph.reason) == ("c" * 40, "base_moved")
