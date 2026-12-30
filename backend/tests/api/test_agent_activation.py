"""Duyệt đúng digest, bằng chứng và giao dịch con trỏ."""

import json
import uuid
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from threading import Barrier

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import delete, insert, select, update

from aegisflow.api.security import require_actor
from aegisflow.api.sessions import Actor
from aegisflow.context import agent_versions as av
from aegisflow.db import tables as t
from aegisflow.db.engine import etag_of
from tests.evaluation import support as s

URL = "/api/v1/agent-registry"


@pytest.fixture
def ready(app, engine, settings, tmp_path, db):
    bundle = av.installed_bundle(Path(__file__).resolve().parents[3], settings)
    with engine.begin() as conn:
        av.save(conn, bundle, "installed", bundle.version)
    app.state.agent_bundle = bundle
    root = s.corpus(tmp_path)
    s.use(app, root, bundle.subject)
    s.enable_cli(engine)
    s.import_release(engine, root)
    return root, bundle


def checked(client, headers, app, *, suffix="one"):
    loaded = av.materialize(app.state.agent_bundle)
    stage = next(iter(loaded.config.prompts))
    prompt = loaded.config.prompts[stage] + f"\nReviewed addition {suffix}.\n"
    result = client.post(
        "/api/v1/agent-drafts",
        json={"stageId": stage, "changes": {"prompts": {stage: prompt}}},
        headers=headers | {"Idempotency-Key": f"create-{suffix}"},
    )
    assert result.status_code == 200
    url = "/api/v1/agent-drafts/" + result.json()["value"]["id"]
    draft = client.get(url)
    result = client.post(
        url + "/check",
        json={"revision": draft.json()["revision"]},
        headers=headers | {"Idempotency-Key": f"check-{suffix}", "If-Match": draft.headers["etag"]},
    )
    assert result.status_code == 200
    draft = client.get(url)
    assert draft.json()["state"] == "checked"
    return url, draft, prompt


def activate(client, headers, url, draft, *, pointer=0, key="activate", **over):
    body = {
        "digest": draft.json()["checkedDigest"],
        "revision": draft.json()["revision"],
        "pointerRevision": pointer,
        "reason": "Reviewed",
        "confirmUnevaluated": True,
        "share": None,
    } | over
    return client.post(
        url + "/activate",
        json=body,
        headers=headers | {"Idempotency-Key": key, "If-Match": draft.headers["etag"]},
    )


def registry_command(client, headers, action, revision=0, **over):
    return client.post(
        URL + "/" + action,
        json={"reason": "Reviewed", "pointerRevision": revision, **over},
        headers=headers
        | {
            "Idempotency-Key": f"{action}-{revision}",
            "If-Match": etag_of("evaluation-version:global", revision),
        },
    )


def test_activation_atomic_replay_and_metadata(client, signed_in, ready, app, engine):
    url, draft, prompt = checked(client, signed_in, app)
    first = activate(client, signed_in, url, draft)
    assert first.status_code == 200
    assert activate(client, signed_in, url, draft).json() == first.json()
    assert activate(client, signed_in, url, draft, reason="Changed").json()["code"] == "idempotency_conflict"
    with engine.connect() as conn:
        row = conn.execute(select(t.evaluation_version)).one()
        assert row.snapshot_version == row.subject_version == draft.json()["checkedDigest"]
        assert row.unevaluated is True
        assert conn.scalar(select(t.agent_draft.c.state)) == "activated"
        values = [
            conn.execute(select(table.c[column])).scalars().all()
            for table, column in (
                (t.audit_log, "detail"),
                (t.idempotency_record, "response"),
                (t.event, "payload"),
            )
        ]
    assert prompt not in json.dumps(values)


@pytest.mark.parametrize(
    "change,code,status",
    [
        ({"digest": "f" * 64}, "stale", 412),
        ({"revision": 1}, "stale", 412),
        ({"pointerRevision": 5}, "stale", 412),
        ({"confirmUnevaluated": False}, "evaluation_missing", 409),
        ({"share": {"digest": "a" * 64, "projects": []}}, "share_confirmation_stale", 409),
    ],
)
def test_activation_preconditions(client, signed_in, ready, app, engine, change, code, status):
    url, draft, _ = checked(client, signed_in, app)
    answer = activate(client, signed_in, url, draft, **change)
    assert (answer.status_code, answer.json()["code"]) == (status, code)
    assert s.count(engine, t.evaluation_version) == 0
    assert client.get(url).json()["state"] == "checked"


@pytest.mark.parametrize(
    "verdict,confirm,code",
    [
        ("base", False, "evaluation_missing"),
        ("pass", True, "evaluation_exists"),
        ("blocked", True, "evaluation_failed"),
        ("fail", False, "evaluation_failed"),
        ("incomplete", True, "evaluation_failed"),
        ("pass", False, None),
    ],
)
def test_exact_digest_evidence(client, signed_in, ready, app, engine, verdict, confirm, code):
    root, bundle = ready
    url, draft, _ = checked(client, signed_in, app)
    with engine.connect() as conn:
        saved = conn.execute(
            select(t.agent_snapshot).where(t.agent_snapshot.c.version == draft.json()["checkedDigest"])
        ).one()
    who = bundle.subject if verdict == "base" else av.Bundle.model_validate(saved.content).subject
    run = s.scored(s.case_of(root), who, stale=verdict == "blocked")
    if verdict == "fail":
        run["run"]["assertions"][0]["status"] = "failed"
    if verdict == "incomplete":
        run["run"]["assertions"][0]["status"] = "not_measured"
    s.import_runs(engine, root, run)
    answer = activate(client, signed_in, url, draft, confirmUnevaluated=confirm)
    assert answer.status_code == (200 if code is None else 409)
    if code:
        assert answer.json()["code"] == code


def source_artifact(engine, app, project, make_request, version):
    from tests.api.conftest import artifact_row

    request = make_request(project)
    run, attempt, artifact = (uuid.uuid4().hex for _ in range(3))
    with engine.begin() as conn:
        conn.execute(
            insert(t.stage_run).values(
                project_id=project,
                id=run,
                request_id=request,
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
                request_id=request,
                stage_run_id=run,
                generation=1,
                policy_epoch=0,
                subject_version=version,
            )
        )
        row = artifact_row(
            project, request, run, attempt, "lessons", id=artifact, content={"lessons": [], "proposals": []}
        )
        conn.execute(insert(t.artifact).values(row))
    return artifact, row["sha256"]


def test_share_exact_sources_and_revocation(
    client, signed_in, ready, app, engine, member_project, owner, make_request
):
    url, draft, _ = checked(client, signed_in, app)
    project = member_project("source")
    artifact, digest = source_artifact(engine, app, project, make_request, ready[1].version)
    with engine.begin() as conn:
        conn.execute(
            insert(t.agent_draft_source).values(
                draft_id=draft.json()["id"],
                project_id=project,
                kind="learn",
                source_id=artifact,
                source_digest=digest,
            )
        )
    assert activate(client, signed_in, url, draft).json()["code"] == "share_confirmation_required"
    share = {
        "digest": draft.json()["checkedDigest"],
        "projects": [{"projectId": project, "sourceDigests": [digest]}],
    }
    bad = share | {"projects": []}
    assert activate(client, signed_in, url, draft, share=bad).json()["code"] == "share_confirmation_stale"
    with engine.begin() as conn:
        conn.execute(
            delete(t.project_member).where(
                t.project_member.c.project_id == project, t.project_member.c.actor_id == owner
            )
        )
    assert activate(client, signed_in, url, draft, share=share).status_code == 404
    with engine.begin() as conn:
        conn.execute(insert(t.project_member).values(project_id=project, actor_id=owner))
    assert activate(client, signed_in, url, draft, share=share).status_code == 200
    with engine.connect() as conn:
        assert conn.scalar(select(t.evaluation_version.c.share_confirmation)) == share


def test_membership_lost_during_approval(
    client, signed_in, ready, app, engine, member_project, owner, monkeypatch
):
    """Nháp còn thấy lúc khóa, nhưng quyền mất ngay trước bước chia sẻ."""
    from aegisflow.api import agent_activation

    url, draft, _ = checked(client, signed_in, app)
    project, digest = member_project("source"), "a" * 64
    with engine.begin() as conn:
        conn.execute(
            insert(t.agent_draft_source).values(
                draft_id=draft.json()["id"],
                project_id=project,
                kind="learn",
                source_id="source",
                source_digest=digest,
            )
        )
    real = agent_activation.sharing

    def revoked_first(*args):
        with engine.begin() as other:
            other.execute(delete(t.project_member).where(t.project_member.c.project_id == project))
        return real(*args)

    monkeypatch.setattr(agent_activation, "sharing", revoked_first)
    share = {
        "digest": draft.json()["checkedDigest"],
        "projects": [{"projectId": project, "sourceDigests": [digest]}],
    }
    assert activate(client, signed_in, url, draft, share=share).status_code == 404
    assert s.count(engine, t.evaluation_version) == 0


def test_two_tabs_real_connections(client, signed_in, ready, app, engine, settings, monkeypatch):
    from aegisflow.evaluation import pointer

    url, draft, _ = checked(client, signed_in, app)
    barrier, connections = Barrier(2, timeout=10), set()
    real = pointer.lock_latest

    def together(conn):
        connections.add(id(conn.connection.driver_connection))
        barrier.wait()
        return real(conn)

    monkeypatch.setattr(pointer, "lock_latest", together)

    def post(index):
        tab = TestClient(app, base_url=settings.console_origin, cookies=client.cookies)
        return activate(tab, signed_in, url, draft, key=f"tab-{index}")

    with ThreadPoolExecutor(max_workers=2) as pool:
        responses = list(pool.map(post, range(2), timeout=30))
    assert sorted(r.status_code for r in responses) == [200, 412]
    assert len(connections) == 2 and s.count(engine, t.evaluation_version) == 1


def test_installed_rollback_history(client, signed_in, ready, app, engine):
    _, base = ready
    assert registry_command(client, signed_in, "use-installed", confirmUnevaluated=True).status_code == 200
    url, draft, _ = checked(client, signed_in, app)
    assert activate(client, signed_in, url, draft, pointer=1).status_code == 200
    refused = registry_command(client, signed_in, "use-installed", 2, confirmUnevaluated=True)
    assert refused.json()["code"] == "edited_version_active"
    answer = registry_command(client, signed_in, "rollback", 2, version=base.version)
    assert answer.status_code == 200
    history = client.get(URL + "/history?limit=2").json()
    assert [r["action"] for r in history["items"]] == ["rollback", "activate"]
    assert history["items"][0]["version"] == base.version
    assert history["items"][0]["rollbackAvailable"] is True
    assert all(not r["shared"] for r in history["items"])
    following = client.get(URL + "/history", params={"cursor": history["nextCursor"]}).json()
    assert [r["revision"] for r in following["items"]] == [1]
    with engine.connect() as conn:
        assert (
            conn.scalar(
                select(t.evaluation_version.c.subject_version).order_by(
                    t.evaluation_version.c.revision.desc()
                )
            )
            == base.version
        )


def test_manager_refused_everywhere(client, signed_in, ready, app, owner):
    url, draft, _ = checked(client, signed_in, app)
    app.dependency_overrides[require_actor] = lambda: Actor(id=owner, kind="manager")
    try:
        assert activate(client, signed_in, url, draft).status_code == 404
        assert (
            registry_command(client, signed_in, "use-installed", confirmUnevaluated=True).status_code == 404
        )
        assert registry_command(client, signed_in, "rollback", version="f" * 64).status_code == 404
        assert client.get(URL + "/history").status_code == 404
    finally:
        app.dependency_overrides.pop(require_actor)


@pytest.mark.parametrize(
    "mode,code",
    [
        ("state", "stale"),
        ("checks", "check_failed"),
        ("base", "base_changed"),
        ("missing", "snapshot_missing"),
        ("invalid", "snapshot_invalid"),
        ("corrupt", "snapshot_corrupt"),
        ("receipt", "release_receipt_missing"),
    ],
)
def test_draft_refusal_does_not_change_state(client, signed_in, ready, app, engine, owner, mode, code):
    url, draft, _ = checked(client, signed_in, app)
    values = {}
    if mode == "state":
        values["state"] = "open"
    if mode == "checks":
        values["check_result"] = {"passed": True, "checks": [{"code": "required", "passed": False}]}
    if mode in ("missing", "corrupt", "invalid"):
        values["checked_digest"] = "f" * 64
    with engine.begin() as conn:
        if values:
            conn.execute(
                update(t.agent_draft).where(t.agent_draft.c.id == draft.json()["id"]).values(**values)
            )
        if mode in ("corrupt", "invalid"):
            conn.execute(
                insert(t.agent_snapshot).values(
                    version="f" * 64,
                    base_version=ready[1].version,
                    content={},
                    content_digest=av.content_digest({}) if mode == "invalid" else "a" * 64,
                    subject={},
                    origin="edited",
                )
            )
        if mode == "base":
            conn.execute(
                insert(t.evaluation_version).values(
                    scope="global",
                    revision=1,
                    subject_version="e" * 64,
                    subject={},
                    action="activate",
                    profile="test",
                    reason="test",
                    actor_id=owner,
                    command_key="other",
                )
            )
    if mode == "receipt":
        app.state.release_host = app.state.release_host.model_copy(update={"commit": "e" * 40})
    answer = activate(
        client,
        signed_in,
        url,
        draft,
        pointer=1 if mode == "base" else 0,
        **({"digest": "f" * 64} if mode in ("missing", "corrupt", "invalid") else {}),
    )
    assert answer.json()["code"] == code
    assert s.count(engine, t.evaluation_version) == (1 if mode == "base" else 0)
    assert client.get(url).json()["state"] != "activated"


@pytest.mark.parametrize(
    "mode,code",
    [
        ("never", "version_never_active"),
        ("missing", "snapshot_missing"),
        ("invalid", "snapshot_invalid"),
        ("corrupt", "snapshot_corrupt"),
        ("incompatible", "snapshot_incompatible"),
        ("failed", "evaluation_failed"),
    ],
)
def test_rollback_refusals(client, signed_in, ready, app, engine, owner, mode, code):
    root, base = ready
    version = base.version if mode == "failed" else "f" * 64
    if mode in ("corrupt", "incompatible"):
        subject = base.subject.model_copy(update={"compiler": "f" * 64})
        content = base.model_copy(update={"subject": subject}).model_dump(mode="json")
        version = subject.version
        with engine.begin() as conn:
            conn.execute(
                insert(t.agent_snapshot).values(
                    version=version,
                    base_version=base.version,
                    content=content,
                    content_digest=av.content_digest(content) if mode == "incompatible" else "a" * 64,
                    subject=subject.model_dump(mode="json"),
                    origin="installed",
                )
            )
    if mode == "invalid":
        with engine.begin() as conn:
            conn.execute(
                insert(t.agent_snapshot).values(
                    version=version,
                    base_version=base.version,
                    content={},
                    content_digest=av.content_digest({}),
                    subject={},
                    origin="installed",
                )
            )
    if mode != "never":
        with engine.begin() as conn:
            conn.execute(
                insert(t.evaluation_version).values(
                    scope="global",
                    revision=1,
                    subject_version=version,
                    subject={},
                    action="activate",
                    profile="test",
                    reason="test",
                    actor_id=owner,
                    command_key="history",
                    unevaluated=True,
                )
            )
    if mode == "failed":
        run = s.scored(s.case_of(root), base.subject)
        run["run"]["assertions"][0]["status"] = "failed"
        s.import_runs(engine, root, run)
    answer = registry_command(client, signed_in, "rollback", 0 if mode == "never" else 1, version=version)
    assert answer.json()["code"] == code
    assert s.count(engine, t.evaluation_version) == (0 if mode == "never" else 1)


def test_discard_edits_explicitly(client, signed_in, ready, app):
    url, draft, _ = checked(client, signed_in, app)
    assert activate(client, signed_in, url, draft).status_code == 200
    assert (
        registry_command(
            client, signed_in, "use-installed", 1, confirmUnevaluated=True, discardEdits=True
        ).status_code
        == 200
    )


def test_request_pins_survive_rollback(client, signed_in, ready, app, engine, member_project):
    from aegisflow.context import agent_pins
    from tests.api.test_requests import create

    project = member_project("pins")
    base = ready[1]
    assert registry_command(client, signed_in, "use-installed", confirmUnevaluated=True).status_code == 200
    assert create(client, signed_in, project, title="A", draft=True).status_code == 201
    url, draft, _ = checked(client, signed_in, app)
    assert activate(client, signed_in, url, draft, pointer=1).status_code == 200
    assert create(client, signed_in, project, title="B", draft=True).status_code == 201
    assert registry_command(client, signed_in, "rollback", 2, version=base.version).status_code == 200
    assert create(client, signed_in, project, title="C", draft=True).status_code == 201
    with engine.connect() as conn:
        rows = conn.execute(select(t.request).order_by(t.request.c.key)).all()
    assert [r.agent_version for r in rows] == [base.version, draft.json()["checkedDigest"], base.version]
    av.clear_cache()
    loaded, routes = [], []
    for row in rows:
        value = agent_pins.for_request(engine, project, row.id)
        assert value is not None
        assert value.registry.route_rules is not None
        loaded.append(value)
        routes.append(value.registry.route_rules.model_dump(mode="json"))
    assert [v.version for v in loaded] == [r.agent_version for r in rows]
    stage = draft.json()["stageId"]
    assert loaded[0].config.prompts[stage] == loaded[2].config.prompts[stage]
    assert loaded[0].config.prompts[stage] != loaded[1].config.prompts[stage]
    assert [r.route_rules for r in rows] == routes


def test_creation_races_activation_without_mixed_pin(
    client, signed_in, ready, app, engine, settings, member_project, monkeypatch
):
    from aegisflow.context import agent_pins
    from aegisflow.evaluation import pointer
    from tests.api.test_requests import create

    url, draft, _ = checked(client, signed_in, app)
    project = member_project("concurrent")
    barrier, connections = Barrier(2, timeout=10), set()
    real_lock, real_verify = pointer.lock_latest, agent_pins.verify

    def lock(conn):
        connections.add(id(conn.connection.driver_connection))
        barrier.wait()
        return real_lock(conn)

    def verify(conn, bundle, prepared):
        connections.add(id(conn.connection.driver_connection))
        barrier.wait()
        return real_verify(conn, bundle, prepared)

    monkeypatch.setattr(pointer, "lock_latest", lock)
    monkeypatch.setattr(agent_pins, "verify", verify)

    def post(index):
        tab = TestClient(app, base_url=settings.console_origin, cookies=client.cookies)
        return (
            activate(tab, signed_in, url, draft)
            if index == 0
            else create(tab, signed_in, project, draft=True)
        )

    with ThreadPoolExecutor(max_workers=2) as pool:
        answers = list(pool.map(post, range(2), timeout=30))
    assert answers[0].status_code == 200
    assert answers[1].status_code in (201, 409)
    assert len(connections) == 2
    monkeypatch.setattr(agent_pins, "verify", real_verify)
    if answers[1].status_code == 409:
        assert answers[1].json()["code"] == "agent_version_changed"
        assert create(client, signed_in, project, draft=True).status_code == 201
    with engine.connect() as conn:
        row = conn.execute(select(t.request)).one()
    pinned = agent_pins.for_request(engine, project, row.id)
    assert pinned is not None
    assert pinned.registry.route_rules is not None
    assert pinned.version in (ready[1].version, draft.json()["checkedDigest"])
    assert row.route_rules == pinned.registry.route_rules.model_dump(mode="json")


def test_rollback_rechecks_required_prompt_outputs(client, signed_in, ready, app, engine, owner):
    base = ready[1]
    stage = next(iter(av.materialize(base).config.prompts))
    old = av.apply_changes(base, av.Changes(prompts={stage: "Missing required outputs."}))
    with engine.begin() as conn:
        av.save(conn, old, "edited", base.version)
        conn.execute(
            insert(t.evaluation_version).values(
                scope="global",
                revision=1,
                subject_version=old.version,
                snapshot_version=old.version,
                subject=old.subject.model_dump(mode="json"),
                action="activate",
                profile="test",
                reason="test",
                actor_id=owner,
                command_key="history",
                unevaluated=True,
            )
        )
    answer = registry_command(client, signed_in, "rollback", 1, version=old.version)
    assert answer.json()["code"] == "check_failed"
    assert client.get(URL + "/history").json()["items"][0]["rollbackAvailable"] is False


def test_proposal_state_and_share_survive_rollback(
    client, signed_in, ready, app, engine, member_project, make_request
):
    project = member_project("shared")
    url, draft, _ = checked(client, signed_in, app)
    artifact, digest = source_artifact(engine, app, project, make_request, ready[1].version)
    with engine.begin() as conn:
        conn.execute(
            insert(t.agent_draft_source).values(
                draft_id=draft.json()["id"],
                project_id=project,
                kind="learn",
                source_id=artifact,
                source_digest=digest,
            )
        )
        conn.execute(
            insert(t.agent_proposal).values(
                id="proposal",
                project_id=project,
                role="test",
                item="prompt",
                change={},
                reason="metadata",
                subject_version=ready[1].version,
                fingerprint="b" * 64,
                state="drafted",
                draft_id=draft.json()["id"],
            )
        )
    share = {
        "digest": draft.json()["checkedDigest"],
        "projects": [{"projectId": project, "sourceDigests": [digest]}],
    }
    assert activate(client, signed_in, url, draft, share=share).status_code == 200
    assert (
        registry_command(
            client, signed_in, "use-installed", 1, confirmUnevaluated=True, discardEdits=True
        ).status_code
        == 200
    )
    assert registry_command(client, signed_in, "rollback", 2, version=share["digest"]).status_code == 200
    with engine.connect() as conn:
        assert conn.scalar(select(t.agent_proposal.c.state)) == "drafted"
        assert (
            conn.scalar(
                select(t.evaluation_version.c.share_confirmation).where(t.evaluation_version.c.revision == 3)
            )
            == share
        )
    assert client.get(URL + "/history").json()["items"][0]["shared"] is True


def test_rollback_respects_current_safety(client, signed_in, ready, app, engine):
    from aegisflow.context.agent_bundle import bundle_settings
    from aegisflow.evaluation.subject import installed_subject

    base = ready[1]
    assert registry_command(client, signed_in, "use-installed", confirmUnevaluated=True).status_code == 200
    files = tuple(
        file.model_copy(update={"data": file.data.replace("    - run_command\n", "")})
        if file.path == "config/permissions.yaml"
        else file
        for file in base.files
    )
    changed = base.model_copy(update={"files": files})
    loaded = av.materialize(changed, verify_subject=False)
    subject = installed_subject(
        loaded.config,
        bundle_settings(changed, loaded.root),
        executables=tuple(sorted(f.path for f in files if f.executable)),
    )
    app.state.agent_bundle = changed.model_copy(update={"subject": subject})
    answer = registry_command(client, signed_in, "rollback", 1, version=base.version)
    assert answer.json()["code"] == "snapshot_incompatible"
    assert s.count(engine, t.evaluation_version) == 1


@pytest.mark.parametrize(
    "mode,code",
    [
        ("missing", "evaluation_missing"),
        ("passed", "evaluation_exists"),
        ("failed", "evaluation_failed"),
        ("receipt", "release_receipt_missing"),
    ],
)
def test_installed_obeys_same_evidence(client, signed_in, ready, app, engine, mode, code):
    root, base = ready
    if mode in ("passed", "failed"):
        run = s.scored(s.case_of(root), base.subject)
        if mode == "failed":
            run["run"]["assertions"][0]["status"] = "failed"
        s.import_runs(engine, root, run)
    if mode == "receipt":
        app.state.release_host = app.state.release_host.model_copy(update={"commit": "e" * 40})
    answer = registry_command(client, signed_in, "use-installed", confirmUnevaluated=mode != "missing")
    assert answer.json()["code"] == code
    assert s.count(engine, t.evaluation_version) == 0


def test_rollback_rechecks_latest_evaluation(client, signed_in, ready, engine):
    from datetime import timedelta

    root, base = ready
    case = s.case_of(root)
    s.import_runs(engine, root, s.scored(case, base.subject))
    assert registry_command(client, signed_in, "use-installed", confirmUnevaluated=False).status_code == 200
    run = s.scored(case, base.subject, when=s.NOW + timedelta(days=1))
    run["run"]["assertions"][0]["status"] = "failed"
    s.import_runs(engine, root, run)
    answer = registry_command(client, signed_in, "rollback", 1, version=base.version)
    assert answer.json()["code"] == "evaluation_failed"
    assert client.get(URL + "/history").json()["items"][0]["rollbackAvailable"] is False


def test_rollback_requires_supported_clis(client, signed_in, ready, monkeypatch, engine):
    from aegisflow.execution import claude_build

    base = ready[1]
    assert registry_command(client, signed_in, "use-installed", confirmUnevaluated=True).status_code == 200
    monkeypatch.setattr(claude_build, "CERTIFIED", {})
    answer = registry_command(client, signed_in, "rollback", 1, version=base.version)
    assert answer.json()["code"] == "snapshot_incompatible"
    assert s.count(engine, t.evaluation_version) == 1


def test_history_batches_queries_and_explain(client, signed_in, ready, app, engine):
    from sqlalchemy import event, text

    assert registry_command(client, signed_in, "use-installed", confirmUnevaluated=True).status_code == 200
    url, draft, _ = checked(client, signed_in, app)
    assert activate(client, signed_in, url, draft, pointer=1).status_code == 200
    statements = []

    def capture(conn, cursor, statement, parameters, context, many):
        statements.append(statement)

    event.listen(engine, "before_cursor_execute", capture)
    try:
        history = client.get(URL + "/history")
    finally:
        event.remove(engine, "before_cursor_execute", capture)
    assert history.status_code == 200 and len(history.json()["items"]) == 2
    assert sum("FROM agent_snapshot" in sql for sql in statements) == 1
    assert sum("FROM evaluation_run" in sql for sql in statements) == 1
    with engine.connect() as conn:
        plan = conn.scalar(
            text(
                "EXPLAIN (ANALYZE, FORMAT JSON) SELECT v.*, a.name AS actor_name "
                "FROM evaluation_version v JOIN actor a ON a.id = v.actor_id "
                "WHERE v.scope = 'global' ORDER BY v.revision DESC LIMIT 51"
            )
        )
    assert plan[0]["Plan"]["Actual Rows"] == 2
    print("history EXPLAIN ANALYZE:", json.dumps(plan))


def test_owner_settings_do_not_change_subject_or_release_receipts(client, signed_in, ready, app, engine):
    from aegisflow.effective_settings import effective
    from aegisflow.evaluation.subject import installed_subject

    _, bundle = ready
    root = Path(__file__).resolve().parents[3]
    config = app.state.context_config
    with engine.connect() as conn:
        before = tuple(conn.execute(select(t.evaluation_receipt)).all())
    release = client.get("/api/v1/evaluations/release").json()
    assert before and bundle.subject == installed_subject(config, app.state.settings, root)
    for key, value in (
        ("timezone", "UTC"),
        ("language", "en"),
        ("dependencies", "on"),
        ("knowledge", "on"),
        ("previews", "off"),
    ):
        path = "/api/v1/settings/" + key
        result = client.post(
            path,
            json={"value": value, "revision": 0},
            headers=signed_in
            | {"Idempotency-Key": "unchanged-" + key, "If-Match": client.get(path).headers["etag"]},
        )
        assert result.status_code == 200
        with engine.connect() as conn:
            current = effective(conn, app.state.settings)
            assert installed_subject(config, current, root) == bundle.subject
            assert tuple(conn.execute(select(t.evaluation_receipt)).all()) == before
        assert av.installed_bundle(root, current).version == bundle.version
        assert client.get("/api/v1/evaluations/release").json() == release


def test_settings_view_uses_active_certified_version(client, signed_in, ready, app, engine, owner):
    root = Path(__file__).resolve().parents[3]
    enabled = av.installed_bundle(root, app.state.settings.model_copy(update={"knowledge": "on"}))
    with engine.begin() as conn:
        av.save(conn, enabled, "edited", ready[1].version)
        conn.execute(
            insert(t.evaluation_version).values(
                scope="global",
                revision=1,
                subject_version=enabled.version,
                snapshot_version=enabled.version,
                subject=enabled.subject.model_dump(mode="json"),
                action="activate",
                profile="linux",
                reason="Activate tested version",
                actor_id=owner,
                command_key="active-knowledge",
            )
        )
    assert client.get("/api/v1/settings/knowledge").json()["value"] == "on"
    assert client.get("/api/v1/settings").json()["knowledge"] is True
    assert client.get("/api/v1/knowledge/sources").json()["retrieval"] == "on"
    disabled = ready[1]
    app.state.agent_bundle = enabled
    with engine.begin() as conn:
        conn.execute(
            insert(t.evaluation_version).values(
                scope="global",
                revision=2,
                subject_version=disabled.version,
                snapshot_version=disabled.version,
                subject=disabled.subject.model_dump(mode="json"),
                action="rollback",
                profile="linux",
                reason="Restore tested version",
                actor_id=owner,
                command_key="active-knowledge-off",
            )
        )
    path = "/api/v1/settings/knowledge"
    changed = client.post(
        path,
        json={"value": "on", "revision": 0},
        headers=signed_in
        | {"Idempotency-Key": "override-disabled", "If-Match": client.get(path).headers["etag"]},
    )
    assert changed.status_code == 200
    assert client.get(path).json()["reason"] == "locked_by_version"
    assert client.get(path).json()["value"] == "off"
    assert client.get("/api/v1/settings").json()["knowledge"] is False
    assert client.get("/api/v1/knowledge/sources").json()["retrieval"] == "off"
