from sqlalchemy import insert, select

from aegisflow.api.blobs import BlobStore
from aegisflow.db import tables as t


def test_context_routes_require_session(client):
    assert client.get("/api/v1/agents").status_code == 401
    assert client.get("/api/v1/projects/p/stage-runs/r/context").status_code == 401
    assert client.get("/api/v1/projects/p/stage-runs/r/attempts/1/outputs/a").status_code == 401


def test_tool_output_access_and_integrity(
    client, signed_in, member_project, make_project, seed_gate, engine, settings
):
    project = member_project("Context")
    hidden = make_project("Hidden context")
    seed_gate(project)
    seed_gate(hidden)
    with engine.begin() as conn:
        attempt = conn.execute(select(t.attempt).where(t.attempt.c.project_id == project)).first()
        foreign = conn.execute(select(t.attempt).where(t.attempt.c.project_id == hidden)).first()
        digest = BlobStore(settings.data_dir).write(b"output")
        conn.execute(
            insert(t.tool_output).values(
                project_id=project, attempt_id=attempt.id, sha256=digest, size_bytes=6
            )
        )
    base = f"/api/v1/projects/{project}/stage-runs/{attempt.stage_run_id}/attempts"
    path = f"{base}/{attempt.generation}/outputs/{digest}"
    response = client.get(path)
    assert response.status_code == 200
    assert response.content == b"output"
    assert response.headers["content-type"] == "text/plain; charset=utf-8"
    assert response.headers["x-content-type-options"] == "nosniff"
    assert response.headers["content-disposition"].startswith("attachment;")
    missing = client.get(f"{base}/{attempt.generation + 1}/outputs/{digest}")
    other = client.get(
        f"/api/v1/projects/{project}/stage-runs/{foreign.stage_run_id}/attempts/{foreign.generation}/outputs/{digest}"
    )
    assert missing.status_code == other.status_code == 404
    assert {k: v for k, v in missing.json().items() if k != "trace_id"} == {
        k: v for k, v in other.json().items() if k != "trace_id"
    }
    blob = settings.data_dir / "sha256" / digest[:2] / digest
    blob.chmod(0o600)
    blob.write_bytes(b"broken")
    corrupt = client.get(path)
    assert corrupt.status_code == 409
    assert corrupt.json()["code"] == "artifact_corrupt"


def test_agents_registry_is_cached_and_reports_unavailable_config(client, signed_in, app, monkeypatch):
    response = client.get("/api/v1/agents")
    assert response.status_code == 200
    body = response.json()
    assert len(body["stages"]) == len(app.state.registry.stages)
    assert body["unsupported"] == ["graphify", "mcp", "conversation_compression"]
    assert all("permissions" in stage and "skills" in stage for stage in body["stages"])
    monkeypatch.setattr(app.state, "context_config", None)
    unavailable = client.get("/api/v1/agents")
    assert unavailable.status_code == 503
    assert unavailable.json()["code"] == "context_config_unavailable"


def test_context_trace_exposes_only_metadata(client, signed_in, member_project, seed_gate, engine):
    project = member_project("Trace")
    seed_gate(project)
    with engine.begin() as conn:
        attempt = conn.execute(select(t.attempt).where(t.attempt.c.project_id == project)).first()
        stage = conn.execute(select(t.stage_run).where(t.stage_run.c.id == attempt.stage_run_id)).first()
        digest = "a" * 64
        conn.execute(
            insert(t.context_manifest).values(
                project_id=project,
                attempt_id=attempt.id,
                request_id=attempt.request_id,
                stage_run_id=attempt.stage_run_id,
                stage_id=stage.stage_id,
                policy_epoch=1,
                status="blocked",
                reason="rule_unavailable",
                base_sha="b" * 40,
                config_digest=digest,
                manifest_digest=digest,
                pack_sha256=digest,
                prompt_digest=None,
                estimated_tokens=1,
                window_tokens=100,
                manifest={
                    "blocked_items": ["rule.md"],
                    "code_map_reason": "not_ready",
                    "rules": [
                        {"path": "rules.md", "start": 1, "end": 2, "reason": "required", "required": True}
                    ],
                    "skills": [{"id": "skill", "source": "repo", "reason": "selected"}],
                    "skipped": [{"kind": "skill", "id": "other", "reason": "unavailable"}],
                    "missing_skills": [],
                    "tools": [],
                    "commands": "none",
                    "network": "none",
                    "write": "none",
                    "model_tier": None,
                    "cli": None,
                    "content": "marker-private",
                },
                parts=[{"name": "source", "kind": "file", "required": True, "tokens": 7}],
                dropped=["optional"],
            )
        )
    with engine.begin() as conn:
        for digest_char in ("c", "d"):
            conn.execute(
                insert(t.tool_output).values(
                    project_id=project, attempt_id=attempt.id, sha256=digest_char * 64, size_bytes=2
                )
            )
    response = client.get(f"/api/v1/projects/{project}/stage-runs/{attempt.stage_run_id}/context")
    assert response.status_code == 200
    entry = response.json()["attempts"][0]
    assert entry["parts"] == [{"name": "source", "kind": "file", "required": True, "tokens": 7}]
    assert entry["rules"] == [
        {"path": "rules.md", "start": 1, "end": 2, "reason": "required", "required": True}
    ]
    assert entry["skills"] == [{"id": "skill", "source": "repo", "reason": "selected"}]
    assert entry["skipped"] == [{"kind": "skill", "id": "other", "reason": "unavailable"}]
    assert entry["dropped"] == ["optional"]
    assert entry["outputs"] == [{"sha256": c * 64, "size": 2} for c in ("c", "d")]
    assert entry["status"] == "blocked"
    assert entry["codeMapReason"] == "not_ready"
    assert entry["blockedItems"] == ["rule.md"]
    assert entry["inputTokens"] is None and entry["outputTokens"] is None
    assert entry["knowledge"] == []
    assert entry["library"] == []
    assert entry["libraryOmitted"] == []
    assert entry["baseSha"] == "b" * 12 and entry["manifestDigest"] == digest[:12]
    assert "marker-private" not in response.text
    with engine.begin() as conn:
        conn.execute(
            insert(t.usage_record).values(
                project_id=project,
                id="call",
                attempt_id=attempt.id,
                provider="provider",
                source_namespace="source",
                provider_call_id="call",
                payload={"input_total": 13, "output_total": 7},
            )
        )
    entry = client.get(f"/api/v1/projects/{project}/stage-runs/{attempt.stage_run_id}/context").json()[
        "attempts"
    ][0]
    assert entry["inputTokens"] == 13 and entry["outputTokens"] == 7


def test_registry_preserves_order_and_cli_configuration(client, signed_in, app):
    stages = client.get("/api/v1/agents").json()["stages"]
    assert [s["id"] for s in stages] == list(app.state.registry.stages)
    for item in stages:
        stage = app.state.registry.stages[item["id"]]
        assert item["cli"] == (stage.cli.model_dump(mode="json") if stage.cli else None)
        for skill in item["skills"]:
            config = next(s for s in app.state.context_config.skills if s.id == skill["id"])
            condition = config.when.get(item["id"])
            assert skill["conditions"] == (condition.model_dump(mode="json") if condition else None)


def test_context_access_same_missing_response(
    client, signed_in, member_project, make_project, seed_gate, engine
):
    project = member_project("Visible")
    hidden = make_project("Hidden")
    seed_gate(project)
    seed_gate(hidden)
    with engine.connect() as conn:
        attempt = conn.execute(select(t.attempt).where(t.attempt.c.project_id == project)).first()
        foreign = conn.execute(select(t.attempt).where(t.attempt.c.project_id == hidden)).first()
    for suffix in ("context", "attempts/1/outputs/" + "a" * 64):
        paths = [
            f"/api/v1/projects/{project}/stage-runs/missing/{suffix}",
            f"/api/v1/projects/{project}/stage-runs/{foreign.stage_run_id}/{suffix}",
            f"/api/v1/projects/{hidden}/stage-runs/{attempt.stage_run_id}/{suffix}",
        ]
        responses = [client.get(path) for path in paths]
        assert all(r.status_code == 404 for r in responses)
        assert len({str({k: v for k, v in r.json().items() if k != "trace_id"}) for r in responses}) == 1


def test_context_get_does_not_write(client, signed_in, member_project, seed_gate, engine):
    from sqlalchemy import func

    project = member_project("Read only")
    seed_gate(project)
    tables = (t.attempt, t.stage_run, t.event, t.usage_record)
    with engine.connect() as conn:
        run = conn.scalar(select(t.stage_run.c.id).where(t.stage_run.c.project_id == project))
        before = [conn.scalar(select(func.count()).select_from(table)) for table in tables]
    assert client.get(f"/api/v1/projects/{project}/stage-runs/{run}/context").status_code == 200
    with engine.connect() as conn:
        assert [conn.scalar(select(func.count()).select_from(table)) for table in tables] == before


def test_blocked_fund_uses_latest_event_and_clears(client, signed_in, member_project, make_request, engine):
    from sqlalchemy import update

    from aegisflow.events import append_event

    project = member_project("Budget")
    request = make_request(project, status="blocked", blocked_reason="budget")
    path = f"/api/v1/projects/{project}/requests?limit=20"

    def fund():
        rows = client.get(path).json()["items"]
        return next(r for r in rows if r["data"]["request_id"] == request)["blockedFund"]

    assert fund() is None
    with engine.begin() as conn:
        append_event(conn, project, "request.blocked", {"requestId": request, "fund": "stage"}, actor_id=None)
    assert fund() == "stage"
    with engine.begin() as conn:
        append_event(conn, project, "request.blocked", {"requestId": request}, actor_id=None)
    assert fund() is None
    with engine.begin() as conn:
        append_event(
            conn, project, "request.blocked", {"requestId": request, "fund": "request"}, actor_id=None
        )
        conn.execute(
            update(t.request).where(t.request.c.id == request).values(status="running", blocked_reason=None)
        )
    assert fund() is None


def test_context_newest_twenty_attempts(client, signed_in, member_project, seed_gate, engine):
    project = member_project("Attempts")
    seed_gate(project)
    with engine.begin() as conn:
        attempt = conn.execute(select(t.attempt).where(t.attempt.c.project_id == project)).first()
        for number in range(2, 22):
            conn.execute(
                insert(t.attempt).values(
                    project_id=project,
                    id=f"attempt-{number}",
                    stage_run_id=attempt.stage_run_id,
                    request_id=attempt.request_id,
                    generation=number,
                    policy_epoch=1,
                )
            )
    response = client.get(f"/api/v1/projects/{project}/stage-runs/{attempt.stage_run_id}/context")
    assert response.status_code == 200
    assert [a["number"] for a in response.json()["attempts"]] == list(range(21, 1, -1))


def test_output_size_limit(client, signed_in, member_project, seed_gate, engine, settings):
    project = member_project("Output limit")
    seed_gate(project)
    store = BlobStore(settings.data_dir)
    data = b"x" * (8 * 1024 * 1024)
    good, large = store.write(data), store.write(data + b"x")
    with engine.begin() as conn:
        attempt = conn.execute(select(t.attempt).where(t.attempt.c.project_id == project)).first()
        for digest, size in ((good, len(data)), (large, len(data) + 1)):
            conn.execute(
                insert(t.tool_output).values(
                    project_id=project, attempt_id=attempt.id, sha256=digest, size_bytes=size
                )
            )
    base = (
        f"/api/v1/projects/{project}/stage-runs/{attempt.stage_run_id}/attempts/{attempt.generation}/outputs"
    )
    response = client.get(f"{base}/{good}")
    assert response.status_code == 200 and response.content == data
    response = client.get(f"{base}/{large}")
    assert response.status_code == 409 and response.json()["code"] == "artifact_corrupt"


def test_context_trace_lists_the_passages_of_the_manifest(
    client, signed_in, member_project, seed_gate, engine
):
    project = member_project("Passages")
    seed_gate(project)
    shared_source, own_source = "s" * 32, "o" * 32
    with engine.begin() as conn:
        owner_id = conn.scalar(select(t.actor.c.id).where(t.actor.c.kind == "owner"))
        for source_id, scope in ((shared_source, None), (own_source, project)):
            conn.execute(
                insert(t.knowledge_source).values(
                    id=source_id,
                    project_id=scope,
                    key=source_id,
                    kind="corpus",
                    owner_id=owner_id,
                    stacks=["python"],
                )
            )
        attempt = conn.execute(select(t.attempt).where(t.attempt.c.project_id == project)).first()
        stage_id = conn.scalar(select(t.stage_run.c.stage_id).where(t.stage_run.c.id == attempt.stage_run_id))
    path = f"/api/v1/projects/{project}/stage-runs/{attempt.stage_run_id}/context"
    references = [
        {"source_id": own_source, "version": 2, "digest": "a" * 64, "score": 1.5},
        {"source_id": shared_source, "version": 1, "digest": "b" * 64, "score": 0.5, "skipped": "window"},
    ]
    values = dict(
        project_id=project,
        attempt_id=attempt.id,
        request_id=attempt.request_id,
        stage_run_id=attempt.stage_run_id,
        stage_id=stage_id,
        policy_epoch=1,
        config_digest="d" * 64,
        pack_sha256="d" * 64,
        prompt_digest="d" * 64,
        status="compiled",
        base_sha="b" * 40,
        manifest_digest="e" * 64,
        estimated_tokens=1,
        window_tokens=10,
        parts=[],
        dropped=[],
    )
    with engine.begin() as conn:
        conn.execute(insert(t.context_manifest).values(**values, manifest={"knowledge": references}))
    assert client.get(path).json()["attempts"][0]["knowledge"] == [
        {
            "sourceId": own_source,
            "version": 2,
            "digest": "a" * 64,
            "skipped": None,
            "shared": False,
        },
        {
            "sourceId": shared_source,
            "version": 1,
            "digest": "b" * 64,
            "skipped": "window",
            "shared": True,
        },
    ]


def test_trace_library_reflects_rights_revocation(
    client, signed_in, member_project, seed_gate, engine, owner
):
    project = member_project("Library trace")
    seed_gate(project)
    release, item_digest, source = "a" * 64, "b" * 64, "c" * 64
    with engine.begin() as conn:
        attempt = conn.execute(select(t.attempt).where(t.attempt.c.project_id == project)).first()
        stage = conn.execute(select(t.stage_run).where(t.stage_run.c.id == attempt.stage_run_id)).first()
        conn.execute(
            insert(t.library_release).values(
                digest=release,
                version="r1",
                content={"files": {}},
                state="draft",
                revision=1,
                created_by=owner,
            )
        )
        conn.execute(
            insert(t.library_item).values(
                release_digest=release,
                item_id="rule-one",
                item_digest=item_digest,
                kind="rule",
                source_digests=[source],
                parent_digests=[],
            )
        )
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
                config_digest=release,
                manifest_digest=release,
                pack_sha256=release,
                prompt_digest=release,
                estimated_tokens=1,
                window_tokens=100,
                parts=[],
                dropped=[],
                manifest={
                    "library": [
                        {
                            "release_digest": release,
                            "item_id": "rule-one",
                            "item_digest": item_digest,
                            "kind": "rule",
                            "scopes": [{"path": ".", "stack_id": "typescript", "versions": {}}],
                            "tokens": 7,
                            "outdated": True,
                        }
                    ],
                    "library_omitted": [{"id": "other", "reason": "budget", "scopes": []}],
                },
            )
        )
    url = f"/api/v1/projects/{project}/stage-runs/{attempt.stage_run_id}/context"
    before = client.get(url).json()["attempts"][0]
    assert before["library"][0]["revokedRights"] is False
    assert before["library"][0]["version"] == "r1"
    assert before["library"][0]["outdated"] is True
    assert before["libraryOmitted"] == [{"id": "other", "reason": "budget"}]
    with engine.begin() as conn:
        conn.execute(
            insert(t.library_revocation).values(
                source_digest=source, reason="rights", revision=1, actor_id=owner
            )
        )
    after = client.get(url).json()["attempts"][0]
    assert after["library"][0]["revokedRights"] is True
