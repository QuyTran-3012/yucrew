import pytest
from sqlalchemy import select, update

from aegisflow.db import tables as t
from aegisflow.orchestration.merge_cycle import MergeCycle
from aegisflow.orchestration.pull_watch import PullWatch
from tests.delivery.test_base_follow import cycle, decide, gate
from tests.orchestration.conftest import REGISTRY
from tests.workflows.github import WorkflowGitHub


def setup_lab(lab, app):
    lab.github = WorkflowGitHub(lab)
    lab.settings = lab.settings.model_copy(update={"merge": "on"})
    app.state.settings = app.state.settings.model_copy(update={"github": "real", "merge": "on"})
    with lab.engine.begin() as conn:
        conn.execute(t.audit_log.insert().values(action="backup.rehearsed", detail={}))
    clones = lab.root / "clones"
    clones.mkdir(exist_ok=True)
    (clones / lab.repository).symlink_to(lab.clone, target_is_directory=True)
    return lab


def watch(lab):
    return PullWatch(
        lab.engine, data_dir=lab.root, github_for=lambda _: lab.github, transport_for=lambda _: lab.transport
    )


def merge(lab):
    return MergeCycle(
        lab.engine,
        lab.settings,
        data_dir=lab.root,
        github_for=lambda _: lab.github,
        transport_for=lambda _: lab.transport,
    )


def verify(lab, request):
    with lab.engine.connect() as conn:
        row = conn.execute(select(t.request).where(t.request.c.id == request.id)).one()
        receipts = conn.execute(
            select(t.system_record).where(
                t.system_record.c.request_id == request.id, t.system_record.c.kind == "merge_receipt"
            )
        ).all()
    assert row.status == "merged" and row.merge["verification"] == "verified"
    assert len(receipts) == 1
    assert lab.git(lab.remote, "rev-parse", row.merge["sha"] + "^{tree}") == lab.git(
        lab.remote, "rev-parse", row.head_sha + "^{tree}"
    )


@pytest.mark.parametrize("trouble", [False, True])
def test_feature_reaches_a_verified_merge(small_lab, app, trouble):
    lab = setup_lab(small_lab, app)
    request = lab.run()
    if trouble:
        with lab.engine.begin() as conn:
            attempt = conn.scalar(select(t.attempt.c.id).where(t.attempt.c.request_id == request.id).limit(1))
            conn.execute(update(t.attempt).where(t.attempt.c.id == attempt).values(error_kind="timeout"))
    assert watch(lab)()
    assert decide(lab, request, gate(lab, request, "pr")).status_code == 200
    assert merge(lab)()
    verify(lab, request)
    lab.resume(request)
    with lab.engine.connect() as conn:
        stages = conn.execute(select(t.stage_run).where(t.stage_run.c.request_id == request.id)).all()
        row = conn.execute(select(t.request).where(t.request.c.id == request.id)).one()
        pr_gate = conn.execute(
            select(t.gate).where(t.gate.c.request_id == request.id, t.gate.c.kind == "pr")
        ).one()
    assert row.status == "merged" and row.cursor > next(
        s.step_index for s in stages if s.id == pr_gate.gate_run_id
    )
    assert pr_gate.closed_at is not None
    assert row.current_stage_id is None
    last = REGISTRY.workflows["feature"].final.stages[-1]
    assert [(s.status, s.reason) for s in stages if s.stage_id == last] == [
        ("succeeded", None) if trouble else ("skipped", "nothing_to_learn")
    ]
    assert lab.github.merges == [1] and lab.github.creates == 1
    learned = [data for data, _ in lab.prompts if data.stage_id == last]
    if not trouble:
        assert learned == []
        return
    import hashlib

    (learn,) = learned
    receipt = learn.artifacts["merge_receipt"]
    assert hashlib.sha256(receipt.content).hexdigest() == receipt.sha256
    with lab.engine.connect() as conn:
        assert (
            conn.scalar(
                select(t.system_record.c.id).where(
                    t.system_record.c.request_id == request.id, t.system_record.c.kind == "merge_receipt"
                )
            )
            == receipt.id
        )


def test_lost_merge_answer_is_not_sent_twice(small_lab, app):
    lab = setup_lab(small_lab, app)
    request = lab.run()
    assert watch(lab)()
    assert decide(lab, request, gate(lab, request, "pr")).status_code == 200
    lab.github.lost = True
    worker = merge(lab)
    assert worker()
    merge(lab)()
    verify(lab, request)
    assert lab.github.merges == [1]


def test_merge_waits_when_a_check_is_missing(small_lab, app):
    lab = setup_lab(small_lab, app)
    request = lab.run()
    del lab.github.states["security"]
    assert watch(lab)()
    old = gate(lab, request, "pr")
    response = decide(lab, request, old)
    assert response.status_code != 200
    assert "merge_protection_required" in response.json()["reasons"]
    lab.github.states["security"] = "success"
    assert watch(lab)()
    assert decide(lab, request, old).status_code == 200


def test_base_moves_between_two_requests(small_lab, app):
    from tests.orchestration.test_routed_adapter import HANDOFF, PLAN

    lab = setup_lab(small_lab, app)
    first = lab.run()
    task = dict(PLAN["tasks"][0], key="TASK-001", allowed_files=["unrelated.txt"])
    lab.script["plan"] = lambda data, work: dict(tasks=[task], required_suites=["node-test"])

    def handoff(data, work):
        (work / "unrelated.txt").write_text("second request\n")
        return HANDOFF

    lab.script["handoff"] = handoff
    second = lab.run()
    old = gate(lab, second, "pr")
    observer = watch(lab)
    assert observer() and observer()
    assert decide(lab, first, gate(lab, first, "pr")).status_code == 200
    assert merge(lab)()
    verify(lab, first)
    first_sha = lab.github.pulls[0].merge_commit_sha
    assert cycle(lab, [100])()
    assert decide(lab, second, old).status_code != 200
    second = lab.resume(second)
    new = gate(lab, second, "pr")
    assert new.gate_run_id != old.gate_run_id
    assert watch(lab)()
    assert decide(lab, second, new).status_code == 200
    assert merge(lab)()
    verify(lab, second)
    assert lab.git(lab.remote, "rev-parse", "main^") == first_sha
    assert lab.github.merges == [1, 2] and lab.github.creates == 2
