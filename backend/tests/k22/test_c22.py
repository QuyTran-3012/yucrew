from tests.api.conftest import *  # noqa: F403


def test_empty_library_routes(client, signed_in, member_project):
    project = member_project("Library")
    releases = client.get("/api/v1/library/releases")
    assert releases.status_code == 200
    assert releases.json()["items"] == []
    assert client.get("/api/v1/library/policy").status_code == 200
    binding = client.get(f"/api/v1/projects/{project}/library")
    assert binding.status_code == 200
    assert binding.json()["binding"] is None
    assert client.get("/api/v1/library/releases/unknown").status_code == 404


def test_paging_and_query_plan(client, signed_in, engine, owner):
    from sqlalchemy import event, insert, text

    from aegisflow.db import tables as t

    def add(start, end):
        with engine.begin() as conn:
            conn.execute(
                insert(t.library_release),
                [
                    dict(
                        digest=f"{n:064x}",
                        version=f"r{n}",
                        content={"files": {}},
                        state="draft",
                        revision=1,
                        created_by=owner,
                    )
                    for n in range(start, end)
                ],
            )

    add(1, 46)
    first = client.get("/api/v1/library/releases?limit=10").json()
    seen = [x["version"] for x in first["items"]]
    add(46, 47)
    cursor = first["nextCursor"]
    while cursor:
        data = client.get("/api/v1/library/releases", params={"limit": 10, "cursor": cursor}).json()
        seen.extend(x["version"] for x in data["items"])
        cursor = data["nextCursor"]
    assert seen == [f"r{n}" for n in range(45, 0, -1)]
    statements = []

    def count(*args):
        statements.append(1)

    event.listen(engine, "before_cursor_execute", count)
    try:
        assert client.get("/api/v1/library/releases?limit=1").status_code == 200
        one = len(statements)
        statements.clear()
        assert client.get("/api/v1/library/releases?limit=40").status_code == 200
        assert len(statements) == one
    finally:
        event.remove(engine, "before_cursor_execute", count)
    add(47, 1001)
    with engine.connect() as conn:
        plan = "\n".join(
            conn.execute(
                text(
                    "EXPLAIN ANALYZE SELECT digest FROM library_release "
                    "ORDER BY substring(version, 2)::bigint DESC, digest DESC LIMIT 40"
                )
            ).scalars()
        )
    assert "Seq Scan on library_release" in plan and "actual time" in plan


def test_rights_outdated_export_and_trace(
    client, signed_in, member_project, seed_gate, engine, owner, tmp_path, app
):
    from sqlalchemy import insert, select

    from aegisflow.db import tables as t
    from aegisflow.library import lifecycle, withdrawal
    from tests.k22.library_support import small_library

    root = "a" * 64
    copy = "b" * 64
    old = "c" * 64
    library = small_library(tmp_path / "library", ((root, None), (copy, root), (old, None)))
    marker = "private" + "-copied-material"
    rules = library / "foundation" / "rules.md"
    content = rules.read_text()
    content = content.replace("Sai: Tính giá kiêm gửi email.", "Sai: " + marker + ".", 1)
    content = content.replace("Sai: Mỗi loại mới thêm nhánh ở nhiều nơi.", "Sai: " + marker + ".", 1)
    rules.write_text(content)
    candidate = lifecycle.prepare(library)
    with engine.begin() as conn:
        release = lifecycle.import_release(conn, candidate, owner)
    source_item = next(ref for ref in candidate.references if root in ref.source_digests)
    copy_item = next(ref for ref in candidate.references if copy in ref.source_digests)
    old_item = next(ref for ref in candidate.references if old in ref.source_digests)
    project = member_project("trace library")
    seed_gate(project)
    with engine.begin() as conn:
        attempt = conn.execute(select(t.attempt).where(t.attempt.c.project_id == project)).first()
        stage = conn.execute(select(t.stage_run).where(t.stage_run.c.id == attempt.stage_run_id)).first()
        conn.execute(
            insert(t.context_manifest).values(
                project_id=project,
                attempt_id=attempt.id,
                request_id=attempt.request_id,
                stage_run_id=attempt.stage_run_id,
                stage_id=stage.stage_id,
                policy_epoch=1,
                status="compiled",
                base_sha="d" * 40,
                config_digest=release.digest,
                manifest_digest=release.digest,
                pack_sha256=release.digest,
                prompt_digest=release.digest,
                estimated_tokens=1,
                window_tokens=100,
                parts=[],
                dropped=[],
                manifest={
                    "library": [
                        {
                            "release_digest": release.digest,
                            "item_id": copy_item.id,
                            "item_digest": copy_item.digest,
                            "kind": copy_item.kind,
                            "scopes": [],
                            "tokens": 5,
                        }
                    ],
                    "library_omitted": [{"id": "omitted", "reason": "budget", "scopes": []}],
                },
            )
        )
    base = f"/api/v1/library/releases/{release.digest}"
    trace = f"/api/v1/projects/{project}/stage-runs/{attempt.stage_run_id}/context"
    first = client.get(base)
    assert first.status_code == 200 and marker in first.text
    entries = {item["id"]: item for item in first.json()["items"]}
    assert any(item["sources"] for item in entries.values() if item["kind"] == "review")
    assert entries[source_item.id]["content"] is not None
    assert entries[copy_item.id]["content"] is not None
    assert client.get(trace).json()["attempts"][0]["library"][0]["revokedRights"] is False
    prepared = withdrawal.prepare(engine)
    with engine.begin() as conn:
        withdrawal.revoke(conn, prepared, old, reason="outdated", actor_id=owner)
        withdrawal.revoke(conn, prepared, root, reason="rights", actor_id=owner)
    second = client.get(base)
    assert marker not in second.text
    assert second.headers["etag"] != first.headers["etag"]
    listed = client.get("/api/v1/library/releases").json()["items"][0]
    assert listed["revokedRights"] >= 2 and listed["revokedOutdated"] >= 1
    assert second.headers["cache-control"] == "no-store"
    entries = {item["id"]: item for item in second.json()["items"]}
    for item in (source_item, copy_item):
        assert entries[item.id]["state"] == "revoked_rights"
        assert entries[item.id]["content"] is None and entries[item.id]["sources"] is None
    assert entries[old_item.id]["state"] == "revoked_outdated"
    assert entries[old_item.id]["content"] is not None
    exported = client.get(base + "/export")
    assert exported.status_code == 200 and exported.headers["x-content-type-options"] == "nosniff"
    assert marker not in exported.text
    assert exported.content == client.get(base + "/export").content
    assert source_item.id not in {item["id"] for item in exported.json()["items"]}
    assert copy_item.id not in {item["id"] for item in exported.json()["items"]}
    trace_response = client.get(trace)
    assert marker not in trace_response.text
    result = trace_response.json()["attempts"][0]
    assert result["library"][0]["revokedRights"] is True
    assert result["libraryOmitted"] == [{"id": "omitted", "reason": "budget"}]
    from uuid import uuid4

    from aegisflow.api.security import require_actor
    from aegisflow.api.sessions import Actor

    actor_id = uuid4().hex
    with engine.begin() as conn:
        conn.execute(insert(t.actor).values(id=actor_id, kind="manager", name="manager"))
        conn.execute(insert(t.project_member).values(project_id=project, actor_id=actor_id))
    app.dependency_overrides[require_actor] = lambda: Actor(id=actor_id, kind="manager")
    try:
        for path in (
            base,
            base + "/export",
            "/api/v1/library/releases",
            "/api/v1/library/policy",
            trace,
            f"/api/v1/projects/{project}/library",
        ):
            assert marker not in client.get(path).text
    finally:
        app.dependency_overrides.clear()


def test_read_access_is_scoped(client, signed_in, member_project, make_project, engine, app, owner, tmp_path):
    import uuid

    from sqlalchemy import insert

    from aegisflow.api.security import require_actor
    from aegisflow.api.sessions import Actor
    from aegisflow.db import tables as t
    from aegisflow.library import lifecycle
    from tests.k22.library_support import small_library

    library = small_library(tmp_path / "library", (("a" * 64, None),))
    marker = "private" + "-member-marker"
    rules = library / "foundation" / "rules.md"
    rules.write_text(rules.read_text().replace("Sai: Tính giá kiêm gửi email.", "Sai: " + marker + ".", 1))
    candidate = lifecycle.prepare(library)
    with engine.begin() as conn:
        release = lifecycle.import_release(conn, candidate, owner)
    project = member_project("own")
    other = make_project("other")
    paths = [
        "/api/v1/library/releases",
        f"/api/v1/library/releases/{release.digest}",
        f"/api/v1/library/releases/{release.digest}/export",
        "/api/v1/library/policy",
    ]
    assert marker in client.get(paths[1]).text
    manager = uuid.uuid4().hex
    with engine.begin() as conn:
        conn.execute(insert(t.actor).values(id=manager, kind="manager", name="manager"))
        conn.execute(insert(t.project_member).values(project_id=project, actor_id=manager))
    app.dependency_overrides[require_actor] = lambda: Actor(id=manager, kind="manager")
    try:
        for path in paths:
            response = client.get(path)
            assert response.status_code == 404 and marker not in response.text
        own = client.get(f"/api/v1/projects/{project}/library")
        assert own.status_code == 200 and marker not in own.text
        assert client.get(f"/api/v1/projects/{other}/library").status_code == 404
        for path in paths:
            assert client.get(path.replace(release.digest, "missing%00digest")).status_code == 404
        second = uuid.uuid4().hex
        with engine.begin() as conn:
            conn.execute(insert(t.actor).values(id=second, kind="manager", name="manager"))
            conn.execute(insert(t.project_member).values(project_id=other, actor_id=second))
        app.dependency_overrides[require_actor] = lambda: Actor(id=second, kind="manager")
        for path in paths:
            response = client.get(path)
            assert response.status_code == 404 and marker not in response.text
        assert client.get(f"/api/v1/projects/{project}/library").status_code == 404
        assert client.get(f"/api/v1/projects/{other}/library").status_code == 200
    finally:
        app.dependency_overrides.clear()
    client.cookies.clear()
    for path in paths + [f"/api/v1/projects/{project}/library"]:
        assert client.get(path).status_code == 401


def test_active_policy_and_project_binding(client, signed_in, member_project, engine, owner, app, settings):
    from pathlib import Path

    from aegisflow.context import agent_versions
    from aegisflow.contracts.library import LibraryPolicy, LibraryScope
    from aegisflow.library import bindings, lifecycle, loader
    from aegisflow.library.registry import default_policy

    root = Path(__file__).resolve().parents[3]
    files = loader.read_library(root / "library")
    policy = LibraryPolicy(library_digest=files.digest, stages=(), cases_stacks=())
    bundle = agent_versions.with_library(agent_versions.installed_bundle(root, settings), files.files, policy)
    candidate = lifecycle.prepare(root / "library")
    with engine.begin() as conn:
        release = lifecycle.import_release(conn, candidate, owner)
    app.state.agent_bundle = bundle
    project = member_project("binding")
    empty = client.get(f"/api/v1/projects/{project}/library")
    assert empty.status_code == 200 and empty.json()["binding"] is None
    assert {s["id"] for s in empty.json()["stacks"]} == {
        s.metadata.id for s in loader.parse(files.files, files.digest).stacks
    }
    active = client.get("/api/v1/library/policy").json()
    assert active["policy"]["library_digest"] == release.digest
    assert active["version"] == release.version and active["pilotPassed"] is False
    assert active["defaultStages"] == [
        s.model_dump(mode="json") for s in default_policy(release.digest).stages
    ]
    assert client.get("/api/v1/library/releases").json()["items"][0]["active"] is True
    scope = LibraryScope(path="src", stack_id="typescript", versions={"typescript": "5.9.3"})
    with engine.begin() as conn:
        bindings.confirm(
            conn,
            project,
            (scope,),
            stacks=tuple(s.metadata for s in loader.parse(files.files, files.digest).stacks),
            expected_revision=0,
            actor_id=owner,
        )
    response = client.get(f"/api/v1/projects/{project}/library")
    assert response.json()["binding"]["revision"] == 1
    assert response.headers["etag"]
    assert response.json()["binding"]["scopes"][0]["stack_id"] == "typescript"


def test_unreadable_library_is_named(client, signed_in, member_project, engine, owner, app, settings):
    from pathlib import Path

    from sqlalchemy import insert

    from aegisflow.context import agent_versions
    from aegisflow.contracts.library import LibraryPolicy
    from aegisflow.db import tables as t
    from aegisflow.library import loader

    root = Path(__file__).resolve().parents[3]
    files = loader.read_library(root / "library")
    policy = LibraryPolicy(library_digest=files.digest, stages=(), cases_stacks=())
    app.state.agent_bundle = agent_versions.with_library(
        agent_versions.installed_bundle(root, settings), files.files, policy
    )
    path = f"/api/v1/projects/{member_project('unreadable')}/library"

    def refused(url):
        response = client.get(url)
        assert response.status_code == 503 and response.json()["code"] == "library_unavailable"

    refused(path)
    with engine.begin() as conn:
        conn.execute(
            insert(t.library_release).values(
                digest=files.digest,
                version="r1",
                content={"files": {}},
                state="draft",
                revision=1,
                created_by=owner,
            )
        )
    refused(path)
    refused(f"/api/v1/library/releases/{files.digest}")
