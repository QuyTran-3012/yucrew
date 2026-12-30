import pytest
from sqlalchemy import select

from aegisflow.db import tables as t
from aegisflow.orchestration.outputs import adapter_outputs
from tests.orchestration.conftest import REGISTRY


def test_req071_reaches_one_draft(small_lab, engine):
    lab = small_lab
    request = lab.run()
    assert request.status == "pr_open"
    assert len(lab.pushes) == lab.github.creates == 1
    assert lab.git(lab.remote, "rev-parse", f"refs/heads/aegisflow/{request.key}") == request.head_sha
    assert lab.git(lab.remote, "rev-parse", "refs/heads/main") == lab.base
    with engine.connect() as conn:
        operations = conn.execute(
            select(t.external_operation).where(t.external_operation.c.request_id == request.id)
        ).all()
    assert len(operations) == 2 and all(row.status == "confirmed" for row in operations)
    lab.assert_oracle(lab.base, False)
    lab.assert_oracle(request.head_sha, True)
    with engine.connect() as conn:
        runs = conn.execute(select(t.stage_run).where(t.stage_run.c.request_id == request.id)).all()
        gates = conn.execute(select(t.gate.c.kind).where(t.gate.c.request_id == request.id)).scalars().all()
    final = REGISTRY.workflows["small-change"].final.stages
    pr = next(stage for stage in final if "pr" in adapter_outputs(REGISTRY.stages[stage], "small-change"))
    # Cửa PR đã mở, chưa có bước nào sau nó.
    assert gates.count("pr") == 1
    after = [run for run in runs if run.stage_id in final[final.index(pr) + 1 :]]
    assert [(run.stage_id, run.status) for run in after] == [(request.current_stage_id, "waiting_approval")]
    response = lab.client.get(f"/api/v1/projects/{lab.project}/requests/{request.id}/delivery")
    assert response.status_code == 200
    view = response.json()
    assert (view["mode"], view["headSha"], view["number"], view["mergeSupported"]) == (
        "real",
        request.head_sha,
        1,
        False,
    )


def test_second_task_starts_from_the_first(small_lab):
    lab = small_lab
    row = lab.run()
    assert row.status == "pr_open"
    assert lab.second_saw_first
    assert "src/list-notes.mjs" not in lab.task_diffs["TASK-002"]


def test_final_checks_and_review_see_the_same_commit(small_lab, engine):
    lab = small_lab
    row = lab.run()
    assert row.status == "pr_open"
    assert ("request", row.head_sha) in lab.checks
    assert ("security", row.head_sha) in lab.checks
    review = next(
        (data, prompt)
        for data, prompt in lab.prompts
        if "review" in adapter_outputs(REGISTRY.stages[data.stage_id], "small-change")
    )
    assert review[0].head_sha == row.head_sha
    has_both_files = all(path in review[1] for path in ("src/list-notes.mjs", "test/list-notes.test.mjs"))
    has_changes = all(
        line in review[1]
        for line in (
            "-  const requestedLimit = limit === undefined ? 25 : limit;",
            "+  const requestedLimit = limit === undefined ? 50 : limit;",
            "-  assert.equal(result.items.length, 25);",
            "+  assert.equal(result.items.length, 50);",
        )
    )
    assert has_both_files and has_changes
    with engine.connect() as conn:
        evidence = conn.execute(
            select(t.artifact).where(t.artifact.c.request_id == row.id, t.artifact.c.kind == "evidence")
        ).one()
    assert evidence.content["head_sha"] == row.head_sha


def test_rejected_plan_never_gets_a_workspace(small_lab):
    lab = small_lab
    lab.decision = "request_changes"
    row = lab.run()
    assert row.status != "pr_open"
    assert lab.writable_workspaces == 0
    assert not lab.pushes


@pytest.mark.parametrize(
    "case", ["security_missing", "security_failed", "review_requests_changes", "github_binding_missing"]
)
def test_no_draft_without(small_lab, engine, case):
    from aegisflow.delivery.credentials import credential_ref, token_file

    lab = small_lab
    if case == "security_missing":
        lab.adapter.system_stages.settings = lab.settings.model_copy(update={"gitleaks_path": None})
    elif case == "security_failed":
        lab.security_failure = True
    elif case == "review_requests_changes":
        lab.script["review"] = lambda data, work: {
            "verdict": "changes",
            "must_fix": [
                {"task_key": "TASK-001", "file": "src/list-notes.mjs", "problem": "Fix", "fix": "Fix"}
            ],
            "follow_up": [],
        }
    else:
        token_file(lab.root, credential_ref(lab.project, lab.repository)).unlink()
    row = lab.run()
    assert row.status != "pr_open"
    assert not lab.pushes and lab.github.creates == 0
    with engine.connect() as conn:
        errors = list(
            conn.execute(select(t.attempt.c.error_kind).where(t.attempt.c.request_id == row.id)).scalars()
        )
    expected = {
        "security_missing": "security_blocked",
        "security_failed": "security_blocked",
        "review_requests_changes": "review_changes",
        "github_binding_missing": "auth",
    }
    assert expected[case] in errors
    if case == "review_requests_changes":
        assert errors.count("review_changes") == 1
        assert "no_change" in errors and row.blocked_reason is None
        with engine.connect() as conn:
            assert (
                conn.scalar(
                    select(t.retry_grant.c.cause).where(
                        t.retry_grant.c.request_id == row.id, t.retry_grant.c.cause == "fix"
                    )
                )
                == "fix"
            )


def test_failed_task_repairs_then_delivers(small_lab):
    lab = small_lab
    lab.fail_first_task_verify = True
    count = 0

    def edit(data, work):
        nonlocal count
        path = work / ("src/list-notes.mjs" if data.task_key == "TASK-001" else "test/list-notes.test.mjs")
        if data.task_key == "TASK-001":
            count += 1
            path.write_text(
                path.read_text().replace("25" if count == 1 else "49", "49" if count == 1 else "50")
            )
        else:
            path.write_text(path.read_text().replace("25", "50"))
        return {"decisions": [], "open_questions": [], "tests_added": []}

    lab.script["handoff"] = edit
    row = lab.run()
    assert row.status == "pr_open" and count == 2
    assert len(lab.pushes) == lab.github.creates == 1
    lab.assert_oracle(row.head_sha, True)
