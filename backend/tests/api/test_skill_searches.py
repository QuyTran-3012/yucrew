from uuid import uuid4

import pytest

BASE = "/api/v1/skills/searches"


def test_community_starts_idle(client, signed_in):
    created = client.post(
        BASE,
        json={"kind": "need", "text": "help"},
        headers=signed_in | {"Idempotency-Key": uuid4().hex},
    ).json()
    item = client.get(f"{BASE}/{created['searchId']}").json()
    assert item["community"] == {"state": "idle", "code": None, "items": []}


def test_create_list_get_cancel(client, signed_in):
    headers = signed_in | {"Idempotency-Key": uuid4().hex}
    body = {"kind": "link", "url": "https://github.com/example/repo"}
    created = client.post(BASE, json=body, headers=headers)
    assert created.status_code == 200
    assert client.post(BASE, json=body, headers=headers).json() == created.json()
    search_id = created.json()["searchId"]
    item = client.get(f"{BASE}/{search_id}").json()
    assert item["state"] == "queued"
    assert client.get(BASE).json()["items"][0] == item
    assert client.get(f"{BASE}/missing").status_code == 404
    cancel_headers = signed_in | {"Idempotency-Key": uuid4().hex, "If-Match": item["etag"]}
    assert client.post(f"{BASE}/{search_id}/cancel", headers=cancel_headers).status_code == 202
    assert client.post(f"{BASE}/{search_id}/cancel", headers=cancel_headers).status_code == 202
    assert client.get(f"{BASE}/{search_id}").json()["state"] == "cancelled"


def test_preconditions_and_idempotency(client, signed_in):
    body = {"kind": "need", "text": "help with tests"}
    key = uuid4().hex
    headers = signed_in | {"Idempotency-Key": key}
    assert client.post(BASE, json=body, headers=signed_in).status_code == 422
    created = client.post(BASE, json=body, headers=headers).json()
    assert client.post(BASE, json={"kind": "need", "text": "different"}, headers=headers).status_code == 409
    path = f"{BASE}/{created['searchId']}/cancel"
    assert client.post(path, headers=signed_in | {"Idempotency-Key": uuid4().hex}).status_code == 428
    assert (
        client.post(
            path, headers=signed_in | {"Idempotency-Key": uuid4().hex, "If-Match": '"wrong"'}
        ).status_code
        == 412
    )
    assert (
        client.post(
            f"{BASE}/missing/cancel", headers=signed_in | {"Idempotency-Key": uuid4().hex}
        ).status_code
        == 404
    )


@pytest.mark.parametrize("kind", ("manager", "worker"))
def test_owner_only(client, signed_in, app, owner, kind):
    from aegisflow.api.security import require_actor
    from aegisflow.api.sessions import Actor

    app.dependency_overrides[require_actor] = lambda: Actor(id=owner, kind=kind)
    try:
        assert client.get(BASE).status_code == 403
        assert client.get(BASE + "/missing").status_code == 403
        assert client.post(BASE, json={"kind": "need", "text": "help"}, headers=signed_in).status_code == 403
        assert client.post(BASE + "/missing/cancel", headers=signed_in).status_code == 403
        assert client.post(BASE + "/missing/community", headers=signed_in).status_code == 403
        assert (
            client.post(BASE + "/missing/read", json={"candidateId": "x"}, headers=signed_in).status_code
            == 403
        )
        assert (
            client.post(
                BASE + "/missing/add",
                json={
                    "stages": [],
                    "when": [],
                    "target": {"place": "aegisflow", "projects": "all"},
                    "asDraft": True,
                },
                headers=signed_in,
            ).status_code
            == 403
        )
        assert (
            client.post(
                BASE + "/missing/preview",
                json={"stages": [], "when": [], "target": {"place": "aegisflow", "projects": "all"}},
                headers=signed_in,
            ).status_code
            == 403
        )
        assert client.get("/api/v1/skills/folders?projectId=missing").status_code == 403
    finally:
        app.dependency_overrides.clear()


def test_folders_require_project(client, signed_in, member_project):
    project = member_project("Example")
    assert client.get("/api/v1/skills/folders", params={"projectId": "missing"}).status_code == 404
    assert client.get("/api/v1/skills/folders", params={"projectId": project}).json() == {
        "folders": [{"path": "", "label": "/"}]
    }


def test_link_to_ready_with_fake_transport(client, signed_in, engine, tmp_path, monkeypatch):
    import httpx

    from aegisflow.api.blobs import BlobStore
    from aegisflow.skills_import import cycle
    from aegisflow.skills_import.remote import Remote
    from tests.skills_import.test_find import archive

    def handler(request):
        if request.url.path.endswith("/repo"):
            return httpx.Response(200, json={"default_branch": "main", "stargazers_count": 2})
        if "/commits/" in request.url.path:
            return httpx.Response(200, text="b" * 40)
        return httpx.Response(200, content=archive())

    class FakeRemote(Remote):
        def __init__(self):
            super().__init__(transport=httpx.MockTransport(handler))

    monkeypatch.setattr(cycle, "Remote", FakeRemote)
    response = client.post(
        BASE,
        json={"kind": "link", "url": "https://github.com/team/repo"},
        headers=signed_in | {"Idempotency-Key": uuid4().hex},
    )
    search_id = response.json()["searchId"]
    assert cycle.SkillSearchCycle(engine, "worker", BlobStore(tmp_path)).run()
    result = client.get(f"{BASE}/{search_id}").json()
    assert result["state"] == "ready"
    assert len(result["candidates"]) == 2
    assert result["candidates"][0]["source"]["commit"] == "b" * 40
    assert "digest" not in result["candidates"][0]


def test_folders_include_apps_without_existing_skill():
    from aegisflow.api.skill_searches import _folders

    paths = ("apps/web/package.json", "apps/api/pyproject.toml", "src/code.py", "a/b/c/d/package.json")
    assert _folders(paths) == ("", "apps/api", "apps/web")


def test_read_requires_a_known_ready_candidate(client, signed_in):
    created = client.post(
        BASE,
        json={"kind": "need", "text": "help"},
        headers=signed_in | {"Idempotency-Key": uuid4().hex},
    ).json()
    item = client.get(f"{BASE}/{created['searchId']}").json()
    response = client.post(
        f"{BASE}/{created['searchId']}/read",
        json={"candidateId": "missing"},
        headers=signed_in | {"Idempotency-Key": uuid4().hex, "If-Match": item["etag"]},
    )
    assert response.status_code == 409


def test_add_requires_ready_ticket(client, signed_in):
    created = client.post(
        BASE,
        json={"kind": "need", "text": "help"},
        headers=signed_in | {"Idempotency-Key": uuid4().hex},
    ).json()
    item = client.get(f"{BASE}/{created['searchId']}").json()
    response = client.post(
        f"{BASE}/{created['searchId']}/add",
        json={"stages": [], "when": [], "target": {"place": "aegisflow", "projects": "all"}, "asDraft": True},
        headers=signed_in | {"Idempotency-Key": uuid4().hex, "If-Match": item["etag"]},
    )
    assert response.status_code == 409


def test_preview_uses_active_config_and_server_facts(
    client, signed_in, app, engine, member_project, tmp_path, settings, owner, seed_gate, add_artifact
):
    import shutil
    from pathlib import Path

    import yaml
    from sqlalchemy import select, update

    from aegisflow.context import agent_versions
    from aegisflow.db import tables as t

    root = tmp_path / "preview-product"
    source = Path(__file__).resolve().parents[3]
    for part in (
        "config",
        "prompts",
        "workflows",
        "scripts",
        "backend/aegisflow/context",
        "backend/aegisflow/knowledge",
    ):
        shutil.copytree(source / part, root / part, ignore=shutil.ignore_patterns("__pycache__"))
    skill_root = tmp_path / "preview-skills"
    (skill_root / "sample").mkdir(parents=True)
    (skill_root / "sample" / "SKILL.md").write_text("Instructions.\n")
    from aegisflow.context.config import skill_digest
    from aegisflow.orchestration.registry import load_registry

    project = member_project("Preview")
    other_project = member_project("Other preview")
    registry = load_registry(root)
    stage = next(key for key, value in registry.stages.items() if value.kind == "llm")
    skills = [
        dict(
            id=f"existing-{i}",
            function=f"existing-{i}",
            stages=[stage],
            when={},
            requires=[],
            source={"root": "shared", "path": "sample"},
            sha256=skill_digest(skill_root / "sample"),
            summary="Existing",
            projects=[other_project],
        )
        for i in range(10)
    ]
    (root / "config/skills.yaml").write_text(yaml.safe_dump({"skills": skills}))
    bundle = agent_versions.installed_bundle(
        root, settings.model_copy(update={"skill_roots": f"shared={skill_root}"})
    )
    (root / "config/skills.yaml").write_text(yaml.safe_dump({"skills": skills[:1]}))
    installed = agent_versions.installed_bundle(
        root, settings.model_copy(update={"skill_roots": f"shared={skill_root}"})
    )
    app.state.agent_bundle = installed
    with engine.begin() as conn:
        agent_versions.save(conn, installed, "installed", installed.version)
        agent_versions.save(conn, bundle, "edited", installed.version)
        conn.execute(
            t.evaluation_version.insert().values(
                scope="global",
                revision=1,
                subject_version=bundle.version,
                subject={},
                action="activate",
                profile="linux",
                reason="test",
                actor_id=owner,
                command_key="active-preview",
            )
        )
    created = client.post(
        BASE, json={"kind": "need", "text": "help"}, headers=signed_in | {"Idempotency-Key": "preview-create"}
    ).json()
    search_id = created["searchId"]
    candidate = {"id": "candidate", "name": "New Skill", "kind": "skill", "summary": "Useful", "findings": []}
    with engine.begin() as conn:
        conn.execute(
            update(t.skill_search)
            .where(t.skill_search.c.id == search_id)
            .values(state="ready", candidates=[candidate], ticket={"candidateId": "candidate"})
        )
        before = conn.execute(select(t.skill_search).where(t.skill_search.c.id == search_id)).mappings().one()
        revision = before["revision"]
    path = f"{BASE}/{search_id}/preview"
    body = {"stages": [stage], "when": [], "target": {"place": "aegisflow", "projects": [project]}}
    with engine.connect() as conn:
        audit_before = conn.execute(select(t.audit_log)).all()
        search_before = conn.execute(select(t.skill_search).where(t.skill_search.c.id == search_id)).one()
    result = client.post(path, json=body, headers=signed_in)
    with engine.connect() as conn:
        assert conn.execute(select(t.audit_log)).all() == audit_before
        assert (
            conn.execute(select(t.skill_search).where(t.skill_search.c.id == search_id)).one()
            == search_before
        )
    assert client.post(path, json=body).status_code == 403
    assert result.status_code == 200
    assert result.json()["perStage"] == [
        {"stage": stage, "projectId": project, "now": 0, "after": 1, "limit": 10, "leftOut": []}
    ]
    assert result.json()["blocked"] == []
    all_body = body | {"target": {"place": "aegisflow", "projects": "all"}}
    all_result = client.post(path, json=all_body, headers=signed_in).json()
    assert {item["projectId"]: (item["now"], item["after"]) for item in all_result["perStage"]} == {
        project: (0, 1),
        other_project: (10, 11),
    }
    assert "skill_limit" not in all_result["blocked"]
    assert next(item for item in all_result["perStage"] if item["projectId"] == other_project)["leftOut"] == [
        "new-skill"
    ]

    assert client.post(path, json=body | {"stages": ["unknown"]}, headers=signed_in).status_code == 422
    assert (
        client.post(
            path, json=body | {"target": {"place": "aegisflow", "projects": ["missing"]}}, headers=signed_in
        ).status_code
        == 422
    )
    candidate.update(name="existing-0", kind="mcp", findings=[{"severity": "danger"}])
    with engine.begin() as conn:
        conn.execute(
            update(t.skill_search).where(t.skill_search.c.id == search_id).values(candidates=[candidate])
        )
    blocked = client.post(path, json=body, headers=signed_in | {"If-Match": '"old"'}).json()["blocked"]
    assert {"same_name", "dangerous", "mcp_not_supported", "stale_revision"} <= set(blocked)
    candidate.update(
        name="plugin",
        kind="plugin",
        findings=[],
        parts=[
            {"kind": "skill", "name": "first", "used": True},
            {"kind": "skill", "name": "second", "used": True},
            {"kind": "hook", "name": "ignored", "used": False},
        ],
    )
    with engine.begin() as conn:
        conn.execute(
            update(t.skill_search).where(t.skill_search.c.id == search_id).values(candidates=[candidate])
        )
    plugin = client.post(path, json=body, headers=signed_in).json()
    assert plugin["perStage"][0]["after"] == 2
    seeded = seed_gate(project)
    add_artifact(seeded, "context_pack", {"tree": [".claude/skills/first/SKILL.md"]})
    repo_body = body | {"target": {"place": "repository", "projects": [{"projectId": project, "folder": ""}]}}
    repo_preview = client.post(path, json=repo_body, headers=signed_in).json()
    assert repo_preview["pullRequests"] == 1
    assert "same_name" in repo_preview["blocked"]
    invalid = repo_body | {
        "target": {"place": "repository", "projects": [{"projectId": project, "folder": "../elsewhere"}]}
    }
    assert client.post(path, json=invalid, headers=signed_in).status_code == 422
    with engine.connect() as conn:
        assert (
            conn.scalar(select(t.skill_search.c.revision).where(t.skill_search.c.id == search_id)) == revision
        )

    # Dự báo vượt trần vẫn cho phép tạo bản nháp qua API thật.
    add_id, add_etag, _ = make_add_search(client, signed_in, engine, settings)
    added = post_add(client, signed_in, add_id, add_etag, stage, [other_project])
    assert added.status_code == 200, added.text
    assert added.json()["result"] == "draft"


def test_add_mcp_stores_proposal_and_replays(client, signed_in, engine, settings, add_ready, member_project):
    from sqlalchemy import select

    from aegisflow.db import tables as t

    project = member_project("MCP")
    search_id, etag, _ = make_add_search(client, signed_in, engine, settings, kind="mcp")
    headers = signed_in | {"Idempotency-Key": uuid4().hex, "If-Match": etag}
    body = {"stages": [], "when": [], "target": {"place": "aegisflow", "projects": "all"}, "asDraft": True}
    response = client.post(f"{BASE}/{search_id}/add", json=body, headers=headers)
    assert response.status_code == 200
    assert response.json() == {"result": "proposal"}
    assert client.post(f"{BASE}/{search_id}/add", json=body, headers=headers).json() == response.json()
    current = client.get(f"{BASE}/{search_id}")
    assert current.status_code == 200 and current.json()["revision"] == 2
    assert "proposal" not in current.json()["candidates"][0]
    with engine.connect() as conn:
        assert (
            conn.scalar(select(t.skill_search.c.candidates).where(t.skill_search.c.id == search_id))[0][
                "proposal"
            ]
            is True
        )
        assert conn.scalar(select(t.agent_draft.c.id)) is None
        assert (
            conn.scalar(
                select(t.event.c.type).where(
                    t.event.c.type == "skill_search.add", t.event.c.project_id == project
                )
            )
            == "skill_search.add"
        )


@pytest.fixture
def add_ready(client, signed_in, app, engine, settings, tmp_path, db):
    from pathlib import Path

    from aegisflow.context import agent_versions as av
    from tests.evaluation import support as support

    bundle = av.installed_bundle(Path(__file__).resolve().parents[3], settings)
    with engine.begin() as conn:
        av.save(conn, bundle, "installed", bundle.version)
    app.state.agent_bundle = bundle
    root = support.corpus(tmp_path)
    support.use(app, root, bundle.subject)
    support.enable_cli(engine)
    support.import_release(engine, root)
    return av.materialize(bundle)


def make_add_search(
    client, signed_in, engine, settings, *, kind="skill", files=None, parts=(), name="example"
):
    from sqlalchemy import update

    from aegisflow.api.blobs import BlobStore
    from aegisflow.db import tables as t
    from aegisflow.skills_import.unpack import SourceFile, _canonical

    if files is None:
        files = (SourceFile(path="SKILL.md", data=b"Useful instructions.\n"),)
    digest = BlobStore(settings.data_dir).write(_canonical(files))
    candidate = {
        "id": "candidate",
        "kind": kind,
        "name": name,
        "summary": "Useful",
        "source": {
            "url": "https://github.com/example/repo",
            "owner": "example",
            "repo": "repo",
            "path": "",
            "commit": "a" * 40,
            "official": False,
        },
        "stars": None,
        "license": None,
        "updatedAt": None,
        "bytes": 1,
        "recommended": False,
        "digest": digest,
        "findings": [],
        "parts": list(parts),
    }
    ticket = {
        "candidateId": "candidate",
        "kind": kind,
        "verdict": "use",
        "reason": "Useful",
        "stages": [],
        "outsideStages": None,
        "when": [],
        "overlaps": [],
        "findings": [],
        "dangerous": False,
        "parts": list(parts),
    }
    search_id = client.post(
        BASE, json={"kind": "need", "text": "help"}, headers=signed_in | {"Idempotency-Key": uuid4().hex}
    ).json()["searchId"]
    with engine.begin() as conn:
        conn.execute(
            update(t.skill_search)
            .where(t.skill_search.c.id == search_id)
            .values(state="ready", candidates=[candidate], ticket=ticket)
        )
    item = client.get(f"{BASE}/{search_id}").json()
    return search_id, item["etag"], candidate


def post_add(
    client, signed_in, search_id, etag, stage, project: str | list[str] = "all", *, draft=True, key=None
):
    return client.post(
        f"{BASE}/{search_id}/add",
        json={
            "stages": [stage],
            "when": [],
            "target": {"place": "aegisflow", "projects": project},
            "asDraft": draft,
        },
        headers=signed_in | {"If-Match": etag, "Idempotency-Key": key or uuid4().hex},
    )


def test_add_repository_queues_one_delivery_per_project(
    client, signed_in, engine, settings, add_ready, member_project
):
    projects = [member_project("First"), member_project("Second")]
    search_id, etag, _ = make_add_search(client, signed_in, engine, settings)
    stage = next(iter(add_ready.config.prompts))
    body = {
        "stages": [stage],
        "when": [],
        "target": {
            "place": "repository",
            "projects": [{"projectId": project, "folder": ""} for project in projects],
        },
        "asDraft": True,
    }
    headers = signed_in | {"If-Match": etag, "Idempotency-Key": uuid4().hex}
    response = client.post(f"{BASE}/{search_id}/add", json=body, headers=headers)
    assert response.status_code == 200
    assert response.json() == {
        "result": "pull_requests",
        "items": [
            {"projectId": project, "state": "queued", "url": None, "code": None} for project in projects
        ],
    }
    assert client.post(f"{BASE}/{search_id}/add", json=body, headers=headers).json() == response.json()


@pytest.mark.parametrize("failure_first", (False, True))
def test_repository_delivery_isolated_and_fenced(
    client,
    signed_in,
    engine,
    settings,
    add_ready,
    member_project,
    bind_repository,
    monkeypatch,
    caplog,
    failure_first,
):
    from types import SimpleNamespace

    from sqlalchemy import update

    from aegisflow.api.blobs import BlobStore
    from aegisflow.db import tables as t
    from aegisflow.delivery.credentials import credential_ref, save_token
    from aegisflow.skills_import import delivery
    from aegisflow.skills_import.cycle import SkillSearchCycle

    projects = [member_project("First"), member_project("Second")]
    refs = [
        bind_repository(project, identity="team/repo" + str(index)) for index, project in enumerate(projects)
    ]
    with engine.begin() as db:
        db.execute(
            update(t.repository_profile)
            .where(t.repository_profile.c.project_id == projects[0])
            .values(token_stored=True, can_read=True, can_push=True, can_open_pr=True)
        )
        db.execute(
            update(t.repository_profile)
            .where(t.repository_profile.c.project_id == projects[1])
            .values(token_stored=True, can_read=True, can_push=True, can_open_pr=True)
        )
    token = "github_" + "pat_" + "x" * 40
    save_token(settings.data_dir, credential_ref(projects[0], refs[0]), token)

    class FakeGitHub:
        @classmethod
        def from_token(cls, value):
            assert value == token
            return cls()

        def repository(self, remote, *, network_read):
            return SimpleNamespace(id=1, can_read=True, can_push=True, can_open_pr=True)

    calls = []

    def fake_delivery(github, remote, base, folder, name, digest, skills, valid):
        assert valid()
        calls.append(remote.name)
        return "https://github.com/team/repo0/pull/1"

    monkeypatch.setattr(delivery, "GitHubClient", FakeGitHub)
    monkeypatch.setattr(delivery, "deliver_many", fake_delivery)
    search_id, etag, _ = make_add_search(client, signed_in, engine, settings)
    order = tuple(reversed(projects)) if failure_first else tuple(projects)
    body = {
        "stages": [next(iter(add_ready.config.prompts))],
        "when": [],
        "asDraft": True,
        "target": {
            "place": "repository",
            "projects": [{"projectId": project, "folder": ""} for project in order],
        },
    }
    headers = signed_in | {"If-Match": etag, "Idempotency-Key": uuid4().hex}
    response = client.post(f"{BASE}/{search_id}/add", json=body, headers=headers)
    assert response.status_code == 200
    worker = SkillSearchCycle(engine, "test-worker", BlobStore(settings.data_dir))
    assert worker.run()
    assert worker.run()
    view = client.get(f"{BASE}/{search_id}").json()
    by_project = {item["projectId"]: item for item in view["deliveries"]}
    assert by_project[projects[0]]["state"] == "open"
    assert by_project[projects[1]]["state"] == "failed"
    assert by_project[projects[1]]["code"] == "credential_missing"
    assert calls == ["repo0"]
    assert client.post(f"{BASE}/{search_id}/add", json=body, headers=headers).json() == response.json()
    assert token not in response.text and token not in str(view) and token not in caplog.text
    with engine.connect() as db:
        audit = db.execute(t.audit_log.select()).mappings().all()
        events = db.execute(t.event.select()).mappings().all()
        drafts = db.execute(t.agent_draft.select()).mappings().all()
    assert token not in str(audit) and token not in str(events)
    added = next(draft["changes"]["data"]["added_skills"] for draft in drafts if draft["state"] == "open")
    assert next(iter(added.values()))["repository"] == {project: "" for project in projects}


def test_repository_add_uses_registry_activation(
    client, signed_in, engine, settings, add_ready, member_project
):
    from sqlalchemy import select

    from aegisflow.db import tables as t

    project = member_project("Example")
    search_id, etag, _ = make_add_search(client, signed_in, engine, settings)
    body = {
        "stages": [next(iter(add_ready.config.prompts))],
        "when": [],
        "asDraft": False,
        "target": {"place": "repository", "projects": [{"projectId": project, "folder": ""}]},
    }
    result = client.post(
        f"{BASE}/{search_id}/add",
        json=body,
        headers=signed_in | {"If-Match": etag, "Idempotency-Key": uuid4().hex},
    )
    assert result.status_code == 200
    assert result.json()["result"] == "pull_requests"
    with engine.connect() as db:
        draft = (
            db.execute(select(t.agent_draft).order_by(t.agent_draft.c.created_at.desc())).mappings().first()
        )
    assert draft is not None
    assert draft["state"] == "activated"
    added = draft["changes"]["data"]["added_skills"]
    assert next(iter(added.values()))["repository"] == {project: ""}


def test_repository_add_keeps_draft_when_release_gate_refuses(
    client, signed_in, app, engine, settings, add_ready, member_project
):
    from sqlalchemy import select

    from aegisflow.db import tables as t

    project = member_project("Gate")
    search_id, etag, _ = make_add_search(client, signed_in, engine, settings)
    app.state.release_host = app.state.release_host.model_copy(update={"commit": "e" * 40})
    body = {
        "stages": [next(iter(add_ready.config.prompts))],
        "when": [],
        "asDraft": False,
        "target": {"place": "repository", "projects": [{"projectId": project, "folder": ""}]},
    }
    result = client.post(
        f"{BASE}/{search_id}/add",
        json=body,
        headers=signed_in | {"If-Match": etag, "Idempotency-Key": uuid4().hex},
    )
    assert result.status_code == 200
    assert result.json()["result"] == "pull_requests"
    with engine.connect() as db:
        assert db.scalar(select(t.agent_draft.c.state)) == "checked"
        assert db.scalar(select(t.evaluation_version.c.revision)) is None


def test_add_skill_creates_draft_with_archive_and_replays(
    client, signed_in, engine, settings, add_ready, member_project
):
    from sqlalchemy import select

    from aegisflow.db import tables as t

    project = member_project("Import")
    stage = next(iter(add_ready.config.prompts))
    search_id, etag, candidate = make_add_search(client, signed_in, engine, settings)
    response = post_add(client, signed_in, search_id, etag, stage, [project], key="repeat-add")
    assert response.status_code == 200, response.text
    assert response.json()["result"] == "draft"
    assert (
        post_add(client, signed_in, search_id, etag, stage, [project], key="repeat-add").json()
        == response.json()
    )
    with engine.connect() as conn:
        draft = conn.execute(select(t.agent_draft)).one()
        assert draft.id == response.json()["draftId"]
        assert draft.changes["data"]["added_skills"]["example"]["archive_digest"] == candidate["digest"]
        assert draft.changes["data"]["added_skills"]["example"]["projects"] == [project]
        assert draft.changes["data"]["added_skills"]["example"]["summary"] == "Imported skill: example"
        event = conn.execute(select(t.event).where(t.event.c.type == "skill_search.add")).one()
        audit = conn.execute(select(t.audit_log).where(t.audit_log.c.action == "skill_search.add")).one()
        assert event.project_id == project
        assert event.payload == audit.detail
        assert event.payload["source"] == candidate["source"]["url"]
        assert event.payload["commit"] == candidate["source"]["commit"]
        assert event.payload["digest"] == candidate["digest"]
        assert event.payload["stages"] == [stage]
        assert event.payload["scope"] == {"place": "aegisflow", "projects": [project]}
        assert "Useful instructions" not in str(event.payload)


def test_add_activates_and_pins_later_requests(
    client, signed_in, engine, settings, add_ready, member_project
):
    from sqlalchemy import select

    from aegisflow.context.agent_versions import load
    from aegisflow.context.skills import select_skills, skill_in_project
    from aegisflow.contracts.artifacts import Stack
    from aegisflow.db import tables as t
    from tests.api.test_requests import create

    project = member_project("Selected")
    other = member_project("Other")
    stage = next(iter(add_ready.config.prompts))
    before = create(client, signed_in, project, draft=True)
    assert before.status_code == 201, before.text
    search_id, etag, _ = make_add_search(client, signed_in, engine, settings)
    result = post_add(client, signed_in, search_id, etag, stage, [project], draft=False, key="activate-add")
    assert result.status_code == 200, result.text
    assert result.json() == {"result": "added", "skill": "example"}
    assert (
        post_add(client, signed_in, search_id, etag, stage, [project], draft=False, key="activate-add").json()
        == result.json()
    )
    after = create(client, signed_in, project, draft=True)
    assert after.status_code == 201, after.text
    other_request = create(client, signed_in, other, draft=True)
    assert other_request.status_code == 201, other_request.text
    with engine.connect() as conn:
        versions = tuple(
            conn.scalars(
                select(t.request.c.agent_version)
                .where(t.request.c.project_id == project)
                .order_by(t.request.c.key)
            )
        )
        assert len(versions) == 2 and versions[0] != versions[1]
        other_version = conn.scalar(select(t.request.c.agent_version).where(t.request.c.project_id == other))
        assert other_version == versions[1]
        old, new = (load(conn, version) for version in versions)
        assert all(skill.id != "example" for skill in old.config.skills)
        skill = next(skill for skill in new.config.skills if skill.id == "example")
        assert skill_in_project(skill, project)
        assert not skill_in_project(skill, other)
        stack = Stack(lang=(), framework=(), ui=(), db=(), test=(), signals=())
        selected_before = select_skills(stage, old.config, stack, None, frozenset(), (), project_id=project)
        selected_after = select_skills(stage, new.config, stack, None, frozenset(), (), project_id=project)
        selected_other = select_skills(stage, new.config, stack, None, frozenset(), (), project_id=other)
        assert "example" not in {item.id for item in selected_before.chosen}
        assert "example" in {item.id for item in selected_after.chosen}
        assert "example" not in {item.id for item in selected_other.chosen}
        assert conn.scalar(select(t.evaluation_version.c.unevaluated)) is True


@pytest.mark.parametrize("mode", ("receipt", "matrix"))
def test_add_refused_by_release_gate_keeps_draft(
    client, signed_in, engine, settings, add_ready, member_project, app, tmp_path, mode
):
    from sqlalchemy import select

    from aegisflow.db import tables as t

    project = member_project("Gate")
    stage = next(iter(add_ready.config.prompts))
    search_id, etag, _ = make_add_search(client, signed_in, engine, settings)
    host = app.state.release_host
    evals_root = app.state.evals_root
    if mode == "receipt":
        app.state.release_host = app.state.release_host.model_copy(update={"commit": "e" * 40})
    else:
        app.state.evals_root = tmp_path / "absent"
    result = post_add(client, signed_in, search_id, etag, stage, [project], draft=False, key="gate-add")
    assert result.status_code == 200, result.text
    assert result.json()["result"] == "draft"
    app.state.release_host = host
    app.state.evals_root = evals_root
    assert (
        post_add(client, signed_in, search_id, etag, stage, [project], draft=False, key="gate-add").json()
        == result.json()
    )
    with engine.connect() as conn:
        assert conn.scalar(select(t.agent_draft.c.state)) == "checked"
        assert conn.scalar(select(t.evaluation_version.c.revision)) is None


def test_add_plugin_only_its_skills_with_collision_name(
    client, signed_in, engine, settings, add_ready, member_project
):
    from sqlalchemy import select

    from aegisflow.context.agent_versions import load
    from aegisflow.db import tables as t
    from aegisflow.skills_import.unpack import SourceFile

    project = member_project("Plugin")
    stage = next(iter(add_ready.config.prompts))
    old_name = add_ready.config.skills[0].id
    files = tuple(
        sorted(
            (
                SourceFile(path=f"skills/{old_name}/SKILL.md", data=b"Instructions one.\n"),
                SourceFile(path="skills/new-skill/SKILL.md", data=b"Instructions two.\n"),
                SourceFile(path="hooks/run.json", data=b"{}"),
                SourceFile(path="commands/command.md", data=b"Not a skill."),
                SourceFile(path=".mcp.json", data=b"{}"),
            ),
            key=lambda f: f.path,
        )
    )
    parts = (
        {"kind": "skill", "name": old_name, "used": True},
        {"kind": "skill", "name": "new-skill", "used": True},
        {"kind": "hook", "name": "run", "used": False},
        {"kind": "command", "name": "command", "used": False},
        {"kind": "mcp", "name": "server", "used": False},
    )
    search_id, etag, _ = make_add_search(
        client, signed_in, engine, settings, kind="plugin", name="bundle", files=files, parts=parts
    )
    result = post_add(client, signed_in, search_id, etag, stage, [project], draft=False)
    assert result.status_code == 200, result.text
    assert result.json() == {"result": "added", "skill": f"bundle-{old_name}"}
    with engine.connect() as conn:
        version = conn.scalar(select(t.evaluation_version.c.subject_version))
        loaded = load(conn, version)
        names = {item.id for item in loaded.config.skills}
        assert {f"bundle-{old_name}", "new-skill"}.issubset(names)
        for name in (f"bundle-{old_name}", "new-skill"):
            root = loaded.skill_roots["added"] / name
            assert (root / "SKILL.md").is_file()
            assert not (root / "hooks").exists()
            assert not (root / ".mcp.json").exists()


def test_add_recovers_after_crash_before_activation(
    client, signed_in, engine, settings, add_ready, member_project, monkeypatch
):
    from sqlalchemy import func, select

    from aegisflow.api import agent_activation
    from aegisflow.db import tables as t

    project = member_project("Crash")
    stage = next(iter(add_ready.config.prompts))
    search_id, etag, _ = make_add_search(client, signed_in, engine, settings)
    original = agent_activation._change

    def crash(*args, **kwargs):
        raise RuntimeError("simulated crash")

    monkeypatch.setattr(agent_activation, "_change", crash)
    first = post_add(client, signed_in, search_id, etag, stage, [project], draft=False, key="crash-add")
    assert first.status_code == 500
    with engine.connect() as conn:
        assert conn.scalar(select(func.count()).select_from(t.agent_draft)) == 1
        assert conn.scalar(select(t.agent_draft.c.state)) == "checked"
        assert conn.scalar(select(t.evaluation_version.c.revision)) is None
    monkeypatch.setattr(agent_activation, "_change", original)
    retry = post_add(client, signed_in, search_id, etag, stage, [project], draft=False, key="crash-add")
    assert retry.json() == {"result": "added", "skill": "example"}, retry.text
    with engine.connect() as conn:
        assert conn.scalar(select(func.count()).select_from(t.agent_draft)) == 1
        assert conn.scalar(select(func.count()).select_from(t.evaluation_version)) == 1


def test_add_rechecks_scan_conditions_revision_and_missing_archive(
    client, signed_in, engine, settings, add_ready, member_project
):
    from sqlalchemy import select, update

    from aegisflow.api.blobs import BlobStore
    from aegisflow.db import tables as t

    project = member_project("Validation")
    stage = next(iter(add_ready.config.prompts))
    search_id, etag, candidate = make_add_search(client, signed_in, engine, settings)
    candidate["findings"] = [{"code": "network", "severity": "danger", "file": None, "line": None}]
    with engine.begin() as conn:
        conn.execute(
            update(t.skill_search).where(t.skill_search.c.id == search_id).values(candidates=[candidate])
        )
    blocked = post_add(client, signed_in, search_id, etag, stage, [project])
    assert blocked.status_code == 409 and blocked.json()["code"] == "dangerous"
    candidate["findings"] = []
    with engine.begin() as conn:
        conn.execute(
            update(t.skill_search).where(t.skill_search.c.id == search_id).values(candidates=[candidate])
        )
    assert (
        post_add(client, signed_in, search_id, '"stale"', stage, [project]).json()["code"] == "stale_revision"
    )
    invalid = client.post(
        f"{BASE}/{search_id}/add",
        json={
            "stages": [stage],
            "when": [{"kind": "request_type", "values": ["unknown"]}],
            "target": {"place": "aegisflow", "projects": [project]},
            "asDraft": True,
        },
        headers=signed_in | {"If-Match": etag, "Idempotency-Key": uuid4().hex},
    )
    assert invalid.status_code == 422
    BlobStore(settings.data_dir)._path(candidate["digest"]).unlink()
    missing = post_add(client, signed_in, search_id, etag, stage, [project])
    assert missing.status_code == 404 and missing.json()["code"] == "not_found"
    with engine.connect() as conn:
        assert conn.scalar(select(t.agent_draft.c.id)) is None
        assert conn.scalar(select(t.event.c.type).where(t.event.c.type == "skill_search.add")) is None


@pytest.mark.parametrize("mode", ("content", "revision"))
def test_add_retry_does_not_approve_an_edited_draft(
    client, signed_in, engine, settings, add_ready, member_project, monkeypatch, mode
):
    from sqlalchemy import select, update

    from aegisflow.api import agent_activation
    from aegisflow.db import tables as t

    project = member_project("Edited")
    stage = next(iter(add_ready.config.prompts))
    search_id, etag, _ = make_add_search(client, signed_in, engine, settings)
    original = agent_activation._change

    def crash(*args, **kwargs):
        raise RuntimeError("simulated crash")

    monkeypatch.setattr(agent_activation, "_change", crash)
    assert (
        post_add(
            client, signed_in, search_id, etag, stage, [project], draft=False, key="edited-add"
        ).status_code
        == 500
    )
    with engine.begin() as conn:
        draft = conn.execute(select(t.agent_draft)).one()
        data = dict(draft.changes)
        changes = dict(data["data"])
        if mode == "content":
            changes["minutes"] = {stage: 3}
        data["data"] = changes
        conn.execute(
            update(t.agent_draft)
            .where(t.agent_draft.c.id == draft.id)
            .values(
                changes=data,
                state="open",
                revision=draft.revision + 1,
                checked_digest=None,
                check_result=None,
            )
        )
    monkeypatch.setattr(agent_activation, "_change", original)
    retry = post_add(client, signed_in, search_id, etag, stage, [project], draft=False, key="edited-add")
    assert retry.json() == {"result": "draft", "draftId": draft.id}
    with engine.connect() as conn:
        assert conn.scalar(select(t.agent_draft.c.state)) == "open"
        assert conn.scalar(select(t.evaluation_version.c.revision)) is None


def test_add_retry_respects_revoked_project_access(
    client, signed_in, engine, settings, add_ready, member_project, monkeypatch, owner
):
    from sqlalchemy import delete, select

    from aegisflow.api import agent_activation
    from aegisflow.db import tables as t

    project = member_project("Revoked")
    stage = next(iter(add_ready.config.prompts))
    search_id, etag, _ = make_add_search(client, signed_in, engine, settings)
    original = agent_activation._change

    def crash(*args, **kwargs):
        raise RuntimeError("simulated crash")

    monkeypatch.setattr(agent_activation, "_change", crash)
    assert (
        post_add(
            client, signed_in, search_id, etag, stage, [project], draft=False, key="revoked-add"
        ).status_code
        == 500
    )
    with engine.begin() as conn:
        conn.execute(
            delete(t.project_member).where(
                t.project_member.c.actor_id == owner, t.project_member.c.project_id == project
            )
        )
    monkeypatch.setattr(agent_activation, "_change", original)
    retry = post_add(client, signed_in, search_id, etag, stage, [project], draft=False, key="revoked-add")
    assert retry.status_code == 200 and retry.json()["result"] == "draft"
    with engine.connect() as conn:
        assert conn.scalar(select(t.agent_draft.c.state)) == "checked"
        assert conn.scalar(select(t.evaluation_version.c.revision)) is None


def test_add_concurrent_same_key_creates_one_activation(
    client, signed_in, engine, settings, add_ready, member_project
):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Barrier

    from sqlalchemy import func, select

    from aegisflow.db import tables as t

    project = member_project("Concurrent")
    stage = next(iter(add_ready.config.prompts))
    search_id, etag, _ = make_add_search(client, signed_in, engine, settings)
    barrier = Barrier(2, timeout=10)

    def submit():
        barrier.wait()
        return post_add(
            client, signed_in, search_id, etag, stage, [project], draft=False, key="concurrent-add"
        )

    with ThreadPoolExecutor(max_workers=2) as pool:
        responses = tuple(pool.map(lambda _: submit(), range(2)))
    assert all(response.status_code == 200 for response in responses)
    assert [response.json() for response in responses] == [{"result": "added", "skill": "example"}] * 2
    with engine.connect() as conn:
        assert conn.scalar(select(func.count()).select_from(t.agent_draft)) == 1
        assert conn.scalar(select(func.count()).select_from(t.evaluation_version)) == 1


def test_add_reconciles_crash_after_activation(
    client, signed_in, engine, settings, add_ready, member_project, monkeypatch
):
    from sqlalchemy import func, select

    from aegisflow.api import agent_activation
    from aegisflow.db import tables as t

    project = member_project("Committed")
    stage = next(iter(add_ready.config.prompts))
    search_id, etag, _ = make_add_search(client, signed_in, engine, settings)
    original = agent_activation._change

    def crash_after(*args, **kwargs):
        original(*args, **kwargs)
        raise RuntimeError("simulated crash")

    monkeypatch.setattr(agent_activation, "_change", crash_after)
    first = post_add(client, signed_in, search_id, etag, stage, [project], draft=False, key="committed-add")
    assert first.status_code == 500
    with engine.connect() as conn:
        assert conn.scalar(select(t.agent_draft.c.state)) == "activated"
        assert conn.scalar(select(func.count()).select_from(t.evaluation_version)) == 1
    monkeypatch.setattr(agent_activation, "_change", original)
    retry = post_add(client, signed_in, search_id, etag, stage, [project], draft=False, key="committed-add")
    assert retry.json() == {"result": "added", "skill": "example"}
    with engine.connect() as conn:
        assert conn.scalar(select(func.count()).select_from(t.agent_draft)) == 1
        assert conn.scalar(select(func.count()).select_from(t.evaluation_version)) == 1


def test_add_keeps_open_draft_when_check_unavailable(
    client, signed_in, engine, settings, add_ready, member_project, monkeypatch
):
    from sqlalchemy import select

    from aegisflow.api import agent_drafts
    from aegisflow.api.errors import ApiError
    from aegisflow.db import tables as t

    project = member_project("Missing snapshot")
    stage = next(iter(add_ready.config.prompts))
    search_id, etag, _ = make_add_search(client, signed_in, engine, settings)

    def unavailable(*args, **kwargs):
        raise ApiError(503, "snapshot_missing", "Unavailable")

    monkeypatch.setattr(agent_drafts, "check_in_registry", unavailable)
    response = post_add(client, signed_in, search_id, etag, stage, [project], draft=False)
    assert response.status_code == 200 and response.json()["result"] == "draft"
    with engine.connect() as conn:
        assert conn.scalar(select(t.agent_draft.c.state)) == "open"
        assert conn.scalar(select(t.evaluation_version.c.revision)) is None


def test_add_rejects_existing_unconfigured_skill_directory(
    client, signed_in, engine, settings, add_ready, member_project, app
):
    from aegisflow.context.agent_bundle import BundleFile

    project = member_project("Existing directory")
    stage = next(iter(add_ready.config.prompts))
    bundle = app.state.agent_bundle
    app.state.agent_bundle = bundle.model_copy(
        update={
            "files": (
                *bundle.files,
                BundleFile(path="skills/added/example/old.txt", encoding="utf-8", data="old"),
            ),
            "skill_root_names": (*bundle.skill_root_names, "added"),
        }
    )
    search_id, etag, _ = make_add_search(client, signed_in, engine, settings)
    preview = client.post(
        f"{BASE}/{search_id}/preview",
        json={
            "stages": [stage],
            "when": [],
            "target": {"place": "aegisflow", "projects": [project]},
        },
        headers=signed_in,
    )
    assert "same_name" in preview.json()["blocked"]
    response = post_add(client, signed_in, search_id, etag, stage, [project])
    assert response.status_code == 409 and response.json()["code"] == "same_name"


def test_add_events_are_batched_for_all_projects(
    client, signed_in, engine, settings, add_ready, member_project, owner
):
    from sqlalchemy import event, select

    from aegisflow.db import tables as t

    projects = (member_project("One"), member_project("Two"))
    stage = next(iter(add_ready.config.prompts))
    search_id, etag, _ = make_add_search(client, signed_in, engine, settings)
    updates = []

    def observe(conn, cursor, statement, parameters, context, many):
        if statement.lstrip().lower().startswith("update stream_counter"):
            updates.append(statement)

    event.listen(engine, "before_cursor_execute", observe)
    try:
        response = post_add(client, signed_in, search_id, etag, stage, "all")
    finally:
        event.remove(engine, "before_cursor_execute", observe)
    assert response.status_code == 200, response.text
    assert len(updates) == 1
    with engine.connect() as conn:
        rows = conn.execute(select(t.event).where(t.event.c.type == "skill_search.add")).all()
        assert {row.project_id for row in rows} == set(projects)
        assert all(row.payload["scope"] == {"place": "aegisflow", "projects": "all"} for row in rows)
        sequences = dict(
            conn.execute(select(t.stream_counter.c.project_id, t.stream_counter.c.last_seq)).all()
        )
        assert all(row.actor_id == owner and row.stream_seq == sequences[row.project_id] for row in rows)


def test_plugin_collision_keeps_skill_name_when_plugin_name_is_long():
    from types import SimpleNamespace

    from aegisflow.api.skill_searches import _skill_names

    candidate = {
        "kind": "plugin",
        "name": "p" * 128,
        "parts": [{"kind": "skill", "name": "existing", "used": True}],
    }
    names = _skill_names(candidate, (SimpleNamespace(id="existing"),), rename=True)
    assert names[0].endswith("-existing")
    assert len(names[0]) <= 128


def test_community_command_preconditions_idempotency_and_ticket_isolation(
    client, signed_in, engine, settings, add_ready
):
    search_id, etag, _ = make_add_search(client, signed_in, engine, settings)
    path = f"{BASE}/{search_id}/community"
    key = uuid4().hex
    headers = signed_in | {"Idempotency-Key": key}
    assert client.post(path, headers=headers).status_code == 428
    assert client.post(path, headers=headers | {"If-Match": '"old"'}).status_code == 412
    before = client.get(f"{BASE}/{search_id}").json()
    headers |= {"If-Match": etag}
    assert client.post(path, headers=headers).status_code == 202
    assert client.post(path, headers=headers).status_code == 202
    after = client.get(f"{BASE}/{search_id}").json()
    assert after["community"] == {"state": "running", "code": None, "items": []}
    assert after["ticket"] == before["ticket"]
    assert (
        client.post(
            path, headers=signed_in | {"Idempotency-Key": uuid4().hex, "If-Match": after["etag"]}
        ).status_code
        == 409
    )


def test_community_cycle_finishes_and_preserves_ticket(
    client, signed_in, engine, settings, add_ready, monkeypatch
):
    from aegisflow.api.blobs import BlobStore
    from aegisflow.skills_import import community_cycle
    from aegisflow.skills_import.community import CommunityPost
    from aegisflow.skills_import.community_runner import CommunityResult
    from aegisflow.skills_import.cycle import SkillSearchCycle

    identity, etag, _ = make_add_search(client, signed_in, engine, settings)
    before = client.get(f"{BASE}/{identity}").json()
    assert (
        client.post(
            f"{BASE}/{identity}/community",
            headers=signed_in | {"If-Match": etag, "Idempotency-Key": uuid4().hex},
        ).status_code
        == 202
    )
    calls = []

    def fake(docker, name, repository, *, data_dir, stop):
        calls.append((name, repository))
        return CommunityResult(
            code="ok",
            items=(CommunityPost(source="github", title="Post", link="https://github.com/a/b/issues/1"),),
        )

    monkeypatch.setattr(community_cycle, "run", fake)
    assert SkillSearchCycle(engine, "worker", BlobStore(settings.data_dir), docker=object()).run()
    after = client.get(f"{BASE}/{identity}").json()
    assert calls == [("example", "example/repo")]
    assert after["community"]["state"] == "ready"
    assert after["community"]["items"][0]["title"] == "Post"
    assert after["ticket"] == before["ticket"]


def test_community_failure_restart_and_lease_fence(
    client, signed_in, engine, settings, add_ready, monkeypatch
):
    from sqlalchemy import select, update

    from aegisflow.api.blobs import BlobStore
    from aegisflow.db import tables as t
    from aegisflow.skills_import import community_cycle
    from aegisflow.skills_import.community_runner import CommunityResult
    from aegisflow.skills_import.cycle import SkillSearchCycle

    identity, etag, _ = make_add_search(client, signed_in, engine, settings)
    path = f"{BASE}/{identity}/community"
    assert (
        client.post(path, headers=signed_in | {"If-Match": etag, "Idempotency-Key": uuid4().hex}).status_code
        == 202
    )
    worker = SkillSearchCycle(engine, "worker", BlobStore(settings.data_dir), docker=object())
    monkeypatch.setattr(community_cycle, "run", lambda *args, **kwargs: CommunityResult(code="timeout"))
    assert worker.run()
    failed = client.get(f"{BASE}/{identity}").json()
    assert failed["community"] == {"state": "failed", "code": "timeout", "items": []}
    assert failed["ticket"] is not None
    assert (
        client.post(
            path, headers=signed_in | {"If-Match": failed["etag"], "Idempotency-Key": uuid4().hex}
        ).status_code
        == 202
    )

    def lose_fence(*args, **kwargs):
        with engine.begin() as conn:
            conn.execute(
                update(t.skill_search)
                .where(t.skill_search.c.id == identity)
                .values(
                    community_fence=t.skill_search.c.community_fence + 1,
                    community_owner=None,
                    community_expires_at=None,
                )
            )
        return CommunityResult(code="ok")

    monkeypatch.setattr(community_cycle, "run", lose_fence)
    assert worker.run()
    with engine.connect() as conn:
        row = conn.execute(select(t.skill_search).where(t.skill_search.c.id == identity)).mappings().one()
    assert row["community"]["state"] == "running"
    monkeypatch.setattr(community_cycle, "run", lambda *args, **kwargs: CommunityResult(code="ok"))
    assert worker.run()
    assert client.get(f"{BASE}/{identity}").json()["community"] == {
        "state": "ready",
        "code": None,
        "items": [],
    }


def test_community_cancel_stops_worker_and_allows_restart(
    client, signed_in, engine, settings, add_ready, monkeypatch
):
    from threading import Event, Thread

    from aegisflow.api.blobs import BlobStore
    from aegisflow.skills_import import community_cycle
    from aegisflow.skills_import.community_runner import CommunityResult
    from aegisflow.skills_import.cycle import SkillSearchCycle

    identity, etag, _ = make_add_search(client, signed_in, engine, settings)
    path = f"{BASE}/{identity}/community"
    assert (
        client.post(path, headers=signed_in | {"If-Match": etag, "Idempotency-Key": uuid4().hex}).status_code
        == 202
    )
    started, stopped = Event(), Event()

    def running(*args, stop, **kwargs):
        started.set()
        if stop.wait(5):
            stopped.set()
        return CommunityResult(code="stopped")

    monkeypatch.setattr(community_cycle, "run", running)
    worker = SkillSearchCycle(engine, "worker", BlobStore(settings.data_dir), docker=object())
    thread = Thread(target=worker.run)
    thread.start()
    assert started.wait(5)
    current = client.get(f"{BASE}/{identity}").json()
    headers = signed_in | {"If-Match": current["etag"], "Idempotency-Key": uuid4().hex}
    assert client.post(path + "/cancel", headers=headers).status_code == 202
    assert client.post(path + "/cancel", headers=headers).status_code == 202
    thread.join(7)
    assert stopped.is_set() and not thread.is_alive()
    current = client.get(f"{BASE}/{identity}").json()
    assert current["community"]["state"] == "idle"
    assert current["ticket"] is not None
    assert (
        client.post(
            path, headers=signed_in | {"If-Match": current["etag"], "Idempotency-Key": uuid4().hex}
        ).status_code
        == 202
    )
