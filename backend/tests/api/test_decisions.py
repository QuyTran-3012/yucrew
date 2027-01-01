import json
import threading
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime
from pathlib import Path

import pytest
from sqlalchemy import insert, select, text, update

from aegisflow.api import decisions
from aegisflow.db import tables
from aegisflow.db.engine import etag_of
from aegisflow.settings import Settings

TEST_SETTINGS = Settings(database_url="test", data_dir=Path("/tmp"))

SHA_BASE, SHA_HEAD = "a" * 40, "b" * 40


@pytest.fixture
def project(member_project, bind_repository) -> str:
    project_id = member_project("alpha")
    bind_repository(project_id)
    return project_id


def base_url(seeded):
    return f"/api/v1/projects/{seeded.project_id}/requests/{seeded.request_id}"


def decision_body(seeded, **over):
    return {
        "gateRunId": seeded.gate_run_id,
        "gate": seeded.kind,
        "revision": 1,
        "digest": seeded.digest,
        "decision": "approve",
    } | over


def headers_for(headers, seeded, revision=1, key=None):
    return headers | {
        "Idempotency-Key": key or uuid.uuid4().hex,
        "If-Match": etag_of(seeded.gate_run_id, revision),
    }


def decide(client, headers, seeded, *, key=None, if_match_revision=None, **over):
    body = decision_body(seeded, **over)
    revision = body["revision"] if if_match_revision is None else if_match_revision
    return client.post(
        f"{base_url(seeded)}/approvals", json=body, headers=headers_for(headers, seeded, revision, key)
    )


def rows(db, table, **where):
    db.rollback()
    query = select(table)
    for name, value in where.items():
        query = query.where(table.c[name] == value)
    return db.execute(query).all()


def one(db, table, **where):
    [row] = rows(db, table, **where)
    return row


def assert_blocked(response, *reasons):
    body = response.json()
    assert (response.status_code, body.get("kind"), body.get("reasons")) == (422, "blocked", list(reasons)), (
        body
    )


def assert_undecided(db, seeded):
    assert rows(db, tables.approval) == []
    assert one(db, tables.gate, gate_run_id=seeded.gate_run_id).revision == 1
    assert one(db, tables.request, id=seeded.request_id).revision == 1
    assert rows(db, tables.event) == []
    assert rows(db, tables.outbox) == []


def test_two_keys_on_one_gate_record_one_decision(client, db, engine, signed_in, project, seed_gate):
    seeded = seed_gate(project)
    barrier = threading.Barrier(3)

    def tab(_):
        barrier.wait()
        return decide(client, signed_in, seeded)

    with ThreadPoolExecutor(2) as pool:
        with engine.connect() as holder, holder.begin():
            # Giữ khóa request để cả hai lệnh chắc chắn cùng chờ rồi mới đọc trạng thái.
            holder.execute(
                select(tables.request.c.id).where(tables.request.c.id == seeded.request_id).with_for_update()
            )
            results = [pool.submit(tab, n) for n in range(2)]
            barrier.wait()
            waiting = text(
                "SELECT count(*) FROM pg_stat_activity WHERE datname = current_database()"
                " AND wait_event_type = 'Lock'"
            )
            deadline = time.monotonic() + 10
            while True:
                db.rollback()
                if db.scalar(waiting) == 2:
                    break
                assert time.monotonic() < deadline, "both commands must wait for the request lock"
                time.sleep(0.01)
        responses = sorted((r.result() for r in results), key=lambda r: r.status_code)
    assert [r.status_code for r in responses] == [200, 412]
    assert responses[1].json()["current_revision"] == 2
    assert len(rows(db, tables.approval)) == 1
    assert len(rows(db, tables.event)) == 1
    assert len(rows(db, tables.outbox)) == 1


def test_missing_if_match_is_428_and_old_revision_is_412_with_reload_url(
    client, db, signed_in, project, seed_gate
):
    seeded = seed_gate(project)
    reload_url = f"/api/v1/projects/{project}/snapshot"
    missing = client.post(
        f"{base_url(seeded)}/approvals",
        json=decision_body(seeded),
        headers=signed_in | {"Idempotency-Key": "k1"},
    )
    assert (missing.status_code, missing.json()["reload_url"]) == (428, reload_url)
    for response in (
        decide(client, signed_in, seeded, revision=2),
        decide(client, signed_in, seeded, if_match_revision=2),
    ):
        body = response.json()
        assert (response.status_code, body["current_revision"], body["reload_url"]) == (412, 1, reload_url)
    assert_undecided(db, seeded)


def test_wrong_digest_with_current_revision_is_412(client, db, signed_in, project, seed_gate):
    seeded = seed_gate(project)
    response = decide(client, signed_in, seeded, digest="0" * 64)
    assert (response.status_code, response.json()["current_revision"]) == (412, 1)
    assert_undecided(db, seeded)


def test_replay_after_the_gate_moved_on_returns_the_stored_decision(
    client, db, signed_in, project, seed_gate
):
    seeded = seed_gate(project)
    first = decide(client, signed_in, seeded, key="k1")
    assert first.status_code == 200
    replay = decide(client, signed_in, seeded, key="k1")
    assert (replay.status_code, replay.json()) == (200, first.json())
    assert decide(client, signed_in, seeded).status_code == 412
    assert len(rows(db, tables.approval)) == 1
    assert len(rows(db, tables.event)) == 1
    assert len(rows(db, tables.outbox)) == 1


def test_decision_state_event_outbox_and_receipt_commit_together(
    client, db, owner, signed_in, project, seed_gate, clock, monkeypatch
):
    seeded = seed_gate(project)

    def fail(*args, **kwargs):
        raise RuntimeError

    with monkeypatch.context() as patched:
        patched.setattr(decisions, "append_event", fail)
        assert decide(client, signed_in, seeded, key="k1").status_code == 500
    assert_undecided(db, seeded)
    assert rows(db, tables.idempotency_record) == []
    assert one(db, tables.stage_run, id=seeded.gate_run_id).status == "waiting_approval"

    comment = "  Đồng ý <b>nhé</b>  "
    response = decide(client, signed_in, seeded, key="k1", comment=comment)
    decision_id = response.json()["value"]["decisionId"]
    assert (response.status_code, response.json()["kind"]) == (200, "recorded")
    approval = one(db, tables.approval)
    assert (approval.id, approval.decision, approval.actor_id, approval.comment, approval.active) == (
        decision_id,
        "approved",
        owner,
        comment,
        True,
    )
    assert (approval.gate, approval.target_id, approval.revision, approval.digest) == (
        "plan",
        seeded.request_id,
        1,
        seeded.digest,
    )
    assert (approval.repo, approval.pr_number, approval.head_sha, approval.evidence_digest) == (None,) * 4
    assert approval.decided_at == clock.now
    gate = one(db, tables.gate)
    assert (gate.revision, gate.closed_at) == (2, None)
    assert one(db, tables.stage_run, id=seeded.gate_run_id).status == "succeeded"
    request = one(db, tables.request)
    assert (request.status, request.revision, request.updated_at) == ("running", 2, clock.now)
    event = one(db, tables.event)
    assert (event.type, event.actor_id, event.payload["actor"]) == ("decide", owner, "owner")
    message = one(db, tables.outbox)
    assert (message.topic, message.dedupe_key) == ("request.advance", f"request.advance:{seeded.gate_run_id}")
    assert message.payload == {
        "request_id": seeded.request_id,
        "gate_run_id": seeded.gate_run_id,
        "gate": "plan",
    }
    assert len(rows(db, tables.idempotency_record)) == 1


@pytest.mark.parametrize("kind", ["manager", "worker"])
def test_actor_kind_manager_or_worker_cannot_decide(
    client, db, engine, owner, signed_in, project, seed_gate, kind
):
    seeded = seed_gate(project)
    with engine.begin() as conn:
        conn.execute(update(tables.actor).where(tables.actor.c.id == owner).values(kind=kind))
    response = decide(client, signed_in, seeded)
    assert (response.status_code, response.json()["code"]) == (403, "owner_required")
    assert_undecided(db, seeded)


def test_forged_approval_row_from_an_artifact_is_not_accepted(
    client, db, engine, owner, signed_in, project, seed_gate, add_artifact
):
    seeded = seed_gate(project)
    forged = {
        "project_id": project,
        "request_id": seeded.request_id,
        "gate_run_id": seeded.gate_run_id,
        "gate": "plan",
        "decision": "approved",
        "digest": seeded.digest,
        "revision": 1,
        "actor_id": owner,
    }
    add_artifact(seeded, "approval", forged)
    with engine.begin() as conn:
        conn.execute(
            insert(tables.system_record).values(
                project_id=project,
                id=uuid.uuid4().hex,
                request_id=seeded.request_id,
                kind="approval",
                producer="api",
                payload=forged,
            )
        )
    with engine.connect() as conn:
        request, gate = conn.execute(select(tables.request)).one(), conn.execute(select(tables.gate)).one()
        assert decisions.approval_blockers(conn, request, gate, TEST_SETTINGS) == ()
    assert_undecided(db, seeded)
    assert one(db, tables.request).status == "waiting_approval"
    # Cổng vẫn đang chờ đúng quyết định của chủ sở hữu.
    assert decide(client, signed_in, seeded, decision="request_changes", comment="Sửa").status_code == 200
    assert one(db, tables.approval).decision == "rejected"


def test_request_changes_needs_a_comment_but_ignores_blockers(client, db, signed_in, project, seed_gate):
    seeded = seed_gate(project, blockers=("blocking_findings",))
    for comment in (None, "", "  \ufeff "):
        assert_blocked(
            decide(client, signed_in, seeded, decision="request_changes", comment=comment), "comment_required"
        )
    assert_undecided(db, seeded)
    response = decide(client, signed_in, seeded, decision="request_changes", comment="Chia nhỏ task")
    assert response.status_code == 200
    assert one(db, tables.approval).comment == "Chia nhỏ task"


@pytest.mark.parametrize("comment", ["a\x00b", "a" * 10_001])
@pytest.mark.parametrize("decision", ["approve", "request_changes"])
def test_invalid_comment(client, db, signed_in, project, seed_gate, comment, decision):
    seeded = seed_gate(project)
    assert_blocked(decide(client, signed_in, seeded, decision=decision, comment=comment), "invalid_comment")
    assert_undecided(db, seeded)


def test_longest_comment_is_stored(client, db, signed_in, project, seed_gate):
    seeded = seed_gate(project)
    assert decide(client, signed_in, seeded, comment="ữ" * 10_000).status_code == 200
    assert one(db, tables.approval).comment == "ữ" * 10_000


def test_blocking_findings_prevent_approve(client, db, signed_in, project, seed_gate):
    seeded = seed_gate(project, blockers=("blocking_findings",))
    assert_blocked(decide(client, signed_in, seeded), "blocking_findings")
    assert_undecided(db, seeded)


def test_design_approval_needs_a_passing_design_check(client, signed_in, project, seed_gate, add_artifact):
    seeded = seed_gate(project, "design", workflow="ui-feature", touches_ui=True)
    assert_blocked(decide(client, signed_in, seeded), "design_check_required")
    add_artifact(seeded, "design_check", {"passed": True})
    assert decide(client, signed_in, seeded).status_code == 200


def add_pr_artifacts(engine, add_artifact, seeded, *, passing=True, ui=False, broken=None):
    """Bằng chứng đủ cho một cổng PR, giống fixture web."""
    with engine.begin() as conn:
        plan_digest = conn.scalar(select(tables.plan.c.digest))

    def add(kind, content, **over):
        content = content | (broken or {}).get(kind, {})
        return add_artifact(seeded, kind, content, head_sha=SHA_HEAD, **over)

    verify = add(
        "verify",
        {
            "passed": passing,
            "scope": "request",
            "head_sha": SHA_HEAD,
            "suites": [{"executed": 1, "failed": 0}],
            "commands": [{"exit_code": 0}],
        },
    )
    security = add("security", {"passed": True, "findings": []})
    review = add("review", {"verdict": "approve", "must_fix": []})
    evidence_digest = "c" * 64
    browser_qa = add("browser_qa", {"passed": True}) if ui else None
    add(
        "evidence",
        {
            "head_sha": SHA_HEAD,
            "base_sha": SHA_BASE,
            "plan_digest": plan_digest,
            "verify_id": verify,
            "security_id": security,
            "review_id": review,
            "browser_qa_id": browser_qa,
            "criteria": [{"result": "pass", "artifact_ids": [verify]}],
        },
        sha256=evidence_digest,
    )
    add(
        "pr",
        {
            "head_sha": SHA_HEAD,
            "base_sha": SHA_BASE,
            "evidence_digest": evidence_digest,
            "repo": "example/repo",
            "number": 7,
        },
    )
    with engine.begin() as conn:
        for code in ("required_suites", "branch_up_to_date", "match_head_commit", "protected_branch"):
            conn.execute(
                insert(tables.pr_check).values(
                    project_id=seeded.project_id,
                    id=uuid.uuid4().hex,
                    request_id=seeded.request_id,
                    head_sha=SHA_HEAD,
                    code=code,
                    passed=True,
                )
            )


def blockers_read_only(engine):
    with engine.connect() as conn:
        conn = conn.execution_options(postgresql_readonly=True)
        with conn.begin():
            request = conn.execute(select(tables.request)).one()
            gate = conn.execute(select(tables.gate)).one()
            return decisions.approval_blockers(conn, request, gate, TEST_SETTINGS)


def test_simulated_pr_approval_remains_unavailable(
    client, db, engine, signed_in, project, seed_gate, add_artifact
):
    seeded = seed_gate(project, "pr", base_sha=SHA_BASE, head_sha=SHA_HEAD)
    missing = blockers_read_only(engine)
    assert set(missing) == {
        "evidence_missing",
        "evidence_stale",
        "verify_required",
        "blocking_findings",
        "review_required",
        "merge_protection_required",
        "capability_unavailable",
    }
    assert_blocked(decide(client, signed_in, seeded), *missing)
    add_pr_artifacts(engine, add_artifact, seeded)
    assert blockers_read_only(engine) == ("capability_unavailable",)
    assert_blocked(decide(client, signed_in, seeded), "capability_unavailable")
    assert_undecided(db, seeded)


@pytest.mark.parametrize(
    ("broken", "reason"),
    [
        ({}, None),
        ({"evidence": {"base_sha": "d" * 40}}, "evidence_stale"),
        ({"evidence": {"head_sha": "d" * 40}}, "evidence_stale"),
        ({"evidence": {"plan_digest": "d" * 64}}, "evidence_stale"),
        ({"evidence": {"criteria": [{"result": "unverified", "artifact_ids": ["x"]}]}}, "evidence_stale"),
        ({"evidence": {"criteria": [{"result": "pass", "artifact_ids": []}]}}, "evidence_stale"),
        ({"evidence": {"verify_id": "old"}}, "evidence_stale"),
        ({"evidence": {"security_id": "old"}}, "evidence_stale"),
        ({"evidence": {"review_id": "old"}}, "evidence_stale"),
        ({"evidence": {"browser_qa_id": "old"}}, "evidence_stale"),
        ({"browser_qa": {"passed": False}}, "browser_qa_required"),
        ({"security": {"findings": [{"status": "open", "severity": "high"}]}}, "blocking_findings"),
    ],
)
def test_each_broken_pr_evidence_field_blocks_with_its_reason(
    engine, project, seed_gate, add_artifact, broken, reason
):
    seeded = seed_gate(
        project, "pr", workflow="ui-feature", touches_ui=True, base_sha=SHA_BASE, head_sha=SHA_HEAD
    )
    add_pr_artifacts(engine, add_artifact, seeded, ui=True, broken=broken)
    expected = (reason, "capability_unavailable") if reason else ("capability_unavailable",)
    assert blockers_read_only(engine) == expected


def test_stored_blockers_are_listed_once(engine, project, seed_gate):
    seed_gate(project, "pr", blockers=("capability_unavailable",))
    assert blockers_read_only(engine).count("capability_unavailable") == 1


def test_pr_change_request_keeps_the_head_and_requeues_tasks(
    client, db, engine, signed_in, project, seed_gate, add_artifact, app
):
    seeded = seed_gate(project, "pr", base_sha=SHA_BASE, head_sha=SHA_HEAD, merge={"state": "x"})
    add_pr_artifacts(engine, add_artifact, seeded, passing=False)
    with engine.begin() as conn:
        conn.execute(update(tables.task).values(status="completed"))
    assert decide(client, signed_in, seeded, decision="request_changes", comment="Sửa").status_code == 200
    approval = one(db, tables.approval)
    assert (approval.repo, approval.pr_number, approval.target_branch) == ("example/repo", 7, "main")
    assert (approval.base_sha, approval.head_sha, approval.evidence_digest) == (
        SHA_BASE,
        SHA_HEAD,
        seeded.digest,
    )
    assert (approval.decision, approval.active) == ("rejected", False)
    gate = one(db, tables.gate)
    assert (gate.closed_reason, gate.revision) == ("superseded", 2)
    request = one(db, tables.request)
    assert (request.status, request.head_sha, request.merge) == ("running", SHA_HEAD, None)
    assert request.current_stage_id == app.state.registry.workflows["small-change"].per_task[0]
    assert one(db, tables.task).status == "queued"
    assert one(db, tables.outbox).topic == "request.advance"


def test_pr_change_request_without_a_pr_to_point_at_is_blocked(client, db, signed_in, project, seed_gate):
    seeded = seed_gate(project, "pr", base_sha=SHA_BASE, head_sha=SHA_HEAD)
    assert_blocked(
        decide(client, signed_in, seeded, decision="request_changes", comment="Sửa"), "evidence_missing"
    )
    assert_undecided(db, seeded)


@pytest.mark.parametrize(
    ("workflow", "touches_ui", "tasks", "group", "task_stage"),
    [
        ("small-change", False, None, "per_task", True),
        ("ui-feature", True, None, "design", False),
        ("bugfix", False, {"TASK-2": ["TASK-1"], "TASK-1": []}, "after_plan", True),
    ],
)
def test_plan_approval_points_to_the_next_unskipped_stage(
    client, db, app, signed_in, project, seed_gate, workflow, touches_ui, tasks, group, task_stage
):
    seeded = seed_gate(project, workflow=workflow, tasks=tasks, touches_ui=touches_ui)
    before = len(rows(db, tables.stage_run))
    assert decide(client, signed_in, seeded).status_code == 200
    definition = app.state.registry.workflows[workflow]
    stages = definition.design.stages if group == "design" else getattr(definition, group)
    request = one(db, tables.request)
    assert (request.status, request.current_stage_id) == ("running", stages[0])
    steps = app.state.registry.expand(
        workflow,
        decisions.request_flags(request),
        {key: deps for key, deps in (tasks or {"TASK-1": []}).items()},
    )
    step = steps[request.cursor]
    assert (step.stage_id, step.skipped, step.task_key is not None) == (stages[0], False, task_stage)
    if workflow == "bugfix":
        assert step.task_key == "TASK-1"  # thứ tự phụ thuộc, không phải thứ tự trong plan
    assert len(rows(db, tables.stage_run)) == before  # Worker của K04 mới tạo stage run


def test_expansion_follows_task_dependencies(app):
    registry = app.state.registry
    definition = registry.workflows["feature"]
    flags = decisions.RequestFlags(touches_ui=False, touches_backend=True, has_approved_baseline=False)
    steps = registry.expand(
        "feature", flags, {"TASK-3": ["TASK-2"], "TASK-1": [], "TASK-2": ["TASK-1"], "TASK-4": []}
    )
    per_task = len(definition.per_task)
    start = next(index for index, step in enumerate(steps) if step.task_key is not None)
    chunk = steps[start : start + 4 * per_task]
    assert [step.task_key for step in chunk[::per_task]] == ["TASK-1", "TASK-2", "TASK-3", "TASK-4"]
    assert [step.stage_id for step in chunk[:per_task]] == list(definition.per_task)
    assert [step.stage_id for step in steps[start + 4 * per_task :]] == list(definition.final.stages)
    assert all(step.task_key is None for step in steps[start + 4 * per_task :])


def test_plan_change_request_supersedes_design_and_pr_gates(
    client, db, app, engine, owner, signed_in, project, seed_gate, add_gate
):
    seeded = seed_gate(project, workflow="ui-feature", touches_ui=True)
    design = add_gate(project, seeded.request_id, "design", "ui-feature")
    pr = add_gate(project, seeded.request_id, "pr", "ui-feature")
    with engine.begin() as conn:
        conn.execute(
            insert(tables.approval).values(
                project_id=project,
                id=uuid.uuid4().hex,
                request_id=seeded.request_id,
                gate_run_id=design.gate_run_id,
                gate="design",
                target_id=seeded.request_id,
                revision=1,
                digest=design.digest,
                decision="approved",
                actor_id=owner,
            )
        )
        conn.execute(
            update(tables.stage_run)
            .where(tables.stage_run.c.id == design.gate_run_id)
            .values(status="succeeded")
        )
    response = decide(client, signed_in, seeded, decision="request_changes", comment="Làm lại")
    assert response.status_code == 200
    request = one(db, tables.request)
    registry = app.state.registry
    plan_stage = next(
        stage
        for stage in registry.workflows["ui-feature"].planning
        if any(output.name == "plan" for output in registry.stages[stage].outputs)
    )
    assert (request.status, request.current_stage_id, request.revision) == ("planning", plan_stage, 2)
    assert one(db, tables.stage_run, id=seeded.gate_run_id).status == "failed"
    decided = one(db, tables.gate, gate_run_id=design.gate_run_id)
    pending = one(db, tables.gate, gate_run_id=pr.gate_run_id)
    for gate in (decided, pending):
        assert (gate.closed_reason, gate.revision) == ("superseded", 2)
        assert gate.closed_at is not None
    assert one(db, tables.approval, gate_run_id=design.gate_run_id).active is False
    assert one(db, tables.approval, gate_run_id=seeded.gate_run_id).active is True
    assert one(db, tables.stage_run, id=design.gate_run_id).status == "succeeded"
    assert one(db, tables.stage_run, id=pr.gate_run_id).status == "cancelled"
    message = one(db, tables.outbox)
    assert (message.topic, message.dedupe_key) == (
        "request.advance",
        f"request.advance:{seeded.gate_run_id}",
    )


@pytest.mark.parametrize(("revise", "expected"), [("design", "system_design"), ("plan", "plan")])
def test_plan_return_selects_revision_target(client, db, signed_in, project, seed_gate, revise, expected):
    seeded = seed_gate(
        project, workflow="feature", design_choice="auto", design_scope="delta", base_sha=SHA_BASE
    )
    response = decide(client, signed_in, seeded, decision="request_changes", comment="Revise", revise=revise)
    assert response.status_code == 200
    assert one(db, tables.request, id=seeded.request_id).current_stage_id == expected
    assert one(db, tables.event).payload["revise"] == revise


def test_plan_return_requires_target_when_design_exists(client, signed_in, project, seed_gate):
    seeded = seed_gate(project, workflow="feature", design_choice="auto", design_scope="delta")
    response = decide(client, signed_in, seeded, decision="request_changes", comment="Revise")
    assert_blocked(response, "revise_required")


@pytest.mark.parametrize(("scope", "expected"), [("delta", None), ("full", "pending")])
def test_design_return_resets_review_state_for_scope(
    client, db, engine, signed_in, project, seed_gate, scope, expected
):
    seeded = seed_gate(project, workflow="feature", design_choice="auto", design_scope=scope)
    with engine.begin() as conn:
        conn.execute(
            update(tables.request)
            .where(tables.request.c.id == seeded.request_id)
            .values(design_review_state="reviewed", design_review_repaired_digest="a" * 64)
        )
    response = decide(
        client, signed_in, seeded, decision="request_changes", comment="Revise", revise="design"
    )
    assert response.status_code == 200
    request = one(db, tables.request, id=seeded.request_id)
    assert (request.design_review_state, request.design_review_repaired_digest) == (expected, None)


def test_ui_design_return_preserves_system_design_review(client, db, engine, signed_in, project, seed_gate):
    seeded = seed_gate(project, "design", workflow="ui-feature", touches_ui=True)
    with engine.begin() as conn:
        conn.execute(
            update(tables.request)
            .where(tables.request.c.id == seeded.request_id)
            .values(design_review_state="reviewed", design_review_repaired_digest="a" * 64)
        )
    response = decide(client, signed_in, seeded, decision="request_changes", comment="Revise UI")
    assert response.status_code == 200
    request = one(db, tables.request, id=seeded.request_id)
    assert (request.design_review_state, request.design_review_repaired_digest) == ("reviewed", "a" * 64)


@pytest.mark.parametrize("revise", ["plan", "design"])
def test_plan_return_revokes_running_planner(client, db, engine, app, signed_in, project, seed_gate, revise):
    seeded = seed_gate(project, workflow="feature", design_choice="auto", design_scope="delta")
    run_id, attempt_id, review_id, review_attempt = (uuid.uuid4().hex for _ in range(4))
    with engine.begin() as conn:
        request = conn.execute(select(tables.request).where(tables.request.c.id == seeded.request_id)).one()
        steps = decisions.request_steps(conn, app.state.registry, request)
        index = next(i for i, step in enumerate(steps) if step.stage_id == "plan")
        conn.execute(
            insert(tables.stage_run).values(
                project_id=project,
                id=run_id,
                request_id=seeded.request_id,
                stage_id="plan",
                scope="request",
                step_index=index,
                revision=1,
                status="running",
            )
        )
        conn.execute(
            insert(tables.attempt).values(
                project_id=project,
                id=attempt_id,
                stage_run_id=run_id,
                request_id=seeded.request_id,
                generation=1,
                policy_epoch=1,
            )
        )
        review_index = next(i for i, step in enumerate(steps) if step.stage_id == "system_design_review")
        conn.execute(
            insert(tables.stage_run).values(
                project_id=project,
                id=review_id,
                request_id=seeded.request_id,
                stage_id="system_design_review",
                scope="request",
                step_index=review_index,
                revision=1,
                status="running",
            )
        )
        conn.execute(
            insert(tables.attempt).values(
                project_id=project,
                id=review_attempt,
                stage_run_id=review_id,
                request_id=seeded.request_id,
                generation=1,
                policy_epoch=1,
            )
        )
    response = decide(client, signed_in, seeded, decision="request_changes", comment="Revise", revise=revise)
    assert response.status_code == 200
    assert one(db, tables.stage_run, id=run_id).status == "cancelled"
    attempt = one(db, tables.attempt, id=attempt_id)
    assert attempt.ended_at is not None and attempt.outcome == "cancelled" and not attempt.holds_write
    assert one(db, tables.stage_run, id=review_id).status == ("running" if revise == "plan" else "cancelled")
    assert (one(db, tables.attempt, id=review_attempt).ended_at is None) == (revise == "plan")


def test_plan_return_restarts_scaffold_planner(client, db, signed_in, project, seed_gate):
    seeded = seed_gate(project, workflow="scaffold")
    response = decide(client, signed_in, seeded, decision="request_changes", comment="Revise", revise="plan")
    assert response.status_code == 200
    assert one(db, tables.request, id=seeded.request_id).current_stage_id == "scaffold_plan"


def test_plan_approval_design_bundle_is_immutable(client, db, signed_in, project, seed_gate):
    from sqlalchemy.exc import IntegrityError

    seeded = seed_gate(project)
    assert decide(client, signed_in, seeded).status_code == 200
    db.rollback()
    with pytest.raises(IntegrityError), db.begin_nested():
        db.execute(
            update(tables.approval)
            .where(tables.approval.c.request_id == seeded.request_id)
            .values(design_bundle={"system_design": "changed"})
        )


@pytest.mark.parametrize(
    "changed", ["system_design", "system_design_review", "plan", "missing_file", "duplicate_writer"]
)
def test_approved_design_bundle_is_checked_at_worker_claim(
    client, db, engine, app, signed_in, project, seed_gate, changed
):
    from hashlib import sha256

    from aegisflow.contracts.artifacts import Plan
    from aegisflow.contracts.base import canonical_json, digest_of
    from aegisflow.execution.fake_plan_content import _context
    from aegisflow.manager.design_bundle import bundles
    from aegisflow.manager.plan_approval import approved_plan
    from aegisflow.orchestration.claim import NotClaimed, claim
    from aegisflow.orchestration.cli_scope import enabled_clis, gate_scope
    from aegisflow.orchestration.policy import EnginePolicy
    from tests.manager.test_refine import design, plan, task

    seeded = seed_gate(
        project, workflow="feature", design_choice="auto", design_scope="delta", base_sha=SHA_BASE
    )
    d = design().model_copy(update={"scope": "delta"})
    review = {"design_digest": digest_of(d), "same_cli": False, "findings": []}
    with engine.begin() as conn:
        req = conn.execute(select(tables.request).where(tables.request.c.id == seeded.request_id)).one()
        value = plan(task(allowed_files=("docs/architecture/decision.md",), design_refs=("decision",)))
        if changed == "missing_file":
            value = value.model_copy(
                update={"tasks": (value.tasks[0].model_copy(update={"allowed_files": ("src/a.py",)}),)}
            )
        elif changed == "duplicate_writer":
            value = value.model_copy(
                update={"tasks": (*value.tasks, task("TASK-2", allowed_files=("docs/**",)))}
            )
        value = value.model_copy(
            update={"workflow": "feature", "base_sha": req.base_sha, "design_digest": digest_of(d)}
        )
        value = value.model_copy(update={"digest": digest_of(value, {"digest"})})
        Plan.model_validate(value.model_dump(mode="json"))
        old = conn.execute(select(tables.artifact).where(tables.artifact.c.request_id == req.id)).one()
        for kind, content in (
            ("system_design", d.model_dump(mode="json")),
            ("system_design_review", review),
            ("context_pack", _context(req.base_sha, app.state.registry).model_dump(mode="json")),
        ):
            digest = sha256(canonical_json(content)).hexdigest()
            conn.execute(
                insert(tables.artifact).values(
                    dict(old._mapping)
                    | {
                        "id": uuid.uuid4().hex,
                        "kind": kind,
                        "content": content,
                        "sha256": digest,
                        "blob_sha256": digest,
                    }
                )
            )
        conn.execute(
            update(tables.plan)
            .where(tables.plan.c.request_id == req.id)
            .values(payload=value.model_dump(mode="json"), digest=value.digest)
        )
        bundle = bundles(conn, ((project, req.id),))[(project, req.id)]
        latest = conn.execute(select(tables.plan).where(tables.plan.c.request_id == req.id)).one()
        scope = gate_scope(conn, app.state.registry, latest, enabled_clis(conn))
        conn.execute(
            update(tables.gate)
            .where(tables.gate.c.gate_run_id == seeded.gate_run_id)
            .values(digest=value.digest, design_bundle=bundle, revision=2, **scope)
        )
    response = decide(client, signed_in, seeded, digest=value.digest, revision=2)
    if changed in ("missing_file", "duplicate_writer"):
        assert_blocked(response, "plan_design_invalid")
        return
    assert response.status_code == 200
    with engine.begin() as conn:
        assert approved_plan(conn, project, seeded.request_id) is not None
        if changed == "plan":
            revised = value.model_copy(
                update={"tasks": (value.tasks[0].model_copy(update={"title": "Changed task"}),)}
            )
            revised = revised.model_copy(update={"digest": digest_of(revised, {"digest"})})
            conn.execute(
                update(tables.plan)
                .where(tables.plan.c.request_id == seeded.request_id)
                .values(payload=revised.model_dump(mode="json"), digest=revised.digest)
            )
        else:
            original = conn.scalar(
                select(tables.artifact.c.content).where(
                    tables.artifact.c.request_id == seeded.request_id, tables.artifact.c.kind == changed
                )
            )
            revised_content = dict(original)
            if changed == "system_design":
                revised_content["change_reason"] = "Changed after approval"
            else:
                revised_content["same_cli"] = not revised_content["same_cli"]
            digest = sha256(canonical_json(revised_content)).hexdigest()
            conn.execute(
                update(tables.artifact)
                .where(tables.artifact.c.request_id == seeded.request_id, tables.artifact.c.kind == changed)
                .values(content=revised_content, sha256=digest, blob_sha256=digest)
            )
        req = conn.execute(select(tables.request).where(tables.request.c.id == seeded.request_id)).one()
        steps = decisions.request_steps(conn, app.state.registry, req)
        step = next((i, s) for i, s in enumerate(steps) if s.task_key == "TASK-1" and not s.skipped)
        run_id = uuid.uuid4().hex
        conn.execute(
            insert(tables.stage_run).values(
                project_id=project,
                request_id=req.id,
                id=run_id,
                stage_id=step[1].stage_id,
                task_id=seeded.task_ids["TASK-1"],
                scope="task",
                step_index=step[0],
                plan_version=1,
                revision=1,
                status="queued",
            )
        )
        result = claim(conn, project, run_id, "test", policy=EnginePolicy(), registry=app.state.registry)
        assert isinstance(result, NotClaimed)
        assert result.reason == "gate"


def test_design_change_request_goes_back_to_the_first_design_stage(
    client, db, app, signed_in, project, seed_gate
):
    seeded = seed_gate(project, "design", workflow="ui-feature", touches_ui=True)
    response = decide(client, signed_in, seeded, decision="request_changes", comment=" Đổi màu ")
    assert response.status_code == 200
    request = one(db, tables.request)
    first = app.state.registry.workflows["ui-feature"].design.stages[0]
    assert (request.status, request.current_stage_id, request.design_feedback) == (
        "running",
        first,
        " Đổi màu ",
    )
    gate = one(db, tables.gate)
    assert (gate.closed_reason, gate.revision) == ("superseded", 2)
    assert one(db, tables.approval).active is False


def test_unknown_or_foreign_gates_look_missing(client, db, signed_in, project, seed_gate, member_project):
    seeded = seed_gate(project)
    other = seed_gate(member_project("beta"))
    for over in (
        {"gateRunId": "missing"},
        {"gateRunId": other.gate_run_id},
        {"gateRunId": "a\x00b"},
        {"gate": "pr"},
    ):
        response = decide(client, signed_in, seeded, **over)
        assert (response.status_code, response.json()["code"]) == (404, "not_found"), over
    for request_id in ("missing", "a%00b", other.request_id):
        response = client.post(
            f"/api/v1/projects/{project}/requests/{request_id}/approvals",
            json=decision_body(seeded),
            headers=headers_for(signed_in, seeded),
        )
        assert (response.status_code, response.json()["code"]) == (404, "not_found"), request_id
    assert rows(db, tables.approval) == []


def test_only_the_newest_gate_of_a_kind_can_be_decided(client, db, signed_in, project, seed_gate, add_gate):
    older = seed_gate(project)
    newer = add_gate(project, older.request_id, "plan", "small-change", digest=older.digest)
    for decision in ("approve", "request_changes"):
        response = decide(client, signed_in, older, decision=decision, comment="x")
        assert (response.status_code, response.json().get("current_revision")) == (412, 1)
    assert_undecided(db, older)
    assert decide(client, signed_in, newer).status_code == 200
    assert decide(client, signed_in, older).status_code == 412
    assert [row.gate_run_id for row in rows(db, tables.approval)] == [newer.gate_run_id]


def test_close_pr_requires_a_current_delivered_pull_request(
    client, db, engine, signed_in, project, seed_gate
):
    seeded = seed_gate(project, "pr")
    with engine.begin() as conn:
        conn.execute(
            update(tables.request)
            .where(tables.request.c.id == seeded.request_id)
            .values(status="pr_open", base_sha=SHA_BASE, head_sha=SHA_HEAD)
        )

    def close(reason, request_id=seeded.request_id, **headers):
        return client.post(
            f"/api/v1/projects/{project}/requests/{request_id}/close-pr",
            content=json.dumps(
                {"gateRunId": seeded.gate_run_id, "revision": 1, "digest": seeded.digest, "reason": reason}
            ),
            headers=signed_in
            | {
                "Idempotency-Key": uuid.uuid4().hex,
                "Content-Type": "application/json",
                "If-Match": etag_of(seeded.gate_run_id, 1),
            }
            | headers,
        )

    assert_blocked(close("  "), "reason_required")
    assert_blocked(close("a\x00b"), "invalid_comment")
    assert_blocked(close("a" * 10_001), "invalid_comment")
    assert_blocked(close("Không cần nữa"), "not_applicable")
    assert close("x", request_id="missing").status_code == 404
    assert close("x", **{"X-CSRF-Token": "wrong"}).status_code == 403
    assert_undecided(db, seeded)
    assert rows(db, tables.idempotency_record) == []


def test_close_pr_records_intent_once_and_keeps_request_open(
    client, db, engine, signed_in, project, seed_gate, add_artifact, app
):
    seeded = delivered_green(engine, project, seed_gate, add_artifact, app)
    with engine.begin() as conn:
        conn.execute(
            update(tables.request)
            .where(tables.request.c.id == seeded.request_id)
            .values(status="pr_open", base_sha=SHA_BASE, head_sha=SHA_HEAD)
        )
        conn.execute(
            update(tables.external_operation)
            .where(tables.external_operation.c.kind == "pull_request")
            .values(receipt={"number": 7, "owner": "example", "name": "repo"})
        )
    approved = decide(client, signed_in, seeded, digest="c" * 64)
    assert approved.status_code == 200
    gate_revision = one(db, tables.gate, gate_run_id=seeded.gate_run_id).revision
    key = uuid.uuid4().hex
    url = f"{base_url(seeded)}/close-pr"
    payload = {
        "gateRunId": seeded.gate_run_id,
        "revision": gate_revision,
        "digest": "c" * 64,
        "reason": "No longer needed",
    }
    headers = headers_for(signed_in, seeded, revision=gate_revision, key=key)
    first = client.post(url, json=payload, headers=headers)
    second = client.post(url, json=payload, headers=headers)
    assert first.status_code == second.status_code == 200
    second_key = client.post(
        url,
        json=payload,
        headers=headers_for(signed_in, seeded, revision=gate_revision),
    )
    assert_blocked(second_key, "close_in_progress")
    assert len(rows(db, tables.external_operation, kind="close_pr")) == 1
    operation = one(db, tables.external_operation, kind="close_pr")
    assert (operation.status, operation.base_sha, operation.head_sha) == ("intended", SHA_BASE, SHA_HEAD)
    assert operation.receipt | {"actor_id": "checked"} == {
        "number": 7,
        "owner": "example",
        "name": "repo",
        "reason": "No longer needed",
        "actor_id": "checked",
    }
    assert isinstance(operation.receipt["actor_id"], str) and operation.receipt["actor_id"]
    assert one(db, tables.approval, gate_run_id=seeded.gate_run_id).active is False
    assert one(db, tables.request, id=seeded.request_id).status == "pr_open"
    assert one(db, tables.request, id=seeded.request_id).merge is None
    public_rows = rows(db, tables.event) + rows(db, tables.outbox)
    assert all("No longer needed" not in str(row) for row in public_rows)


def test_close_in_progress_blocks_a_decision_without_writes(
    client, db, engine, signed_in, project, seed_gate
):
    seeded = seed_gate(project)
    with engine.begin() as conn:
        conn.execute(
            insert(tables.external_operation).values(
                project_id=project,
                id=uuid.uuid4().hex,
                request_id=seeded.request_id,
                kind="close_pr",
                base_sha=SHA_BASE,
                head_sha=SHA_HEAD,
                status="unknown",
                receipt={"number": 7},
            )
        )
    response = decide(client, signed_in, seeded)
    assert_blocked(response, "close_in_progress")
    assert_undecided(db, seeded)


def test_close_pr_stale_revision_and_digest_keep_gate_unchanged(
    client, db, engine, signed_in, project, seed_gate, add_artifact, app
):
    seeded = delivered_green(engine, project, seed_gate, add_artifact, app)
    with engine.begin() as conn:
        conn.execute(
            update(tables.request)
            .where(tables.request.c.id == seeded.request_id)
            .values(status="pr_open", base_sha=SHA_BASE, head_sha=SHA_HEAD)
        )
    base = f"{base_url(seeded)}/close-pr"
    payload = {"gateRunId": seeded.gate_run_id, "revision": 1, "digest": "c" * 64, "reason": "close"}
    old = client.post(base, json=payload, headers=headers_for(signed_in, seeded, revision=2))
    assert old.status_code == 412 and old.json()["current_revision"] == 1
    wrong = client.post(
        base,
        json=payload | {"digest": "d" * 64},
        headers=headers_for(signed_in, seeded),
    )
    assert wrong.status_code == 412 and wrong.json()["current_revision"] == 1
    assert rows(db, tables.external_operation, kind="close_pr") == []


def test_close_pr_requires_owner(client, db, engine, project, seed_gate):
    from aegisflow.api.errors import ApiError
    from aegisflow.api.sessions import Actor

    seeded = seed_gate(project)
    with engine.begin() as conn, pytest.raises(ApiError) as error:
        decisions._close_pr(
            project,
            seeded.request_id,
            decisions.ClosePrBody(
                gateRunId=seeded.gate_run_id, revision=1, digest=seeded.digest, reason="close"
            ),
            conn,
            actor=Actor(id="manager", kind="manager"),
            if_match=etag_of(seeded.gate_run_id, 1),
            now=datetime.now(UTC),
        )
    assert (error.value.status, error.value.code) == (403, "owner_required")
    assert_undecided(db, seeded)


def test_close_and_merge_intent_are_exclusive_across_connections(
    engine, project, seed_gate, add_artifact, app, owner
):
    from aegisflow.api.commands import Blocked, Recorded
    from aegisflow.api.sessions import Actor
    from aegisflow.delivery.merge_state import intend_merge, open_close

    seeded = delivered_green(engine, project, seed_gate, add_artifact, app)
    with engine.begin() as conn:
        conn.execute(
            update(tables.request)
            .where(tables.request.c.id == seeded.request_id)
            .values(status="pr_open", base_sha=SHA_BASE, head_sha=SHA_HEAD)
        )
        conn.execute(
            update(tables.external_operation)
            .where(tables.external_operation.c.kind == "pull_request")
            .values(receipt={"number": 7})
        )
    barrier = threading.Barrier(3)

    def close():
        with engine.begin() as conn:
            barrier.wait()
            return decisions._close_pr(
                project,
                seeded.request_id,
                decisions.ClosePrBody(
                    gateRunId=seeded.gate_run_id,
                    revision=1,
                    digest="c" * 64,
                    reason="close request",
                ),
                conn,
                actor=Actor(id=owner, kind="owner"),
                if_match=etag_of(seeded.gate_run_id, 1),
                now=datetime.now(UTC),
            )

    def merge():
        with engine.begin() as conn:
            barrier.wait()
            conn.execute(
                select(tables.request.c.id)
                .where(tables.request.c.project_id == project, tables.request.c.id == seeded.request_id)
                .with_for_update()
            ).one()
            if open_close(conn, project, seeded.request_id) is not None:
                return False
            return (
                intend_merge(
                    conn,
                    project_id=project,
                    request_id=seeded.request_id,
                    base_sha=SHA_BASE,
                    head_sha=SHA_HEAD,
                    receipt={"number": 7},
                )
                is not None
            )

    with ThreadPoolExecutor(2) as pool:
        closing = pool.submit(close)
        merging = pool.submit(merge)
        barrier.wait()
        close_result, merge_result = closing.result(timeout=30), merging.result(timeout=30)
    assert (isinstance(close_result, Recorded) and not merge_result) or (
        close_result == Blocked(("merge_in_progress",)) and merge_result
    )


def test_close_and_approval_are_serialized_across_connections(
    engine, project, seed_gate, add_artifact, app, owner
):
    from aegisflow.api.commands import Blocked, Recorded, Stale
    from aegisflow.api.sessions import Actor

    seeded = delivered_green(engine, project, seed_gate, add_artifact, app)
    with engine.begin() as conn:
        conn.execute(
            update(tables.request)
            .where(tables.request.c.id == seeded.request_id)
            .values(status="pr_open", base_sha=SHA_BASE, head_sha=SHA_HEAD)
        )
        conn.execute(
            update(tables.external_operation)
            .where(tables.external_operation.c.kind == "pull_request")
            .values(receipt={"number": 7})
        )
    actor = Actor(id=owner, kind="owner")
    barrier = threading.Barrier(3)

    def close():
        with engine.begin() as conn:
            barrier.wait()
            return decisions._close_pr(
                project,
                seeded.request_id,
                decisions.ClosePrBody(
                    gateRunId=seeded.gate_run_id,
                    revision=1,
                    digest="c" * 64,
                    reason="close request",
                ),
                conn,
                actor=actor,
                if_match=etag_of(seeded.gate_run_id, 1),
                now=datetime.now(UTC),
            )

    def approve():
        with engine.begin() as conn:
            barrier.wait()
            return decisions.decide(
                conn,
                actor,
                decisions.DecisionBody(
                    gateRunId=seeded.gate_run_id,
                    gate=decisions.GateKind.PR,
                    revision=1,
                    digest="c" * 64,
                    decision="approve",
                ),
                registry=app.state.registry,
                settings=app.state.settings,
                project_id=project,
                request_id=seeded.request_id,
                if_match=etag_of(seeded.gate_run_id, 1),
                now=datetime.now(UTC),
            )

    with ThreadPoolExecutor(2) as pool:
        closing = pool.submit(close)
        approving = pool.submit(approve)
        barrier.wait()
        close_result, approve_result = closing.result(timeout=30), approving.result(timeout=30)
    assert (isinstance(close_result, Recorded) and approve_result == Blocked(("close_in_progress",))) or (
        isinstance(approve_result, Recorded) and isinstance(close_result, Stale)
    )


def test_delivered_pr_blockers_use_installation_settings(engine, project, seed_gate, add_artifact, settings):
    seeded = seed_gate(project, "pr", base_sha=SHA_BASE, head_sha=SHA_HEAD)
    add_pr_artifacts(engine, add_artifact, seeded)
    with engine.begin() as conn:
        conn.execute(
            insert(tables.external_operation).values(
                project_id=project,
                id=uuid.uuid4().hex,
                request_id=seeded.request_id,
                kind="pull_request",
                status="confirmed",
                head_sha=SHA_HEAD,
                receipt={"number": 7},
            )
        )
        conn.execute(update(tables.gate).values(digest="c" * 64))
        request = conn.execute(select(tables.request)).one()
        gate = conn.execute(select(tables.gate)).one()
        assert decisions.approval_blockers(conn, request, gate, settings) == (
            "merge_off",
            "restore_not_rehearsed",
        )
        enabled = settings.model_copy(update={"github": "real", "merge": "on"})
        assert decisions.approval_blockers(conn, request, gate, enabled) == ("restore_not_rehearsed",)
        conn.execute(insert(tables.audit_log).values(action="backup.rehearsed", detail={}))
        assert decisions.approval_blockers(conn, request, gate, settings) == ("merge_off",)
        assert decisions.approval_blockers(conn, request, gate, enabled) == ()


def delivered_green(engine, project, seed_gate, add_artifact, app):
    seeded = seed_gate(project, "pr", base_sha=SHA_BASE, head_sha=SHA_HEAD)
    add_pr_artifacts(engine, add_artifact, seeded)
    with engine.begin() as conn:
        conn.execute(update(tables.gate).values(digest="c" * 64))
        conn.execute(
            insert(tables.external_operation).values(
                project_id=project,
                id=uuid.uuid4().hex,
                request_id=seeded.request_id,
                kind="pull_request",
                status="confirmed",
                head_sha=SHA_HEAD,
                receipt={"number": 7},
            )
        )
        conn.execute(insert(tables.audit_log).values(action="backup.rehearsed", detail={}))
    app.state.settings = app.state.settings.model_copy(update={"github": "real", "merge": "on"})
    return seeded


def test_delivered_pr_approval_waits_for_merge(
    client, db, engine, signed_in, project, seed_gate, add_artifact, app
):
    seeded = delivered_green(engine, project, seed_gate, add_artifact, app)
    before = len(rows(db, tables.stage_run))
    response = decide(client, signed_in, seeded, digest="c" * 64)
    assert response.status_code == 200
    approval = one(db, tables.approval)
    assert (
        approval.repo,
        approval.pr_number,
        approval.target_branch,
        approval.base_sha,
        approval.head_sha,
        approval.evidence_digest,
    ) == ("example/repo", 7, "main", SHA_BASE, SHA_HEAD, "c" * 64)
    request = one(db, tables.request)
    assert request.status == "pr_open" and request.merge["state"] == "waiting_github"
    assert len(rows(db, tables.stage_run)) == before
    from datetime import UTC, datetime

    from aegisflow.orchestration.schedule import schedule_next

    db.rollback()
    with engine.begin() as conn:
        locked = conn.execute(
            select(tables.request).where(tables.request.c.id == seeded.request_id).with_for_update()
        ).one()
        assert schedule_next(conn, locked, registry=app.state.registry, now=datetime.now(UTC)) == ()
    assert len(rows(db, tables.stage_run)) == before
    assert decide(client, signed_in, seeded, digest="c" * 64).status_code == 412
    assert len(rows(db, tables.approval)) == 1


def test_delivered_pr_head_changed_after_view_is_refused(
    client, db, engine, signed_in, project, seed_gate, add_artifact, app
):
    seeded = delivered_green(engine, project, seed_gate, add_artifact, app)
    snapshot = client.get(f"/api/v1/projects/{project}/snapshot").json()
    gate = next(g for g in snapshot["gates"] if g["gateRunId"] == seeded.gate_run_id)
    assert gate["digest"] == "c" * 64 and gate["blockers"] == []
    with engine.begin() as conn:
        conn.execute(update(tables.request).values(head_sha="d" * 40))
    assert decide(client, signed_in, seeded, digest="c" * 64).status_code == 422
    assert rows(db, tables.approval) == []
    assert one(db, tables.request).merge is None


@pytest.mark.parametrize("last_passes", [False, True])
def test_newest_pr_check_wins_in_snapshot_and_decision(
    client, engine, signed_in, project, seed_gate, add_artifact, app, last_passes
):
    from datetime import UTC, datetime, timedelta

    seeded = delivered_green(engine, project, seed_gate, add_artifact, app)
    with engine.begin() as conn:
        for i, passed in enumerate((not last_passes, last_passes)):
            conn.execute(
                insert(tables.pr_check).values(
                    project_id=project,
                    id=uuid.uuid4().hex,
                    request_id=seeded.request_id,
                    head_sha=SHA_HEAD,
                    code="required_suites",
                    passed=passed,
                    created_at=datetime.now(UTC) + timedelta(seconds=i + 10),
                )
            )
        request = conn.execute(select(tables.request)).one()
        gate = conn.execute(select(tables.gate)).one()
        blockers = decisions.approval_blockers(conn, request, gate, app.state.settings)
    snapshot = client.get(f"/api/v1/projects/{project}/snapshot").json()
    view = next(g for g in snapshot["gates"] if g["gateRunId"] == seeded.gate_run_id)
    assert tuple(view["blockers"]) == blockers
    assert ("merge_protection_required" in blockers) is not last_passes
    response = decide(client, signed_in, seeded, digest="c" * 64)
    assert response.status_code == (200 if last_passes else 422)


def test_delivered_pr_approve_and_change_race(
    client, db, engine, signed_in, project, seed_gate, add_artifact, app
):
    seeded = delivered_green(engine, project, seed_gate, add_artifact, app)
    barrier = threading.Barrier(2, timeout=10)

    def submit(decision):
        barrier.wait()
        return decide(client, signed_in, seeded, digest="c" * 64, decision=decision, comment="Revise")

    with ThreadPoolExecutor(2) as pool:
        first = pool.submit(submit, "approve")
        second = pool.submit(submit, "request_changes")
        assert sorted((first.result(timeout=20).status_code, second.result(timeout=20).status_code)) == [
            200,
            412,
        ]
    assert len(rows(db, tables.approval)) == 1


def test_delivered_pr_change_clears_merge(
    client, db, engine, signed_in, project, seed_gate, add_artifact, app
):
    seeded = delivered_green(engine, project, seed_gate, add_artifact, app)
    with engine.begin() as conn:
        conn.execute(update(tables.request).values(merge={"state": "waiting_github"}))
    response = decide(
        client, signed_in, seeded, digest="c" * 64, decision="request_changes", comment="Revise"
    )
    assert response.status_code == 200
    assert one(db, tables.request).merge is None
    assert one(db, tables.approval).decision == "rejected"
