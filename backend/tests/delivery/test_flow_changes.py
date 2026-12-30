from uuid import uuid4

import pytest
from sqlalchemy import select, update

from aegisflow.db import tables as t
from aegisflow.db.engine import etag_of
from aegisflow.delivery.credentials import credential_ref, save_token, token_file
from aegisflow.delivery.github_api import GitHubFailed
from tests.delivery.test_faults import check_delivery
from tests.orchestration.conftest import REGISTRY, manager_fix_off  # noqa: F401


def control(lab, request_id, action):
    with lab.engine.connect() as conn:
        revision = conn.scalar(select(t.request.c.revision).where(t.request.c.id == request_id))
    response = lab.client.post(
        f"/api/v1/projects/{lab.project}/requests/{request_id}/{action}",
        json={"revision": revision},
        headers=lab.signed_in | {"Idempotency-Key": uuid4().hex, "If-Match": etag_of(request_id, revision)},
    )
    assert response.status_code == 200


def diffs(lab, request_id):
    with lab.engine.connect() as conn:
        return conn.execute(
            select(t.artifact).where(
                t.artifact.c.request_id == request_id, t.artifact.c.kind.in_(("diff", "patch"))
            )
        ).all()


def assert_not_accepted(lab, attempt_id):
    with lab.engine.connect() as conn:
        assert not conn.execute(select(t.artifact.c.id).where(t.artifact.c.attempt_id == attempt_id)).all()


def interrupt(lab, action):
    reached = []

    def handoff(data, work):
        path = work / ("src/list-notes.mjs" if data.task_key == "TASK-001" else "test/list-notes.test.mjs")
        path.write_text(path.read_text().replace("25", "50"))
        if data.task_key == "TASK-001" and not reached:
            reached.append(data.attempt_id)
            control(lab, data.request_id, action)
        return {"decisions": [], "open_questions": [], "tests_added": []}

    lab.script["handoff"] = handoff
    return reached


def implement_calls(lab, request_id):
    with lab.engine.connect() as conn:
        return conn.scalars(
            select(t.attempt.c.id)
            .join(t.stage_run, t.stage_run.c.id == t.attempt.c.stage_run_id)
            .where(
                t.attempt.c.request_id == request_id,
                t.stage_run.c.task_id.is_not(None),
                t.stage_run.c.stage_id == "implement",
            )
        ).all()


def test_pause_during_implement(small_lab):
    """K04: lượt đang chạy được giữ, chỉ không phát việc kế tiếp."""
    lab = small_lab
    reached = interrupt(lab, "pause")
    row = lab.run()
    assert reached and row.status == "paused"
    kept = diffs(lab, row.id)
    assert [item.attempt_id for item in kept] == reached
    assert not lab.pushes and not lab.github.pulls
    row = lab.resume(row)
    assert row.status == "paused" and implement_calls(lab, row.id) == reached
    control(lab, row.id, "resume")
    row = lab.resume(row)
    assert row.status == "pr_open" and len(lab.github.pulls) == 1
    assert len(implement_calls(lab, row.id)) == 2
    lab.assert_oracle(row.head_sha, True)
    check_delivery(lab, row)


def test_cancel_during_implement(small_lab):
    lab = small_lab
    reached = interrupt(lab, "cancel")
    row = lab.run()
    assert reached and row.status == "cancelled"
    assert_not_accepted(lab, reached[0])
    assert not diffs(lab, row.id) and not lab.pushes and not lab.github.pulls
    row = lab.resume(row)
    assert row.status == "cancelled" and not diffs(lab, row.id)
    assert not lab.pushes and not lab.github.pulls


@pytest.mark.parametrize("kind", ["diff", "head"])
def test_changed_after_review(small_lab, monkeypatch, kind):
    lab = small_lab
    original = lab.adapter.system_stages.open_pr
    reached = []

    def change(engine, **kwargs):
        data = kwargs["stage_input"]
        if not reached:
            with engine.begin() as conn:
                review = conn.scalar(
                    select(t.artifact.c.id).where(
                        t.artifact.c.request_id == data.request_id, t.artifact.c.kind == "review"
                    )
                )
                assert review is not None
                if kind == "diff":
                    rows = conn.execute(
                        select(t.artifact.c.id, t.artifact.c.blob_sha256, t.task.c.key)
                        .join(t.task, t.task.c.id == t.artifact.c.task_id)
                        .where(
                            t.artifact.c.request_id == data.request_id,
                            t.artifact.c.kind.in_(("diff", "patch")),
                        )
                    ).all()
                    first = next(r for r in rows if r.key == "TASK-001")
                    second = next(r for r in rows if r.key == "TASK-002")
                    assert first.blob_sha256 != second.blob_sha256 and lab.store.verify(first.blob_sha256)
                    conn.execute(
                        update(t.artifact)
                        .where(t.artifact.c.id == second.id)
                        .values(blob_sha256=first.blob_sha256)
                    )
                else:
                    assert data.head_sha != lab.base
                    conn.execute(
                        update(t.request).where(t.request.c.id == data.request_id).values(head_sha=lab.base)
                    )
            reached.append(True)
        return original(engine, **kwargs)

    monkeypatch.setattr(lab.adapter.system_stages, "open_pr", change)
    row = lab.run()
    assert reached and row.status != "pr_open"
    assert not lab.pushes and not lab.github.pulls
    view = lab.client.get(f"/api/v1/projects/{lab.project}/requests/{row.id}/delivery").json()
    assert view["reason"] == "stale_revision"


def test_token_removed_between_push_and_create(small_lab, monkeypatch):
    lab = small_lab
    ref = credential_ref(lab.project, lab.repository)
    token = token_file(lab.root, ref)
    push = lab.transport.push
    create = lab.github.create_draft
    reached = []

    def remove(*args, **kwargs):
        result = push(*args, **kwargs)
        token.unlink()
        reached.append(True)
        return result

    def auth(remote, **kwargs):
        if not token.exists():
            raise GitHubFailed("auth_failed")
        return create(remote, **kwargs)

    monkeypatch.setattr(lab.transport, "push", remove)
    monkeypatch.setattr(lab.github, "create_draft", auth)
    row = lab.run()
    assert reached and row.status == "blocked" and not lab.github.pulls
    with lab.engine.connect() as conn:
        errors = conn.scalars(select(t.attempt.c.error_kind).where(t.attempt.c.request_id == row.id)).all()
    assert "auth" in errors
    view = lab.client.get(f"/api/v1/projects/{lab.project}/requests/{row.id}/delivery").json()
    assert (view["push"]["state"], view["pull"]["state"], view["reason"]) == ("confirmed", "failed", "auth")
    save_token(lab.root, ref, "gh" + "s_" + "x" * 30)
    control(lab, row.id, "retry")
    row = lab.resume(row)
    assert row.status == "pr_open" and len(lab.github.pulls) == 1 and len(lab.pushes) == 1
    check_delivery(lab, row)


def test_rejected_plan_feedback_reaches_next_plan_prompt(small_lab):
    lab = small_lab
    lab.decision = "request_changes"
    row = lab.run()
    before = [prompt for data, prompt in lab.prompts if data.stage_id == "plan"]
    assert len(before) == 1
    lab.decision = "approve"
    lab.resume(row)
    after = [prompt for data, prompt in lab.prompts if data.stage_id == "plan"]
    assert len(after) == 2
    # Lượt sau có thêm đầu vào của plan cũ; luật và yêu cầu đứng trước phải giữ nguyên từng byte.
    head = before[0][: before[0].index("<<<DATA name=")]
    assert head and after[1].startswith(head)
    assert after[1].count("Revise plan") == 1
    assert after[1].index("Revise plan") > len(before[0]) // 2


@pytest.mark.usefixtures("manager_fix_off")
def test_no_change_repair_stops_at_budget(small_lab):
    lab = small_lab
    lab.fail_first_task_verify = True

    row = lab.run()
    with lab.engine.connect() as conn:
        pending = conn.execute(
            select(t.stage_run.c.id)
            .where(t.stage_run.c.request_id == row.id, t.stage_run.c.stage_id == "implement")
            .where(t.stage_run.c.status == "queued")
        ).all()
    assert len(pending) == 1
    with lab.engine.begin() as conn:
        conn.execute(
            update(t.stage_run)
            .where(t.stage_run.c.request_id == row.id, t.stage_run.c.status == "queued")
            .values(not_before=None)
        )
    from aegisflow.orchestration.execute import run_stage
    from aegisflow.orchestration.policy import EnginePolicy

    assert (
        run_stage(
            lab.engine,
            lab.store,
            lab.adapter,
            REGISTRY,
            EnginePolicy(subject_version=row.agent_version),
            lab.project,
            pending[0].id,
            "test-worker",
        )
        == "budget"
    )
    row = lab.resume(row)
    with lab.engine.connect() as conn:
        attempts = conn.execute(
            select(t.attempt.c.id, t.attempt.c.error_kind)
            .join(t.stage_run, t.stage_run.c.id == t.attempt.c.stage_run_id)
            .join(t.task, t.task.c.id == t.stage_run.c.task_id)
            .where(
                t.attempt.c.request_id == row.id,
                t.task.c.key == "TASK-001",
                t.stage_run.c.stage_id == "implement",
            )
        ).all()
    assert len(attempts) == 2
    assert row.status == "blocked" and row.blocked_reason == "budget"
    with lab.engine.connect() as conn:
        errors = conn.scalars(select(t.attempt.c.error_kind).where(t.attempt.c.request_id == row.id)).all()
    assert "no_change" in errors
    assert not lab.pushes and not lab.github.pulls


def test_pr_request_changes_with_same_tree_stops_without_second_pr(small_lab):
    lab = small_lab
    row = lab.run()
    assert row.status == "pr_open" and len(lab.github.pulls) == 1
    before_pushes = len(lab.pushes)
    with lab.engine.connect() as conn:
        gate = conn.execute(
            select(t.gate).where(
                t.gate.c.request_id == row.id, t.gate.c.kind == "pr", t.gate.c.closed_at.is_(None)
            )
        ).one()
    response = lab.client.post(
        f"/api/v1/projects/{lab.project}/requests/{row.id}/approvals",
        json={
            "gateRunId": gate.gate_run_id,
            "gate": "pr",
            "revision": gate.revision,
            "digest": gate.digest,
            "decision": "request_changes",
            "comment": "Keep the current behavior",
        },
        headers=lab.signed_in
        | {"Idempotency-Key": uuid4().hex, "If-Match": etag_of(gate.gate_run_id, gate.revision)},
    )
    assert response.status_code == 200
    row = lab.resume(row)
    with lab.engine.connect() as conn:
        errors = conn.scalars(select(t.attempt.c.error_kind).where(t.attempt.c.request_id == row.id)).all()
    assert row.status == "blocked"
    assert "stale_revision" in errors
    assert len(lab.pushes) == before_pushes and len(lab.github.pulls) == 1
    prompts = [prompt for data, prompt in lab.prompts if data.stage_id == "implement"]
    assert prompts and any(prompt.count("Keep the current behavior") == 1 for prompt in prompts)


def test_pr_feedback_reuses_branch_and_refreshes_pull(small_lab):
    lab = small_lab
    row = lab.run()
    old_head = row.head_sha
    old_text = lab.github.texts[-1]
    old_pushes = len(lab.pushes)
    with lab.engine.connect() as conn:
        old_gate = conn.execute(
            select(t.gate).where(
                t.gate.c.request_id == row.id, t.gate.c.kind == "pr", t.gate.c.closed_at.is_(None)
            )
        ).one()

    comment = "Update the default to 60"
    response = lab.client.post(
        f"/api/v1/projects/{lab.project}/requests/{row.id}/approvals",
        json={
            "gateRunId": old_gate.gate_run_id,
            "gate": "pr",
            "revision": old_gate.revision,
            "digest": old_gate.digest,
            "decision": "request_changes",
            "comment": comment,
        },
        headers=lab.signed_in
        | {"Idempotency-Key": uuid4().hex, "If-Match": etag_of(old_gate.gate_run_id, old_gate.revision)},
    )
    assert response.status_code == 200

    def revise(data, work):
        path = work / ("src/list-notes.mjs" if data.task_key == "TASK-001" else "test/list-notes.test.mjs")
        old, new = ("50", "60") if data.task_key == "TASK-001" else ("25", "60")
        path.write_text(path.read_text().replace(old, new))
        return {"decisions": [], "open_questions": [], "tests_added": []}

    lab.script["handoff"] = revise
    row = lab.resume(row)
    assert row.status == "pr_open" and row.head_sha != old_head
    assert len(lab.github.pulls) == 1 and lab.github.creates == 1
    assert len(lab.pushes) == old_pushes + 1
    assert len(lab.github.texts) == 2 and lab.github.texts[-1] != old_text
    assert lab.github.intent.branch == "aegisflow/" + row.key

    with lab.engine.connect() as conn:
        new_gate = conn.execute(
            select(t.gate).where(
                t.gate.c.request_id == row.id, t.gate.c.kind == "pr", t.gate.c.closed_at.is_(None)
            )
        ).one()
    stale = lab.client.post(
        f"/api/v1/projects/{lab.project}/requests/{row.id}/approvals",
        json={
            "gateRunId": old_gate.gate_run_id,
            "gate": "pr",
            "revision": old_gate.revision,
            "digest": old_gate.digest,
            "decision": "approve",
        },
        headers=lab.signed_in
        | {"Idempotency-Key": uuid4().hex, "If-Match": etag_of(old_gate.gate_run_id, old_gate.revision)},
    )
    assert stale.status_code != 200
    assert new_gate.gate_run_id != old_gate.gate_run_id
    # Chủ dự án góp ý cho cả PR, nên mọi task làm lại đều phải thấy, mỗi prompt một lần.
    prompts = [(data.task_key, prompt) for data, prompt in lab.prompts if data.stage_id == "implement"]
    first = next(i for i, (_, prompt) in enumerate(prompts) if comment in prompt)
    assert {key for key, _ in prompts[first:]} == {"TASK-001", "TASK-002"}
    assert all(prompt.count(comment) == 1 for _, prompt in prompts[first:])
