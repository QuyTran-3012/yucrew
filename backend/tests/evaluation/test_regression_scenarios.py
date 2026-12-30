from datetime import UTC, datetime

import pytest
from sqlalchemy import func, select, update

import tests.delivery.small_lab as small_lab_module
from aegisflow.api.blobs import BlobStore
from aegisflow.db import tables as t
from aegisflow.evaluation.regression import (
    Fact,
    Scenario,
    accepted_facts,
    effect_facts,
    evaluate,
    file_facts,
    ledger_facts,
    read_accepted,
    read_effects,
    read_ledger,
)
from aegisflow.execution.fake_adapter import FakeAdapter
from aegisflow.orchestration import execute
from tests.api.test_fake_planning import create_and_drain
from tests.delivery.small_lab import SmallLab
from tests.delivery.test_base_follow import cycle, push
from tests.orchestration.conftest import REGISTRY, run_jobs
from tests.orchestration.test_simulation_faults import (
    TARGETS,
    Crash,
    approve,
    command,
    expire_and_recover,
    request_row,
)


def run_scenario(
    fault, seed, client, signed_in, member_project, bind_repository, engine, root, monkeypatch, damage=False
):
    project = member_project(f"regression-{fault}")
    bind_repository(project)
    store = BlobStore(root)
    request = create_and_drain(client, signed_in, engine, store, project, drain=False)
    target = TARGETS[seed % len(TARGETS)]
    old_attempt = []
    injected = []
    original_accept = execute.accept
    original_run = execute.run_stage

    def interrupt(conn, lease, *args, **kwargs):
        result = original_accept(conn, lease, *args, **kwargs)
        stage = conn.scalar(select(t.stage_run.c.stage_id).where(t.stage_run.c.id == lease.run_id))
        if stage == target and not injected:
            injected.append(True)
            old_attempt.append(lease.attempt_id)
            raise Crash()
        return result

    def redeliver(engine_, store_, adapter, registry, policy, project_, run_id, worker):
        result = original_run(engine_, store_, adapter, registry, policy, project_, run_id, worker)
        with engine_.connect() as conn:
            stage = conn.scalar(select(t.stage_run.c.stage_id).where(t.stage_run.c.id == run_id))
        if stage == target and result == "accepted" and not injected:
            injected.append(True)
            assert (
                original_run(engine_, store_, adapter, registry, policy, project_, run_id, worker) == "done"
            )
        return result

    class CancelAdapter(FakeAdapter):
        def run(self, stage_input, output_dir, stop):
            if stage_input.stage_id == target and not injected:
                injected.append(True)
                command(client, signed_in, engine, project, request.id, "cancel")
            return super().run(stage_input, output_dir, stop)

    adapter = CancelAdapter(REGISTRY) if fault == "cancelled-during-run" else None
    with monkeypatch.context() as patch:
        if fault == "crash-before-commit":
            patch.setattr(execute, "accept", interrupt)
        if fault == "redelivered-job":
            patch.setattr(execute, "run_stage", redeliver)
        try:
            run_jobs(engine, store, adapter)
            if request_row(engine, request.id).status == "waiting_approval":
                approve(client, signed_in, engine, project)
                run_jobs(engine, store, adapter)
        except Crash:
            assert fault == "crash-before-commit" and old_attempt
            expire_and_recover(engine, old_attempt[0])
            run_jobs(engine, store, adapter)
            if request_row(engine, request.id).status == "waiting_approval":
                approve(client, signed_in, engine, project)
                run_jobs(engine, store, adapter)
    if fault != "normal":
        assert injected
    if damage:
        with engine.begin() as conn:
            conn.execute(
                update(t.attempt)
                .where(t.attempt.c.id == old_attempt[0])
                .values(ended_at=datetime.now(UTC), error_kind=None)
            )
    expected_status = "cancelled" if fault == "cancelled-during-run" else "pr_open"
    with engine.connect() as conn:
        count = conn.scalar(
            select(func.count()).select_from(t.attempt).where(t.attempt.c.request_id == request.id)
        )
        facts = (
            file_facts(conn, root)
            + accepted_facts(read_accepted(conn, project, request.id))
            + ledger_facts(read_ledger(conn, project, request.id))
            + effect_facts(read_effects(conn, project, request.id))
            + (
                Fact(
                    name="request_status",
                    expected=expected_status,
                    observed=request_row(engine, request.id).status,
                ),
                Fact(
                    name="attempts",
                    expected={
                        "normal": 8,
                        "crash-before-commit": 9,
                        "redelivered-job": 8,
                        "cancelled-during-run": 7 if seed % len(TARGETS) else 2,
                    }[fault],
                    observed=count,
                ),
            )
        )
    return evaluate(Scenario(id=fault, version="1", seed=seed, fault=fault), facts, capabilities=())


@pytest.mark.parametrize(
    "fault", ("normal", "crash-before-commit", "redelivered-job", "cancelled-during-run")
)
def test_scenarios_repeat_with_same_seed(
    fault, client, signed_in, member_project, bind_repository, engine, tmp_path, monkeypatch
):
    first = run_scenario(
        fault, 1, client, signed_in, member_project, bind_repository, engine, tmp_path / "one", monkeypatch
    )
    second = run_scenario(
        fault, 1, client, signed_in, member_project, bind_repository, engine, tmp_path / "two", monkeypatch
    )
    assert first.decision == second.decision == "passed", [f for f in first.facts if f.expected != f.observed]
    assert first.digest == second.digest


def test_old_attempt_accepted_is_detected(
    client, signed_in, member_project, bind_repository, engine, tmp_path, monkeypatch
):
    result = run_scenario(
        "crash-before-commit",
        1,
        client,
        signed_in,
        member_project,
        bind_repository,
        engine,
        tmp_path,
        monkeypatch,
        damage=True,
    )
    assert result.decision == "failed"
    assert next(f for f in result.facts if f.name == "accepted_old_generation").observed == 1


def test_another_seed_targets_another_stage(
    client, signed_in, member_project, bind_repository, engine, tmp_path, monkeypatch
):
    assert TARGETS[0] != TARGETS[1]
    result = run_scenario(
        "cancelled-during-run",
        0,
        client,
        signed_in,
        member_project,
        bind_repository,
        engine,
        tmp_path,
        monkeypatch,
    )
    assert result.decision == "passed", [f for f in result.facts if f.expected != f.observed]


BASE_POINTS = ("request", "security")


def run_base_change(fault, seed, lab):
    """Git thật và GitHub giả, nên bộ kiểm tác động có hàng thật để đọc.

    `lab.root` chứa cả kho nguồn và kho đích của bài thử nên ca này không dùng bộ kiểm file.
    """
    before_push = fault == "base-changed-before-push"
    point = BASE_POINTS[seed % len(BASE_POINTS)]
    moved = []

    def move():
        moved.append(push(lab, "unrelated.txt", "unrelated\n"))
        lab.github.intent.base_sha = moved[0]

    class Checks(list):
        def append(self, item):
            super().append(item)
            if before_push and item[0] == point and not moved:
                move()

    lab.checks = Checks()
    request = lab.create()
    row = lab.resume(request)
    if not before_push:
        move()
    now = [100]
    follow = cycle(lab, now)
    for _ in range(2):
        # Mỗi lượt chỉ xét một request, và request của lab trước vẫn còn trong DB.
        assert any(not follow() for _ in range(5))
        row = lab.resume(request)
        now[0] += 3600
    assert moved
    with lab.engine.connect() as conn:
        accepted, ledger, effects = (
            read(conn, lab.project, request.id) for read in (read_accepted, read_ledger, read_effects)
        )
    assert accepted and ledger and effects
    observed = {
        "request_status": row.status,
        "blocked_reason": row.blocked_reason,
        "base_is_new": row.base_sha == moved[0],
        "pushes": len(lab.pushes),
        "pulls": len(lab.github.pulls),
        "security_checks": sum(kind == "security" for kind, _ in lab.checks),
        "main_untouched": lab.git(lab.remote, "rev-parse", "refs/heads/main") == moved[0],
    }
    # Đổi trước lần đẩy thì request chờ rồi đi tiếp trên base mới, nên chỉ có một lần đẩy.
    expected = {
        "request_status": "pr_open",
        "blocked_reason": None,
        "base_is_new": True,
        "pushes": 1 if before_push else 2,
        "pulls": 1,
        "security_checks": 2,
        "main_untouched": True,
    }
    facts = accepted_facts(accepted) + ledger_facts(ledger) + effect_facts(effects)
    facts += tuple(Fact(name=k, expected=expected[k], observed=v) for k, v in observed.items())
    return evaluate(Scenario(id=fault, version="1", seed=seed, fault=fault), facts, capabilities=())


@pytest.mark.parametrize(
    ("fault", "seed"),
    (("base-changed-before-push", 0), ("base-changed-before-push", 1), ("base-changed-after-pr", 0)),
)
def test_base_change_repeats_with_same_seed(
    fault, seed, engine, db, client, signed_in, member_project, bind_repository, tmp_path, monkeypatch
):
    # GitHub thật luôn chạy kèm theo dõi nhánh đích.
    monkeypatch.setattr(
        small_lab_module,
        "run_jobs",
        lambda engine, store, adapter, **options: run_jobs(
            engine, store, adapter, follow_base=True, **options
        ),
    )
    results = []
    for name in ("one", "two"):
        root = tmp_path / name
        root.mkdir()
        lab = SmallLab(engine, client, signed_in, member_project, bind_repository, root)
        results.append(run_base_change(fault, seed, lab))
        with engine.begin() as conn:
            # Lab nào cũng dùng một repo giả: lưu trữ bản cũ để lần chạy thứ hai bắt đầu y như lần đầu.
            conn.execute(
                update(t.repository_binding)
                .where(t.repository_binding.c.project_id == lab.project)
                .values(github_repo_id=None, identity=f"example/{name}", archived_at=datetime.now(UTC))
            )
    first, second = results
    assert first.decision == second.decision == "passed", [f for f in first.facts if f.expected != f.observed]
    assert first.digest == second.digest
