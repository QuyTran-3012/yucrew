from pathlib import Path

import pytest
from sqlalchemy import select

from aegisflow.context import agent_versions
from aegisflow.db import tables as t


@pytest.fixture
def registry(app, engine, settings):
    bundle = agent_versions.installed_bundle(Path(__file__).resolve().parents[3], settings)
    with engine.begin() as conn:
        agent_versions.save(conn, bundle, "installed", bundle.version)
    app.state.agent_bundle = bundle
    return next(iter(agent_versions.materialize(bundle).config.prompts))


def test_check_saves_snapshot_and_replays(client, signed_in, registry, engine):
    created = client.post(
        "/api/v1/agent-drafts",
        json={"stageId": registry, "changes": {"minutes": {registry: 2}}},
        headers=signed_in | {"Idempotency-Key": "create-check"},
    )
    url = "/api/v1/agent-drafts/" + created.json()["value"]["id"]
    draft = client.get(url)
    headers = signed_in | {"Idempotency-Key": "check", "If-Match": draft.headers["etag"]}
    response = client.post(url + "/check", json={"revision": 1}, headers=headers)
    assert response.status_code == 200
    assert client.post(url + "/check", json={"revision": 1}, headers=headers).json() == response.json()
    checked = client.get(url).json()
    assert checked["state"] == "checked"
    with engine.connect() as conn:
        loaded = agent_versions.load(conn, checked["checkedDigest"])
        budget = loaded.registry.stages[registry].budget
        assert budget is not None and budget.max_minutes == 2
        assert (
            conn.scalar(
                select(t.agent_snapshot.c.origin).where(
                    t.agent_snapshot.c.version == checked["checkedDigest"]
                )
            )
            == "edited"
        )


@pytest.mark.parametrize(
    ("field", "value", "code"),
    [
        ("prompts", "", "prompt_length"),
        ("prompts", "x" * 6001, "prompt_length"),
        ("prompts", "missing output", "prompt_outputs"),
        ("token_limit", 999999999, "token_limit"),
        ("minutes", 0, "minutes"),
        ("minutes", 181, "minutes"),
        ("skills", ["unavailable-skill"], "skills_available"),
    ],
)
def test_check_rejects_invalid_values(client, signed_in, registry, engine, field, value, code):
    from sqlalchemy import update

    created = client.post(
        "/api/v1/agent-drafts",
        json={"stageId": registry, "changes": {}},
        headers=signed_in | {"Idempotency-Key": "invalid-create"},
    )
    draft_id = created.json()["value"]["id"]
    url = "/api/v1/agent-drafts/" + draft_id
    etag = client.get(url).headers["etag"]
    with engine.begin() as conn:
        conn.execute(
            update(t.agent_draft)
            .where(t.agent_draft.c.id == draft_id)
            .values(changes={"stageId": registry, "data": {field: {registry: value}}})
        )
    response = client.post(
        url + "/check",
        json={"revision": 1},
        headers=signed_in | {"Idempotency-Key": "invalid-check", "If-Match": etag},
    )
    assert response.status_code == 200
    with engine.connect() as conn:
        row = conn.execute(select(t.agent_draft).where(t.agent_draft.c.id == draft_id)).one()
    assert row.state == "open" and row.checked_digest is not None
    assert any(item["code"] == code and not item["passed"] for item in row.check_result["checks"])


def test_secret_check_does_not_leak_into_metadata(client, signed_in, registry, engine):
    import json

    from sqlalchemy import update

    value = "sk" + "-" + "z" * 30
    created = client.post(
        "/api/v1/agent-drafts",
        json={"stageId": registry, "changes": {}},
        headers=signed_in | {"Idempotency-Key": "secret-create"},
    )
    draft_id = created.json()["value"]["id"]
    url = "/api/v1/agent-drafts/" + draft_id
    etag = client.get(url).headers["etag"]
    with engine.begin() as conn:
        conn.execute(
            update(t.agent_draft)
            .where(t.agent_draft.c.id == draft_id)
            .values(changes={"stageId": registry, "data": {"prompts": {registry: value}}})
        )
    assert (
        client.post(
            url + "/check",
            json={"revision": 1},
            headers=signed_in | {"Idempotency-Key": "secret-check", "If-Match": etag},
        ).status_code
        == 200
    )
    with engine.connect() as conn:
        row = conn.execute(select(t.agent_draft).where(t.agent_draft.c.id == draft_id)).one()
        metadata = [
            conn.execute(select(table)).all() for table in (t.audit_log, t.idempotency_record, t.event)
        ]
    assert any(item["code"] == "prompt_secret" and not item["passed"] for item in row.check_result["checks"])
    assert value not in json.dumps(metadata, default=str)


def test_edit_during_check_does_not_store_old_result(client, signed_in, registry, monkeypatch):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Barrier

    from aegisflow.context import agent_checks

    created = client.post(
        "/api/v1/agent-drafts",
        json={"stageId": registry, "changes": {}},
        headers=signed_in | {"Idempotency-Key": "race-create"},
    )
    url = "/api/v1/agent-drafts/" + created.json()["value"]["id"]
    etag = client.get(url).headers["etag"]
    original = agent_checks.check
    barrier = Barrier(2, timeout=10)

    def edit_during(*args, **kwargs):
        result = original(*args, **kwargs)
        barrier.wait()
        barrier.wait()
        return result

    def edit_other_tab():
        barrier.wait()
        edit = client.post(
            url,
            json={"revision": 1, "changes": {"minutes": {registry: 3}}},
            headers=signed_in | {"Idempotency-Key": "race-edit", "If-Match": etag},
        )
        assert edit.status_code == 200
        barrier.wait()

    monkeypatch.setattr(agent_checks, "check", edit_during)
    with ThreadPoolExecutor(max_workers=2) as pool:
        edit_future = pool.submit(edit_other_tab)
        response = client.post(
            url + "/check",
            json={"revision": 1},
            headers=signed_in | {"Idempotency-Key": "race-check", "If-Match": etag},
        )
        edit_future.result(timeout=15)
    assert response.status_code == 412
    draft = client.get(url).json()
    assert draft["revision"] == 2 and draft["checkResult"] is None and draft["checkedDigest"] is None


def test_check_detects_moved_base(client, signed_in, registry, app, engine, owner):
    from sqlalchemy import insert

    created = client.post(
        "/api/v1/agent-drafts",
        json={"stageId": registry, "changes": {}},
        headers=signed_in | {"Idempotency-Key": "base-create"},
    )
    url = "/api/v1/agent-drafts/" + created.json()["value"]["id"]
    etag = client.get(url).headers["etag"]
    base = app.state.agent_bundle
    edited = agent_versions.apply_changes(base, agent_versions.Changes(minutes={registry: 2}))
    with engine.begin() as conn:
        agent_versions.save(conn, edited, "edited", base.version)
        conn.execute(
            insert(t.evaluation_version).values(
                scope="global",
                revision=1,
                subject_version=edited.version,
                snapshot_version=edited.version,
                subject=edited.subject.model_dump(mode="json"),
                action="activate",
                profile="test",
                reason="test",
                actor_id=owner,
                command_key="base-moved",
            )
        )
    assert (
        client.post(
            url + "/check",
            json={"revision": 1},
            headers=signed_in | {"Idempotency-Key": "base-check", "If-Match": etag},
        ).status_code
        == 200
    )
    draft = client.get(url).json()
    assert draft["state"] == "open"
    assert any(
        item["code"] == "base_current" and not item["passed"] for item in draft["checkResult"]["checks"]
    )


def test_checked_snapshot_does_not_change_running_request(
    client, signed_in, registry, app, engine, make_project, make_request
):
    project = make_project("pinned")
    original = app.state.agent_bundle.version
    request_id = make_request(project, agent_version=original)
    created = client.post(
        "/api/v1/agent-drafts",
        json={"stageId": registry, "changes": {"minutes": {registry: 2}}},
        headers=signed_in | {"Idempotency-Key": "pinned-create"},
    )
    url = "/api/v1/agent-drafts/" + created.json()["value"]["id"]
    etag = client.get(url).headers["etag"]
    assert (
        client.post(
            url + "/check",
            json={"revision": 1},
            headers=signed_in | {"Idempotency-Key": "pinned-check", "If-Match": etag},
        ).status_code
        == 200
    )
    checked = client.get(url).json()
    assert checked["state"] == "checked" and checked["checkedDigest"] != original
    with engine.connect() as conn:
        pinned = conn.scalar(select(t.request.c.agent_version).where(t.request.c.id == request_id))
        assert pinned == original
        assert agent_versions.load(conn, pinned).version == original


def test_unsupported_cli_has_its_own_failure_code(client, signed_in, registry, app, engine):
    from sqlalchemy import update

    created = client.post(
        "/api/v1/agent-drafts",
        json={"stageId": registry, "changes": {}},
        headers=signed_in | {"Idempotency-Key": "cli-create"},
    )
    draft_id = created.json()["value"]["id"]
    url = "/api/v1/agent-drafts/" + draft_id
    etag = client.get(url).headers["etag"]
    role = app.state.registry.stages[registry].role
    with engine.begin() as conn:
        conn.execute(
            update(t.agent_draft)
            .where(t.agent_draft.c.id == draft_id)
            .values(changes={"stageId": registry, "data": {"cli_order": {role: ["unsupported"]}}})
        )
    assert (
        client.post(
            url + "/check",
            json={"revision": 1},
            headers=signed_in | {"Idempotency-Key": "cli-check", "If-Match": etag},
        ).status_code
        == 200
    )
    with engine.connect() as conn:
        result = conn.scalar(select(t.agent_draft.c.check_result).where(t.agent_draft.c.id == draft_id))
    assert any(item["code"] == "cli_supported" and not item["passed"] for item in result["checks"])
    assert any(item["code"] == "builds" and not item["passed"] for item in result["checks"])


def test_every_installed_stage_passes_its_own_checks(registry, app):
    """Prompt cài sẵn phải qua chính bộ kiểm, nếu không chỉ đổi số phút cũng bị chặn."""
    from aegisflow.context import agent_checks

    bundle = app.state.agent_bundle
    for stage in agent_versions.materialize(bundle).config.prompts:
        results, built = agent_checks.check(bundle, stage, {"minutes": {stage: 7}}, True)
        assert [item["code"] for item in results if not item["passed"]] == [], stage
        assert built is not None and built.version != bundle.version


def test_draft_without_changes_and_corrupt_base(client, signed_in, registry, monkeypatch):
    from aegisflow.api import agent_drafts
    from aegisflow.context.agent_bundle import AgentVersionError

    created = client.post(
        "/api/v1/agent-drafts",
        json={"stageId": registry, "changes": {}},
        headers=signed_in | {"Idempotency-Key": "empty-create"},
    )
    url = "/api/v1/agent-drafts/" + created.json()["value"]["id"]
    etag = client.get(url).headers["etag"]
    headers = signed_in | {"Idempotency-Key": "empty-check", "If-Match": etag}

    def broken(_row):
        raise AgentVersionError("snapshot_corrupt")

    with monkeypatch.context() as patch:
        patch.setattr(agent_drafts, "load", broken)
        refused = client.post(url + "/check", json={"revision": 1}, headers=headers)
    assert refused.status_code == 503 and refused.json()["code"] == "snapshot_corrupt"
    assert client.post(url + "/check", json={"revision": 1}, headers=headers).status_code == 200
    draft = client.get(url).json()
    assert draft["state"] == "open"
    assert [i["code"] for i in draft["checkResult"]["checks"] if not i["passed"]] == ["has_changes"]


def test_added_skill_draft_keeps_blob_and_check_builds_snapshot(
    client, signed_in, registry, engine, settings
):
    from aegisflow.api.blobs import BlobStore, blob_references, collect_orphans
    from aegisflow.skills_import.unpack import SourceFile, _canonical

    files = (SourceFile(path="SKILL.md", data=b"Useful instructions.\n"),)
    blobs = BlobStore(settings.data_dir)
    digest = blobs.write(_canonical(files))
    item = {
        "function": "imported",
        "summary": "Imported skill",
        "stages": [registry],
        "when": {},
        "projects": None,
        "repository": None,
        "source_url": "https://github.com/example/repo",
        "commit": "a" * 40,
        "archive_digest": digest,
    }
    response = client.post(
        "/api/v1/agent-drafts",
        json={"stageId": registry, "changes": {"added_skills": {"imported": item}}},
        headers=signed_in | {"Idempotency-Key": "import-draft"},
    )
    assert response.status_code == 200
    url = "/api/v1/agent-drafts/" + response.json()["value"]["id"]
    with engine.begin() as conn:
        assert digest in {row["blob_sha256"] for row in blob_references(conn)}
        from datetime import timedelta

        removed = collect_orphans(conn, blobs, older_than=timedelta(0))
        assert removed is not None and digest not in removed
    draft = client.get(url)
    assert draft.status_code == 200
    view = draft.json()
    assert view["changes"]["added_skills"]["imported"] == item
    assert view["diff"]["added_skills"]["imported"] == {"old": None, "new": item}
    assert "Useful instructions" not in draft.text
    blobs._path(digest).unlink()
    failed = client.post(
        url + "/check",
        json={"revision": 1},
        headers=signed_in | {"Idempotency-Key": "import-check-missing", "If-Match": draft.headers["etag"]},
    )
    assert failed.status_code == 200
    draft = client.get(url)
    assert draft.json()["state"] == "open"
    assert any(check.get("errorCode") == "not_found" for check in draft.json()["checkResult"]["checks"])
    assert blobs.write(_canonical(files)) == digest
    result = client.post(
        url + "/check",
        json={"revision": 2},
        headers=signed_in | {"Idempotency-Key": "import-check", "If-Match": draft.headers["etag"]},
    )
    assert result.status_code == 200
    checked = client.get(url).json()
    assert checked["state"] == "checked"
    with engine.connect() as conn:
        loaded = agent_versions.load(conn, checked["checkedDigest"])
    assert (loaded.skill_roots["added"] / "imported" / "SKILL.md").read_bytes() == files[0].data
    blobs._path(digest).unlink()
    agent_versions.clear_cache()
    with engine.connect() as conn:
        loaded = agent_versions.load(conn, checked["checkedDigest"])
    assert (loaded.skill_roots["added"] / "imported" / "SKILL.md").read_bytes() == files[0].data
