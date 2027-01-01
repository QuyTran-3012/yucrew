"""Ba lựa chọn stack ngoài Library tại cửa duyệt kế hoạch."""

import uuid

import pytest
from sqlalchemy import select, update

from aegisflow.contracts.artifacts import DesignStack
from aegisflow.db import tables as t
from tests.api.test_decisions import assert_blocked, one, rows
from tests.api.test_decisions import decide as base_decide
from tests.manager.test_refine import design


def decide(client, headers, seeded, **values):
    return base_decide(client, headers, seeded, revision=2, **values)


@pytest.fixture
def project(member_project, bind_repository):
    project_id = member_project("alpha")
    bind_repository(project_id)
    return project_id


@pytest.fixture
def outside(project, seed_gate, add_artifact, engine, app):
    seeded = seed_gate(project, workflow="feature", design_choice="auto", design_scope="delta")
    value = design().model_copy(
        update={
            "scope": "delta",
            "stack": (
                DesignStack(
                    id="vue", name="vue", version="2", library_id=None, in_library=False, reason="Legacy UI"
                ),
            ),
        }
    )
    from aegisflow.contracts.base import digest_of
    from aegisflow.execution.fake_plan_content import _context
    from aegisflow.manager.design_bundle import bundles
    from aegisflow.orchestration.cli_scope import enabled_clis, gate_scope
    from tests.manager.test_refine import plan, task

    add_artifact(seeded, "system_design", value.model_dump(mode="json"))
    add_artifact(seeded, "context_pack", _context("a" * 40, app.state.registry).model_dump(mode="json"))
    planned = plan(task(allowed_files=("docs/architecture/decision.md",), design_refs=("decision",)))
    planned = planned.model_copy(
        update={"workflow": "feature", "base_sha": "a" * 40, "design_digest": digest_of(value)}
    )
    planned = planned.model_copy(update={"digest": digest_of(planned, {"digest"})})
    with engine.begin() as conn:
        conn.execute(
            update(t.plan)
            .where(t.plan.c.request_id == seeded.request_id)
            .values(payload=planned.model_dump(mode="json"), digest=planned.digest)
        )
        latest = conn.execute(select(t.plan).where(t.plan.c.request_id == seeded.request_id)).one()
        scope = gate_scope(conn, app.state.registry, latest, enabled_clis(conn))
        conn.execute(
            update(t.gate)
            .where(t.gate.c.gate_run_id == seeded.gate_run_id)
            .values(
                revision=2,
                digest=planned.digest,
                design_bundle=bundles(conn, ((project, seeded.request_id),))[(project, seeded.request_id)],
                **scope,
            )
        )
    from dataclasses import replace

    return replace(seeded, digest=planned.digest)


def test_approval_requires_outside_stack_choice(client, db, signed_in, outside):
    assert_blocked(decide(client, signed_in, outside), "outside_stack_choice_required")
    assert rows(db, t.approval) == []


@pytest.mark.parametrize(
    "choice, status", [("continue", "running"), ("change", "planning"), ("wait", "cancelled")]
)
def test_choices_reach_next_step_once(client, db, app, signed_in, outside, choice, status):
    if choice == "wait":
        app.state.settings = app.state.settings.model_copy(
            update={"library": "bundled", "library_content_import": "on"}
        )
    key = uuid.uuid4().hex
    values = {"outsideStackChoice": choice}
    if choice == "change":
        values["stackReplacement"] = "Use Vue 3 from the Library"
    response = decide(client, signed_in, outside, key=key, **values)
    assert response.status_code == 200, response.json()
    assert decide(client, signed_in, outside, key=key, **values).json() == response.json()
    assert len(rows(db, t.approval)) == 1
    assert decide(client, signed_in, outside, **values).status_code == 412
    assert len(rows(db, t.approval)) == 1
    current = one(db, t.request)
    assert current.status == status
    assert current.outside_stack_choice["digest"] == outside.digest
    assert current.outside_stack_choice["choice"] == choice
    if choice == "continue":
        assert current.current_stage_id == app.state.registry.workflows["feature"].per_task[0]
    if choice == "change":
        assert current.current_stage_id == "system_design"
        assert "Vue 3" in current.design_feedback
    if choice == "wait":
        assert current.blocked_reason == "library_update_required"


def test_changed_plan_requires_choice_again(client, db, engine, signed_in, outside):
    # Lựa chọn của kế hoạch trước không có hiệu lực ở cổng hiện tại.
    with engine.begin() as conn:
        conn.execute(
            update(t.request)
            .where(t.request.c.id == outside.request_id)
            .values(outside_stack_choice={"digest": "0" * 64, "choice": "continue", "stacks": []})
        )
    assert_blocked(decide(client, signed_in, outside), "outside_stack_choice_required")


def test_server_computes_version_support():
    from aegisflow.api.outside_stacks import outside_stacks

    value = design().model_copy(
        update={
            "stack": (
                DesignStack(
                    id="vue", name="vue", version="2", library_id="vue", in_library=True, reason="Legacy UI"
                ),
            )
        }
    )
    assert [item.version for item in outside_stacks(value, {"vue": {"vue": "3"}})] == ["2"]
    assert outside_stacks(value, {"vue": {"vue": "2"}}) == ()


def test_locked_choice_is_refused_by_api(client, signed_in, outside):
    assert_blocked(
        decide(client, signed_in, outside, outsideStackChoice="wait"), "library_import_unavailable"
    )


def test_bundled_library_does_not_imply_content_import(client, app, signed_in, outside):
    app.state.settings = app.state.settings.model_copy(update={"library": "bundled"})
    assert_blocked(
        decide(client, signed_in, outside, outsideStackChoice="wait"), "library_import_unavailable"
    )


def test_continue_appears_in_existing_library_list(client, signed_in, outside):
    assert decide(client, signed_in, outside, outsideStackChoice="continue").status_code == 200
    response = client.get("/api/v1/library/outside")
    assert response.status_code == 200
    assert any(
        item["name"] == "vue 2" and item["ecosystem"] == "stack" for item in response.json()["packages"]
    )


def test_locked_recreate_is_refused(client, db, signed_in, outside):
    from aegisflow.db.engine import etag_of
    from tests.api.test_decisions import base_url, headers_for

    response = client.post(
        base_url(outside) + "/recreate-library",
        json={"revision": 1},
        headers=headers_for(signed_in, outside) | {"If-Match": etag_of(outside.request_id, 1)},
    )
    assert_blocked(response, "library_import_unavailable")


def test_recreate_uses_new_library_and_requires_design_and_approval(
    client, db, engine, app, settings, signed_in, outside
):
    from pathlib import Path

    from aegisflow.context import agent_versions
    from aegisflow.contracts.library import LibraryPolicy
    from aegisflow.db.engine import etag_of
    from aegisflow.library.loader import read_library
    from tests.api.test_decisions import base_url, headers_for

    app.state.settings = app.state.settings.model_copy(
        update={"library": "bundled", "library_content_import": "on"}
    )
    assert decide(client, signed_in, outside, outsideStackChoice="wait").status_code == 200
    root = Path(__file__).resolve().parents[3]
    release = read_library(root / "library")
    bundle = agent_versions.with_library(
        agent_versions.installed_bundle(root, settings),
        release.files,
        LibraryPolicy(library_digest=release.digest, stages=()),
    )
    with engine.begin() as conn:
        agent_versions.save(conn, bundle, "installed", bundle.version)
    app.state.agent_bundle = bundle
    stopped = one(db, t.request)
    headers = headers_for(signed_in, outside) | {"If-Match": etag_of(stopped.id, stopped.revision)}
    response = client.post(
        base_url(outside) + "/recreate-library", json={"revision": stopped.revision}, headers=headers
    )
    assert response.status_code == 201, response.json()
    assert (
        client.post(
            base_url(outside) + "/recreate-library", json={"revision": stopped.revision}, headers=headers
        ).json()
        == response.json()
    )
    requests = rows(db, t.request)
    assert len(requests) == 2
    new = next(row for row in requests if row.id != stopped.id)
    assert new.status == "planning"
    assert new.agent_version == bundle.version
    assert new.design_choice == "always"
    assert new.design_scope is None
    assert new.outside_stack_choice is None
    assert rows(db, t.approval, request_id=new.id) == []


def test_snapshot_exposes_server_stack_list(client, signed_in, outside):
    response = client.get(f"/api/v1/projects/{outside.project_id}/snapshot")
    assert response.status_code == 200
    gate = next(row for row in response.json()["gates"] if row["gateRunId"] == outside.gate_run_id)
    assert [(item["name"], item["version"]) for item in gate["outsideStacks"]] == [("vue", "2")]
    assert gate["canImportLibrary"] is False


def test_outside_list_query_has_project_scope_and_explain(engine, owner, outside):
    from sqlalchemy import text

    from aegisflow.api.library_outside import _planned_query
    from aegisflow.api.sessions import Actor

    with engine.connect() as conn:
        query = _planned_query(Actor(id=owner, kind="owner"))
        sql = str(query.compile(dialect=conn.dialect, compile_kwargs={"literal_binds": True}))
        explanation = conn.scalars(text("EXPLAIN (ANALYZE, FORMAT TEXT) " + sql)).all()
    assert "project_member" in sql
    assert "actor_id" in sql
    assert any("Execution Time:" in line for line in explanation)


def test_changed_plan_invalidates_the_stopped_choice(client, db, engine, app, signed_in, outside):
    from aegisflow.db.engine import etag_of
    from tests.api.test_decisions import base_url, headers_for

    app.state.settings = app.state.settings.model_copy(
        update={"library": "bundled", "library_content_import": "on"}
    )
    assert decide(client, signed_in, outside, outsideStackChoice="wait").status_code == 200
    with engine.begin() as conn:
        conn.execute(update(t.plan).where(t.plan.c.request_id == outside.request_id).values(digest="0" * 64))
    current = one(db, t.request)
    response = client.post(
        base_url(outside) + "/recreate-library",
        json={"revision": current.revision},
        headers=headers_for(signed_in, outside) | {"If-Match": etag_of(current.id, current.revision)},
    )
    assert_blocked(response, "not_applicable")
