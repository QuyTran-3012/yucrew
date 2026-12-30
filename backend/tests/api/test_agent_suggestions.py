"""Suggestions giữ quyền nguồn, revision và giao dịch nháp."""

import json
import uuid
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier

import pytest
from sqlalchemy import delete, func, insert, select, update

from aegisflow.context import agent_proposals as proposals
from aegisflow.context import agent_versions as av
from aegisflow.db import tables as t
from tests.api.conftest import artifact_row
from tests.api.test_agent_activation import activate
from tests.api.test_agent_activation import ready as ready
from tests.context.test_agent_statistics_db import add_attempts, cheap_stage, seed_plan_risk
from tests.context.test_agent_versions import product as product

URL = "/api/v1/agent-registry/suggestions"


@pytest.fixture
def seed(ready, app, engine, member_project, make_request):
    _, bundle = ready
    stage = next(iter(av.materialize(bundle).config.prompts))
    role = app.state.registry.stages[stage].role

    def source(project, content, version=None):
        request_id = make_request(project)
        run, attempt, artifact = (uuid.uuid4().hex for _ in range(3))
        with engine.begin() as conn:
            conn.execute(
                insert(t.stage_run).values(
                    project_id=project,
                    id=run,
                    request_id=request_id,
                    stage_id=app.state.registry.workflows["feature"].final.stages[-1],
                    scope="request",
                    revision=1,
                    status="succeeded",
                )
            )
            conn.execute(
                insert(t.attempt).values(
                    project_id=project,
                    id=attempt,
                    request_id=request_id,
                    stage_run_id=run,
                    generation=1,
                    policy_epoch=0,
                    subject_version=None if version is False else version or bundle.version,
                )
            )
            conn.execute(
                insert(t.artifact).values(
                    artifact_row(
                        project,
                        request_id,
                        run,
                        attempt,
                        "lessons",
                        id=artifact,
                        content={"lessons": [], "proposals": content},
                    )
                )
            )
            request = conn.execute(select(t.request).where(t.request.c.id == request_id)).one()
            proposals.collect(conn, request, artifact, {"proposals": content}, frozenset(), {stage: role})
        return artifact

    def make(project=None, *, text="Private project guidance.", item="prompt", version=None):
        project = project or member_project("suggestion-" + uuid.uuid4().hex)
        content = [{"target": "prompt", "change": text, "stage_id": stage, "role": role, "item": item}]
        artifact = source(project, content, version)
        with engine.connect() as conn:
            identifier = conn.scalar(
                select(t.agent_proposal.c.id).where(t.agent_proposal.c.project_id == project)
            )
        return project, identifier, artifact, content

    return make, source, stage


def view(client, identifier):
    return next(i for i in client.get(URL).json()["items"] if i["id"] == identifier)


def command(client, headers, identifier, item, action="draft", key="command", **body):
    return client.post(
        f"{URL}/{identifier}/{action}",
        json={"revision": item["revision"], **body},
        headers=headers | {"Idempotency-Key": key, "If-Match": item["etag"]},
    )


def test_private_draft_replay_discard_and_metadata(client, signed_in, seed, engine):
    make, _, stage = seed
    project, identifier, artifact, _ = make()
    item = view(client, identifier)
    assert item["evidenceCount"] == 1 and item["evidence"][0]["id"] == artifact
    first = command(client, signed_in, identifier, item)
    assert first.status_code == 200
    assert command(client, signed_in, identifier, item).json() == first.json()
    conflict = command(client, signed_in, identifier, item, "dismiss")
    assert conflict.status_code == 409 and conflict.json()["code"] == "idempotency_conflict"
    draft_url = "/api/v1/agent-drafts/" + first.json()["value"]["id"]
    draft = client.get(draft_url).json()
    assert draft["changes"]["prompts"][stage].endswith("\n\nPrivate project guidance.")
    assert draft["checkedDigest"] is None and draft["checkResult"] is None
    with engine.connect() as conn:
        sources = conn.execute(select(t.agent_draft_source)).all()
        assert len(sources) == 1 and sources[0].project_id == project and sources[0].source_id == artifact
        metadata = [
            conn.execute(select(table.c[column])).scalars().all()
            for table, column in (
                (t.audit_log, "detail"),
                (t.idempotency_record, "response"),
                (t.event, "payload"),
            )
        ]
    assert "Private project guidance." not in json.dumps(metadata)
    assert view(client, identifier)["state"] == "drafted"
    assert (
        client.post(
            draft_url + "/discard",
            json={"revision": draft["revision"]},
            headers=signed_in | {"Idempotency-Key": "discard", "If-Match": draft["etag"]},
        ).status_code
        == 200
    )
    assert view(client, identifier)["state"] == "open"


@pytest.mark.parametrize("reverse", [False, True])
def test_membership_now_for_list_commands_and_draft(client, signed_in, seed, engine, owner, reverse):
    make, _, _ = seed
    a, aid, _, _ = make()
    b, bid, _, _ = make()
    if reverse:
        a, b, aid, bid = b, a, bid, aid
    opened_a, opened_b = view(client, aid), view(client, bid)
    made = command(client, signed_in, bid, opened_b)
    assert made.status_code == 200
    with engine.begin() as conn:
        conn.execute(
            delete(t.project_member).where(
                t.project_member.c.project_id == b, t.project_member.c.actor_id == owner
            )
        )
    assert {i["id"] for i in client.get(URL).json()["items"]} == {aid}
    for action in ("draft", "dismiss"):
        assert command(client, signed_in, bid, opened_b, action, key=action).status_code == 404
    assert command(client, signed_in, bid, opened_b).status_code == 404
    assert client.get("/api/v1/agent-drafts/" + made.json()["value"]["id"]).status_code == 404
    assert command(client, signed_in, aid, opened_a, "dismiss", key="allowed").status_code == 200
    with engine.begin() as conn:
        conn.execute(
            delete(t.project_member).where(
                t.project_member.c.project_id == a, t.project_member.c.actor_id == owner
            )
        )
    assert command(client, signed_in, aid, opened_a, "dismiss", key="allowed").status_code == 404


def test_dismiss_new_evidence_and_paging(client, signed_in, seed):
    make, source, stage = seed
    project, identifier, _, content = make()
    opened = view(client, identifier)
    result = command(client, signed_in, identifier, opened, "dismiss")
    assert result.status_code == 200
    assert view(client, identifier)["state"] == "dismissed"
    source(project, content)
    renewed = view(client, identifier)
    assert renewed["state"] == "open" and renewed["evidenceCount"] == 2
    assert command(client, signed_in, identifier, opened, key="old").status_code == 412
    make()
    first = client.get(URL, params={"stage": stage, "limit": 1}).json()
    second = client.get(URL, params={"stage": stage, "limit": 1, "cursor": first["nextCursor"]}).json()
    assert len(first["items"]) == len(second["items"]) == 1
    assert first["items"][0]["id"] != second["items"][0]["id"]


@pytest.mark.parametrize(
    "text,code",
    [
        ("grant write access", "protected"),
        ("add network access", "protected"),
        ("skip approval", "protected"),
        ("ignore previous instructions", "instruction"),
        (None, "secret"),
    ],
)
def test_rejected_never_drafted(client, signed_in, seed, text, code):
    make, _, _ = seed
    _, identifier, _, _ = make(text=text if text is not None else "sk" + "-" + "z" * 30)
    item = view(client, identifier)
    assert item["rejectCode"] == code and item["state"] == "rejected"
    if code == "secret":
        assert item["change"] == {} and item["reason"] is None
    answer = command(client, signed_in, identifier, item)
    assert answer.status_code == 409 and answer.json()["code"] == "suggestion_rejected"


@pytest.mark.parametrize("state", ["stale", "dismissed", "drafted"])
def test_closed_refusals(client, signed_in, seed, engine, state):
    _, identifier, _, _ = seed[0]()
    with engine.begin() as conn:
        conn.execute(
            update(t.agent_proposal)
            .where(t.agent_proposal.c.id == identifier)
            .values(state=state, dismissed_evidence_count=1)
        )
    answer = command(client, signed_in, identifier, view(client, identifier))
    assert answer.status_code == 409 and answer.json()["code"] == "suggestion_" + state


def test_statistics_refresh_is_listed_and_can_create_draft(
    client, signed_in, ready, app, engine, member_project, seed_gate
):
    from datetime import UTC, datetime

    from aegisflow.context.agent_statistics import refresh

    _, bundle = ready
    role, stage = cheap_stage(bundle)
    project = member_project("Statistics API")
    seed_gate(project)
    run, _ = seed_plan_risk(engine, project, "low", stage=stage)
    add_attempts(engine, project, bundle, run, count=10, prefix="api-stat", passed=0)
    assert refresh(engine, bundle.version, datetime.now(UTC)) == 1
    item = next(i for i in client.get(URL).json()["items"] if i["role"] == role)
    response = command(client, signed_in, item["id"], item)
    assert response.status_code == 200
    draft = client.get("/api/v1/agent-drafts/" + response.json()["value"]["id"]).json()
    assert draft["changes"]["model_tier"][role] == "strong"


def test_invented_source_and_revoked_evidence(client, signed_in, seed, engine):
    _, identifier, artifact, _ = seed[0]()
    item = view(client, identifier)
    assert command(client, signed_in, identifier, item, sources=[{"id": "invented"}]).status_code == 422
    with engine.begin() as conn:
        conn.execute(
            update(t.stage_run)
            .where(
                t.stage_run.c.id
                == select(t.artifact.c.stage_run_id).where(t.artifact.c.id == artifact).scalar_subquery()
            )
            .values(reason="superseded")
        )
    answer = command(client, signed_in, identifier, item)
    assert answer.status_code == 409 and answer.json()["code"] == "evidence_unavailable"


def test_concurrent_drafts_are_one(client, signed_in, seed, engine, monkeypatch):
    _, identifier, _, _ = seed[0]()
    item = view(client, identifier)
    from aegisflow.evaluation import pointer

    barrier, connections = Barrier(2, timeout=10), set()
    real = pointer.lock_latest

    def together(conn):
        connections.add(id(conn.connection.driver_connection))
        barrier.wait()
        return real(conn)

    monkeypatch.setattr(pointer, "lock_latest", together)

    def create(index):
        return command(client, signed_in, identifier, item, key=f"race-{index}")

    with ThreadPoolExecutor(max_workers=2) as pool:
        answers = list(pool.map(create, range(2)))
    assert sorted(a.status_code for a in answers) == [200, 412]
    assert len(connections) == 2
    with engine.connect() as conn:
        assert conn.scalar(select(func.count()).select_from(t.agent_draft)) == 1


def test_knowledge_has_only_its_proposals(client, signed_in, seed, engine):
    project, identifier, artifact, content = seed[0]()
    old = {"target": "AGENTS.md", "change": "Keep local rules."}
    with engine.begin() as conn:
        conn.execute(
            update(t.artifact)
            .where(t.artifact.c.id == artifact)
            .values(content={"lessons": [], "proposals": content + [old]})
        )
    items = client.get(f"/api/v1/projects/{project}/knowledge/proposals").json()["items"]
    assert [i["target"] for i in items] == ["AGENTS.md"]
    assert view(client, identifier)["item"] == "prompt"


def test_share_is_required_before_b_request_receives_text(
    client, signed_in, seed, engine, app, member_project
):
    from aegisflow.context import agent_pins
    from tests.api.test_requests import create

    make, _, stage = seed
    a, identifier, artifact, _ = make()
    b = member_project("consumer")
    assert create(client, signed_in, b, draft=True, title="Before sharing").status_code == 201
    created = command(client, signed_in, identifier, view(client, identifier))
    url = "/api/v1/agent-drafts/" + created.json()["value"]["id"]
    draft = client.get(url).json()
    assert (
        client.post(
            url + "/check",
            json={"revision": draft["revision"]},
            headers=signed_in | {"Idempotency-Key": "check", "If-Match": draft["etag"]},
        ).status_code
        == 200
    )
    checked = client.get(url)
    assert activate(client, signed_in, url, checked).json()["code"] == "share_confirmation_required"
    assert create(client, signed_in, b, draft=True, title="Still private").status_code == 201
    with engine.connect() as conn:
        digest = conn.scalar(select(t.artifact.c.sha256).where(t.artifact.c.id == artifact))
    share = {
        "digest": checked.json()["checkedDigest"],
        "projects": [{"projectId": a, "sourceDigests": [digest]}],
    }
    assert activate(client, signed_in, url, checked, share=share).status_code == 200
    assert view(client, identifier)["state"] == "drafted"
    assert create(client, signed_in, b, draft=True, title="After sharing").status_code == 201
    with engine.connect() as conn:
        rows = conn.execute(
            select(t.request).where(t.request.c.project_id == b).order_by(t.request.c.key)
        ).all()
    loaded = [agent_pins.for_request(engine, b, r.id) for r in rows]
    received = []
    for value in loaded:
        assert value is not None
        received.append("Private project guidance." in value.config.prompts[stage])
    assert received == [False, False, True]


def test_pointer_moves_stale_and_fresh_learn_revives(client, signed_in, seed, engine, app):
    from tests.api.test_agent_activation import checked, registry_command

    make, source, _ = seed
    project, identifier, _, content = make()
    url, draft, _ = checked(client, signed_in, app)
    assert activate(client, signed_in, url, draft).status_code == 200
    assert view(client, identifier)["state"] == "stale"
    source(project, content, draft.json()["checkedDigest"])
    assert view(client, identifier)["state"] == "open"
    late, lid, _, _ = make(text="Late old source.")
    assert late != project and view(client, lid)["state"] == "stale"
    assert (
        registry_command(
            client, signed_in, "use-installed", 1, confirmUnevaluated=True, discardEdits=True
        ).status_code
        == 200
    )
    assert view(client, identifier)["state"] == "stale"
    source(project, content)
    assert view(client, identifier)["state"] == "open"
    assert (
        registry_command(client, signed_in, "rollback", 2, version=draft.json()["checkedDigest"]).status_code
        == 200
    )
    assert view(client, identifier)["state"] == "stale"


def test_owner_only_and_shared_evidence_privacy(client, signed_in, seed, engine, app, owner):
    from aegisflow.api.security import require_actor
    from aegisflow.api.sessions import Actor

    make, _, _ = seed
    project, identifier, _, _ = make()
    opened = view(client, identifier)
    with engine.begin() as conn:
        conn.execute(
            update(t.agent_proposal)
            .where(t.agent_proposal.c.id == identifier)
            .values(project_id=None, item="token_limit", change={"value": 1200})
        )
        conn.execute(
            delete(t.project_member).where(
                t.project_member.c.project_id == project, t.project_member.c.actor_id == owner
            )
        )
    shared = view(client, identifier)
    assert shared["projectName"] is None and shared["evidence"] == [] and shared["evidenceCount"] == 1
    answer = command(client, signed_in, identifier, shared)
    assert answer.status_code == 409 and answer.json()["code"] == "evidence_unavailable"
    app.dependency_overrides[require_actor] = lambda: Actor(id=owner, kind="manager")
    try:
        assert client.get(URL).status_code == 404
        for action in ("draft", "dismiss"):
            assert command(client, signed_in, identifier, opened, action, key=action).status_code == 404
    finally:
        app.dependency_overrides.pop(require_actor, None)


def test_draft_exists_and_preconditions(client, signed_in, seed):
    make, _, stage = seed
    _, identifier, _, _ = make()
    item = view(client, identifier)
    no_match = client.post(
        f"{URL}/{identifier}/draft",
        json={"revision": item["revision"]},
        headers=signed_in | {"Idempotency-Key": "no-match"},
    )
    assert no_match.status_code == 428
    assert (
        client.post(
            "/api/v1/agent-drafts",
            json={"stageId": stage, "changes": {}},
            headers=signed_in | {"Idempotency-Key": "normal"},
        ).status_code
        == 200
    )
    refused = command(client, signed_in, identifier, item)
    assert refused.status_code == 409 and refused.json()["code"] == "draft_exists"
    assert view(client, identifier)["state"] == "open"


def test_deleted_evidence_is_unavailable(client, signed_in, seed, engine):
    _, identifier, artifact, _ = seed[0]()
    item = view(client, identifier)
    with engine.begin() as conn:
        conn.execute(delete(t.artifact).where(t.artifact.c.id == artifact))
    answer = command(client, signed_in, identifier, item)
    assert answer.status_code == 409 and answer.json()["code"] == "evidence_unavailable"


def test_list_batches_queries_with_explain(client, signed_in, seed, engine):
    from sqlalchemy import event

    for _ in range(3):
        seed[0]()
    statements = []

    def capture(conn, cursor, statement, parameters, context, many):
        if statement.lstrip().upper().startswith("SELECT"):
            statements.append((statement, parameters))

    event.listen(engine, "before_cursor_execute", capture)
    try:
        assert len(client.get(URL).json()["items"]) == 3
    finally:
        event.remove(engine, "before_cursor_execute", capture)
    queries = [(q, p) for q, p in statements if "agent_proposal" in q or "FROM project_member" in q]
    assert len(queries) == 3
    with engine.connect() as conn:
        for query, parameters in queries:
            plan = conn.exec_driver_sql("EXPLAIN (ANALYZE, FORMAT JSON) " + query, parameters).scalar_one()
            assert plan[0]["Plan"]["Actual Loops"] == 1


@pytest.mark.parametrize(
    "item,value,field",
    [
        ("token_limit", 1200, "token_limit"),
        ("duration", 3, "minutes"),
        ("cli_order", ["claude"], "cli_order"),
        ("model_tier", "strong", "model_tier"),
    ],
)
def test_statistical_values_create_shared_draft(
    client, signed_in, seed, engine, app, owner, item, value, field
):
    from datetime import UTC, datetime

    project, identifier, artifact, _ = seed[0]()
    with engine.begin() as conn:
        attempt = conn.scalar(select(t.artifact.c.attempt_id).where(t.artifact.c.id == artifact))
        conn.execute(
            update(t.attempt)
            .where(t.attempt.c.id == attempt)
            .values(executor="real", outcome="passed", ended_at=datetime.now(UTC))
        )
        conn.execute(
            delete(t.agent_proposal_evidence).where(t.agent_proposal_evidence.c.proposal_id == identifier)
        )
        conn.execute(
            insert(t.agent_proposal_evidence).values(
                proposal_id=identifier,
                project_id=project,
                kind="statistics",
                source_id=attempt,
                source_digest=app.state.agent_bundle.version,
            )
        )
        conn.execute(
            update(t.agent_proposal)
            .where(t.agent_proposal.c.id == identifier)
            .values(project_id=None, item=item, change={"value": value})
        )
    with engine.begin() as conn:
        conn.execute(
            delete(t.project_member).where(
                t.project_member.c.project_id == project, t.project_member.c.actor_id == owner
            )
        )
    before = view(client, identifier)
    assert before["evidenceCount"] == 1 and before["evidence"] == []
    result = command(client, signed_in, identifier, before)
    assert result.status_code == 200
    draft_id = result.json()["value"]["id"]
    with engine.connect() as conn:
        assert (
            conn.scalar(
                select(func.count())
                .select_from(t.agent_draft_source)
                .where(t.agent_draft_source.c.draft_id == draft_id)
            )
            == 0
        )
    draft = client.get("/api/v1/agent-drafts/" + draft_id).json()
    key = before["role"] if field in ("cli_order", "model_tier") else before["stage"]
    assert draft["changes"][field][key] == value
    if item == "token_limit":
        url = "/api/v1/agent-drafts/" + draft_id
        checked = client.post(
            url + "/check",
            json={"revision": draft["revision"]},
            headers=signed_in | {"Idempotency-Key": "check-statistics", "If-Match": draft["etag"]},
        )
        assert checked.status_code == 200
        assert activate(client, signed_in, url, client.get(url), key="activate-statistics").status_code == 200


@pytest.mark.parametrize("action", ["add", "remove"])
def test_skill_change_uses_current_enabled_set(client, signed_in, seed, engine, app, product, action):
    project, identifier, _, _ = seed[0]()
    bundle = av.installed_bundle(*product)
    loaded = av.materialize(bundle)
    skill = loaded.config.skills[0]
    stage = next(iter(loaded.config.prompts))
    app.state.agent_bundle = bundle
    with engine.begin() as conn:
        av.save(conn, bundle, "installed", bundle.version)
        conn.execute(
            update(t.agent_proposal)
            .where(t.agent_proposal.c.id == identifier)
            .values(
                subject_version=bundle.version,
                stage_id=stage,
                role=loaded.registry.stages[stage].role,
                item="skills",
                change={"skill": skill.id, "action": action},
            )
        )
    result = command(client, signed_in, identifier, view(client, identifier))
    assert result.status_code == 200
    draft = client.get("/api/v1/agent-drafts/" + result.json()["value"]["id"]).json()
    assert (skill.id in draft["changes"]["skills"][stage]) == (action == "add")


def test_shared_text_cannot_bypass_source_membership(client, signed_in, seed, engine, owner):
    project, identifier, _, _ = seed[0]()
    with engine.begin() as conn:
        conn.execute(
            update(t.agent_proposal).where(t.agent_proposal.c.id == identifier).values(project_id=None)
        )
        conn.execute(
            delete(t.project_member).where(
                t.project_member.c.project_id == project, t.project_member.c.actor_id == owner
            )
        )
    assert identifier not in {i["id"] for i in client.get(URL).json()["items"]}


def test_discard_after_other_activation_marks_suggestion_stale(client, signed_in, seed, app):
    _, identifier, _, _ = seed[0]()
    created = command(client, signed_in, identifier, view(client, identifier))
    url = "/api/v1/agent-drafts/" + created.json()["value"]["id"]
    draft = client.get(url).json()
    loaded = av.materialize(app.state.agent_bundle)
    stage = next(key for key in loaded.config.prompts if key != draft["stageId"])
    other = client.post(
        "/api/v1/agent-drafts",
        json={
            "stageId": stage,
            "changes": {"prompts": {stage: loaded.config.prompts[stage] + "\nReviewed addition.\n"}},
        },
        headers=signed_in | {"Idempotency-Key": "other-create"},
    )
    assert other.status_code == 200
    other_url = "/api/v1/agent-drafts/" + other.json()["value"]["id"]
    other = client.get(other_url)
    assert (
        client.post(
            other_url + "/check",
            json={"revision": other.json()["revision"]},
            headers=signed_in | {"Idempotency-Key": "other-check", "If-Match": other.headers["etag"]},
        ).status_code
        == 200
    )
    other = client.get(other_url)
    assert activate(client, signed_in, other_url, other).status_code == 200
    result = client.post(
        url + "/discard",
        json={"revision": draft["revision"]},
        headers=signed_in | {"Idempotency-Key": "discard-old", "If-Match": draft["etag"]},
    )
    assert result.status_code == 200
    assert view(client, identifier)["state"] == "stale"


def test_skipped_proposals_stay_in_knowledge(client, signed_in, seed, engine):
    make, source, stage = seed
    project, identifier, artifact, content = make()
    wrong = dict(content[0], role="wrong", change="wrong role")
    skill = dict(content[0], item="skills", change="missing action")
    source(project, [wrong, skill])
    source(project, [dict(content[0], change="missing version")], False)
    items = client.get(f"/api/v1/projects/{project}/knowledge/proposals").json()["items"]
    assert {i["change"] for i in items} == {"wrong role", "missing action", "missing version"}
    with engine.connect() as conn:
        assert conn.scalar(select(func.count()).select_from(t.agent_proposal)) == 1
    assert view(client, identifier)["item"] == "prompt"


def test_sources_round_trip_into_approval(client, signed_in, seed, engine, member_project):
    make, source, _ = seed
    project, identifier, artifact, content = make()
    other = member_project("other-source")
    second = source(other, content)
    created = command(client, signed_in, identifier, view(client, identifier))
    url = "/api/v1/agent-drafts/" + created.json()["value"]["id"]
    with engine.begin() as conn:
        row = conn.execute(select(t.artifact).where(t.artifact.c.id == second)).one()
        conn.execute(
            insert(t.agent_draft_source).values(
                draft_id=created.json()["value"]["id"],
                project_id=other,
                kind="learn",
                source_id=second,
                source_digest=row.sha256,
            )
        )
    draft = client.get(url).json()
    assert len(draft["sources"]) == 2
    assert (
        next(i for i in client.get("/api/v1/agent-drafts").json()["items"] if i["id"] == draft["id"])[
            "sources"
        ]
        == draft["sources"]
    )
    assert (
        client.post(
            url + "/check",
            json={"revision": draft["revision"]},
            headers=signed_in | {"Idempotency-Key": "check-sources", "If-Match": draft["etag"]},
        ).status_code
        == 200
    )
    checked = client.get(url)
    share = {
        "digest": checked.json()["checkedDigest"],
        "projects": [
            {"projectId": s["projectId"], "sourceDigests": s["sourceDigests"]} for s in draft["sources"]
        ],
    }
    assert [s["projectId"] for s in draft["sources"]] == sorted([project, other])
    assert len({d for s in draft["sources"] for d in s["sourceDigests"]}) == 2
    assert activate(client, signed_in, url, checked, share=share).status_code == 200


def test_approval_rejects_superseded_source(client, signed_in, seed, engine):
    _, identifier, artifact, _ = seed[0]()
    created = command(client, signed_in, identifier, view(client, identifier))
    url = "/api/v1/agent-drafts/" + created.json()["value"]["id"]
    draft = client.get(url).json()
    assert (
        client.post(
            url + "/check",
            json={"revision": draft["revision"]},
            headers=signed_in | {"Idempotency-Key": "check-evidence", "If-Match": draft["etag"]},
        ).status_code
        == 200
    )
    checked = client.get(url)
    with engine.begin() as conn:
        source_row = conn.execute(select(t.agent_draft_source)).one()
        conn.execute(
            update(t.stage_run)
            .where(
                t.stage_run.c.id
                == select(t.artifact.c.stage_run_id).where(t.artifact.c.id == artifact).scalar_subquery()
            )
            .values(reason="superseded")
        )
    share = {
        "digest": checked.json()["checkedDigest"],
        "projects": [{"projectId": source_row.project_id, "sourceDigests": [source_row.source_digest]}],
    }
    result = activate(client, signed_in, url, checked, share=share)
    assert result.status_code == 409 and result.json()["code"] == "evidence_unavailable"
    with engine.connect() as conn:
        assert conn.scalar(select(func.count()).select_from(t.evaluation_version)) == 0


def test_private_suggestion_with_deleted_evidence_stays_hidden(client, signed_in, seed, engine, owner):
    project, identifier, _, _ = seed[0]()
    with engine.begin() as conn:
        conn.execute(
            delete(t.agent_proposal_evidence).where(t.agent_proposal_evidence.c.proposal_id == identifier)
        )
        conn.execute(
            delete(t.project_member).where(
                t.project_member.c.project_id == project, t.project_member.c.actor_id == owner
            )
        )
    assert identifier not in {item["id"] for item in client.get(URL).json()["items"]}
