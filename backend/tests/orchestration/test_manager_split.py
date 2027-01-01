"""Chia nhỏ nguyên tử, tiếp tục bằng bản plan mới và giữ nguyên kết quả cũ."""

from datetime import timedelta
from types import SimpleNamespace
from typing import cast
from uuid import uuid4

import pytest
from sqlalchemy import delete, func, insert, select, update

from aegisflow.api.decisions import request_flags
from aegisflow.ask_manager import provider
from aegisflow.contracts.artifacts import Plan
from aegisflow.contracts.base import canonical_json
from aegisflow.contracts.usage import UsageRecord
from aegisflow.db import tables as t
from aegisflow.execution.adapter import StageInput
from aegisflow.manager.refine import Piece, Proposal
from aegisflow.manager.ticket import Ticket
from tests.api.conftest import artifact_row
from tests.manager.test_ticket import payload
from tests.orchestration.conftest import REGISTRY, run_jobs

pytest_plugins = ("tests.orchestration.test_manager_action",)


@pytest.fixture
def split_case(engine, action_seed):
    from aegisflow.execution.fake_delivery_content import build_handoff, build_verify
    from aegisflow.execution.fake_plan_content import _acceptance, _plan
    from aegisflow.orchestration.claim import Lease
    from aegisflow.orchestration.commit import CommitReceipt, _checkpoint

    item = action_seed()
    case = item.case
    with engine.begin() as conn:
        request = conn.execute(select(t.request)).one()
        graph = {f"TASK-{i}": ((f"TASK-{i - 1}",) if i > 1 else ()) for i in range(1, 6)}
        value = _plan(request, 1, request.base_sha, _acceptance(), REGISTRY, "TASK-3", graph)
        conn.execute(update(t.task).where(t.task.c.id == case.task).values(key="TASK-3"))
        steps = REGISTRY.expand(request.workflow, request_flags(request), graph)
        index = next(i for i, step in enumerate(steps) if step.task_key == "TASK-3" and not step.skipped)
        conn.execute(update(t.stage_run).where(t.stage_run.c.id == case.run).values(step_index=index))
        conn.execute(update(t.request).values(cursor=index))
        conn.execute(update(t.plan).values(payload=value.model_dump(mode="json"), digest=value.digest))
        approval = dict(conn.execute(select(t.approval)).one()._mapping)
        conn.execute(delete(t.approval))
        conn.execute(insert(t.approval).values(approval | {"digest": value.digest}))
        for key in graph:
            if key == "TASK-3":
                continue
            task_id = uuid4().hex
            conn.execute(
                insert(t.task).values(
                    project_id=case.p,
                    request_id=case.r,
                    id=task_id,
                    key=key,
                    title=key,
                    status="completed" if key in ("TASK-1", "TASK-2") else "planned",
                    revision=1,
                    token_estimate=10,
                )
            )
            if key not in ("TASK-1", "TASK-2"):
                continue
            run, attempt = uuid4().hex, uuid4().hex
            conn.execute(
                insert(t.stage_run).values(
                    project_id=case.p,
                    request_id=case.r,
                    id=run,
                    task_id=task_id,
                    stage_id=REGISTRY.workflows[request.workflow].per_task[0],
                    scope="task",
                    step_index=next(
                        i for i, step in enumerate(steps) if step.task_key == key and not step.skipped
                    ),
                    status="succeeded",
                    plan_version=1,
                    revision=1,
                )
            )
            conn.execute(
                insert(t.attempt).values(
                    project_id=case.p,
                    request_id=case.r,
                    id=attempt,
                    stage_run_id=run,
                    generation=1,
                    policy_epoch=0,
                    ended_at=case.at,
                )
            )
            checkpoint = uuid4().hex
            _checkpoint(
                conn,
                Lease(
                    project_id=case.p,
                    request_id=case.r,
                    run_id=run,
                    attempt_id=attempt,
                    generation=1,
                    policy_epoch=0,
                    expires_at=case.at + timedelta(seconds=45),
                ),
                CommitReceipt(run_id=run, attempt_id=attempt, checkpoint_id=checkpoint, next_run_ids=()),
            )
            conn.execute(update(t.attempt).where(t.attempt.c.id == attempt).values(checkpoint_id=checkpoint))
            data = SimpleNamespace(**(dict(request._mapping) | {"task_key": key, "snapshot_id": uuid4().hex}))
            for kind, content in (
                ("diff", "Simulated diff."),
                ("handoff", build_handoff(data, 1, request.base_sha, _acceptance(), REGISTRY, key)),
                ("verify", build_verify(data, 1, request.base_sha, _acceptance(), REGISTRY, key)),
            ):
                raw = canonical_json(content) if isinstance(content, dict) else content.encode()
                digest = case.store.write(raw)
                conn.execute(
                    insert(t.artifact).values(
                        **artifact_row(
                            case.p,
                            case.r,
                            run,
                            attempt,
                            kind,
                            task_id=task_id,
                            scope="task",
                            content=content if isinstance(content, dict) else None,
                            sha256=digest,
                            blob_sha256=digest,
                            size_bytes=len(raw),
                            base_sha=request.base_sha,
                            head_sha=request.head_sha,
                        )
                    )
                )
    proposed = tuple(
        Piece.model_validate(
            value.tasks[2].model_dump(exclude={"key", "ui", "file_templates"})
            | {"title": f"Piece {index + 1}", "depends_on": (() if index == 0 else (index - 1,))}
        )
        for index in range(3)
    )
    ticket = payload("split_tasks")
    ticket["evidence"][0]["source"] = "history"
    ticket["guidance"] = "Split the accepted task."
    item.ticket = Ticket.model_validate(ticket)
    account = SimpleNamespace(id="fake-account", model="strong-model", kind="api_key", cli="codex")
    item.cycle.pick = lambda conn, **kwargs: account
    calls = []

    def answer(*args, **kwargs):
        calls.append(kwargs["call_id"])
        return provider.Answered(
            text=(
                Proposal(pieces=proposed).model_dump_json()
                if kwargs["call_id"].startswith("split-")
                else item.ticket.model_dump_json()
            ),
            truncated=False,
            usage=UsageRecord(
                provider="openai",
                model=account.model,
                adapter_namespace="manager",
                adapter_call_key=kwargs["call_id"],
                input_total=20,
                output_total=10,
            ),
        )

    item.cycle.call = answer
    item.calls, item.proposed = calls, proposed
    return item


def snapshot_done(conn):
    ids = tuple(conn.scalars(select(t.task.c.id).where(t.task.c.status == "completed")))
    runs = tuple(conn.scalars(select(t.stage_run.c.id).where(t.stage_run.c.task_id.in_(ids))))
    return tuple(
        tuple(dict(row._mapping) for row in conn.execute(select(table).where(predicate)))
        for table, predicate in (
            (t.task, t.task.c.id.in_(ids)),
            (t.stage_run, t.stage_run.c.id.in_(runs)),
            (t.attempt, t.attempt.c.stage_run_id.in_(runs)),
            (t.artifact, t.artifact.c.task_id.in_(ids)),
            (
                t.system_record,
                t.system_record.c.id.in_(
                    select(t.attempt.c.checkpoint_id).where(t.attempt.c.stage_run_id.in_(runs))
                ),
            ),
            (t.approval, t.approval.c.gate == "plan"),
        )
    )


def test_five_tasks_split_third_into_three_and_seal_latest(engine, db, split_case):
    from aegisflow.delivery.checkpoints import accepted_diffs
    from aegisflow.execution.fake_adapter import FakeAdapter
    from aegisflow.execution.task_source import _snapshot
    from aegisflow.manager.plan_approval import approved_plan, inherited_versions

    item = split_case
    before = snapshot_done(db)
    db.rollback()
    assert item.cycle.run()
    assert db.scalar(select(func.count()).select_from(t.plan)) == 2
    latest = db.execute(select(t.plan).order_by(t.plan.c.version.desc()).limit(1)).one()
    assert latest.version == 2 and len(latest.payload["tasks"]) == 7
    old = db.execute(select(t.task).where(t.task.c.key == "TASK-3")).one()
    assert old.status == "cancelled"
    fresh = db.execute(select(t.task).where(t.task.c.key.in_(("TASK-6", "TASK-7", "TASK-8")))).all()
    assert len(fresh) == 3
    estimate = sum(
        budget.max_tokens
        for name in REGISTRY.workflows["feature"].per_task
        if (budget := REGISTRY.stages[name].budget) is not None and budget.max_tokens is not None
    )
    assert all(task.retry_temporary == task.retry_fix == task.retry_scope == 0 for task in fresh)
    assert all(task.token_estimate == estimate for task in fresh)
    assert snapshot_done(db) == before
    assert db.scalar(select(func.count()).select_from(t.manager_question)) == 0
    accepted = approved_plan(db, item.case.p, item.case.r)
    assert accepted is not None
    assert accepted.approval.digest == before[-1][0]["digest"]
    assert {"TASK-1", "TASK-2"} <= accepted_diffs(
        db, item.case.p, item.case.r, 2, versions=inherited_versions(db, item.case.p, item.case.r, 2)
    ).keys()
    inputs = []

    class Capture(FakeAdapter):
        def run(self, stage_input, output_dir, stop):
            data, output = stage_input, output_dir
            inputs.append(data)
            assert data.plan_version == 2
            if "plan" in data.artifacts:
                assert Plan.model_validate_json(data.artifacts["plan"].content).version == 2
            if data.task_key == "TASK-6":
                plan, diffs, rows, _ = _snapshot(engine, data)
                assert plan.version == 2 and "TASK-2" in diffs
                assert any(row.key == "TASK-2" and row.kind == "handoff" for row in rows)
            return super().run(data, output, stop)

    db.rollback()
    outcomes = run_jobs(engine, item.case.store, Capture(REGISTRY))
    assert inputs and outcomes
    assert db.scalar(select(t.request.c.status)) == "pr_open"
    seal = db.scalar(select(t.artifact.c.content).where(t.artifact.c.kind == "evidence"))
    assert seal["plan_digest"] == latest.digest
    assert db.scalar(select(func.count()).select_from(t.task).where(t.task.c.status == "completed")) == 7
    # Chỉ so lại các task đã xong từ trước.
    for table, rows in zip(
        (t.task, t.stage_run, t.attempt, t.artifact, t.system_record, t.approval), before, strict=True
    ):
        for row in rows:
            assert dict(db.execute(select(table).where(table.c.id == row["id"])).one()._mapping) == row
    assert len(item.calls) == 2 and item.calls[1].startswith("split-")
    assert db.scalar(select(t.request.c.extra_attempts)) == 4
    assert db.scalar(select(func.count()).select_from(t.manager_question)) == 0


def test_split_replays_with_the_approved_design(engine, db, split_case):
    from hashlib import sha256

    from aegisflow.contracts.base import digest_of
    from aegisflow.manager.design_bundle import bundles
    from aegisflow.manager.plan_approval import approved_plan
    from tests.manager.test_refine import design

    item = split_case
    d = design().model_copy(update={"scope": "delta", "decisions": ()})
    with engine.begin() as conn:
        run_id, attempt_id = uuid4().hex, uuid4().hex
        conn.execute(
            insert(t.stage_run).values(
                project_id=item.case.p,
                request_id=item.case.r,
                id=run_id,
                stage_id="system_design",
                scope="request",
                status="succeeded",
                revision=1,
            )
        )
        conn.execute(
            insert(t.attempt).values(
                project_id=item.case.p,
                request_id=item.case.r,
                stage_run_id=run_id,
                id=attempt_id,
                generation=1,
                policy_epoch=0,
                ended_at=item.case.at,
            )
        )
        data = d.model_dump(mode="json")
        digest = sha256(canonical_json(data)).hexdigest()
        assert item.case.store.write(canonical_json(data)) == digest
        conn.execute(
            insert(t.artifact).values(
                **artifact_row(
                    item.case.p,
                    item.case.r,
                    run_id,
                    attempt_id,
                    "system_design",
                    content=data,
                    sha256=digest,
                    blob_sha256=digest,
                )
            )
        )
        old = Plan.model_validate(conn.scalar(select(t.plan.c.payload)))
        tasks = tuple(
            task.model_copy(update={"design_refs": ("component",)}) if task.key == "TASK-3" else task
            for task in old.tasks
        )
        value = old.model_copy(update={"tasks": tasks, "design_digest": digest_of(d)})
        value = value.model_copy(update={"digest": digest_of(value, {"digest"})})
        conn.execute(update(t.plan).values(payload=value.model_dump(mode="json"), digest=value.digest))
        approval = dict(conn.execute(select(t.approval)).one()._mapping)
        conn.execute(delete(t.approval))
        bundle = bundles(conn, ((item.case.p, item.case.r),))[(item.case.p, item.case.r)]
        conn.execute(insert(t.approval).values(approval | {"digest": value.digest, "design_bundle": bundle}))
        assert approved_plan(conn, item.case.p, item.case.r) is not None
    proposal = Proposal(
        pieces=tuple(
            piece.model_copy(update={"design_refs": ("component",) if i == 0 else ()})
            for i, piece in enumerate(item.proposed)
        )
    )
    original_call = item.cycle.call

    def answer(*args, **kwargs):
        result = original_call(*args, **kwargs)
        return (
            result.model_copy(update={"text": proposal.model_dump_json()})
            if kwargs["call_id"].startswith("split-")
            else result
        )

    item.cycle.call = answer
    db.rollback()
    assert item.cycle.run()
    with engine.connect() as conn:
        accepted = approved_plan(conn, item.case.p, item.case.r)
        assert accepted is not None and accepted.plan.version == 2
        value = Plan.model_validate(accepted.plan.payload)
        assert value.design_digest == digest_of(d)
        assert sum("component" in task.design_refs for task in value.tasks) == 1
        from aegisflow.api.request_views import load_requests

        request = conn.execute(select(t.request).where(t.request.c.id == item.case.r)).one()
        views, _, _ = load_requests(conn, REGISTRY, item.case.p, [request])
        assert views[0].plans[-1].refinement is not None


def test_split_api_exposes_latest_origin_and_approved_difference(engine, db, split_case):
    from aegisflow.api.request_views import load_requests

    item = split_case
    assert item.cycle.run()
    request = db.execute(select(t.request)).one()
    views, _, _ = load_requests(db, REGISTRY, item.case.p, [request])
    newest = views[0].plans[-1]
    assert newest.revision == 2
    assert newest.refinement is not None
    assert newest.refinement.approved_version == 1
    assert newest.refinement.approved_digest == Plan.model_validate(views[0].plans[0].data).digest
    assert newest.refinement.approved_plan == views[0].plans[0].data
    assert tuple((piece.task_key, piece.split_from) for piece in newest.refinement.pieces) == (
        ("TASK-6", "TASK-3"),
        ("TASK-7", "TASK-3"),
        ("TASK-8", "TASK-3"),
    )


@pytest.mark.parametrize("change", ["cancel", "pause", "lease", "approval", "base"])
def test_split_answer_rechecks_before_atomic_write(engine, db, split_case, change):
    item = split_case
    original = item.cycle.call

    def answer(*args, **kwargs):
        result = original(*args, **kwargs)
        if kwargs["call_id"].startswith("split-"):
            with engine.begin() as conn:
                if change in ("cancel", "pause"):
                    conn.execute(
                        update(t.request).values(status="cancelled" if change == "cancel" else "paused")
                    )
                elif change == "lease":
                    conn.execute(update(t.manager_case).values(claim_owner="worker-two"))
                elif change == "approval":
                    conn.execute(update(t.approval).values(active=False))
                else:
                    conn.execute(update(t.request).values(base_sha="c" * 40))
        return result

    item.cycle.call = answer
    item.cycle.run()
    assert len(item.calls) == 2
    assert db.scalar(select(func.count()).select_from(t.plan)) == 1
    assert db.scalar(select(func.count()).select_from(t.task)) == 5
    assert db.scalar(select(t.task.c.status).where(t.task.c.key == "TASK-3")) == "failed"


def test_invalid_pieces_twice_ask_owner_without_partial_split(engine, db, split_case):
    item = split_case
    original = item.cycle.call

    def answer(*args, **kwargs):
        result = original(*args, **kwargs)
        return result.model_copy(update={"text": "{}"}) if kwargs["call_id"].startswith("split-") else result

    item.cycle.call = answer
    item.cycle.run()
    assert len(item.calls) == 3 and all(key.startswith("split-") for key in item.calls[1:])
    assert db.scalar(select(func.count()).select_from(t.plan)) == 1
    assert db.scalar(select(func.count()).select_from(t.task)) == 5
    assert db.scalar(select(func.count()).select_from(t.manager_question)) == 1


class Killed(BaseException):
    pass


@pytest.mark.parametrize(
    "cut", ["decision", "plan", "old_task", "piece1", "piece2", "piece3", "request", "stage", "case"]
)
def test_crash_at_each_write_rolls_back_and_two_workers_make_one_version(engine, db, split_case, cut):
    from sqlalchemy import event

    from aegisflow.manager.cycle import CaseCycle

    item = split_case
    initial_decisions = db.scalar(select(func.count()).select_from(t.manager_decision))
    db.rollback()
    seen = []

    def kill(conn, cursor, statement, parameters, context, many):
        name = None
        if statement.startswith("INSERT INTO manager_decision"):
            name = "decision"
        elif statement.startswith("INSERT INTO plan "):
            name = "plan"
        elif "plan" in seen:
            if statement.startswith("UPDATE task "):
                name = "old_task"
            elif statement.startswith("INSERT INTO task "):
                name = f"piece{1 + sum(value.startswith('piece') for value in seen)}"
            elif statement.startswith("UPDATE request "):
                name = "request"
            elif statement.startswith("INSERT INTO stage_run "):
                name = "stage"
            elif statement.startswith("UPDATE manager_case ") and "repair_run_id" in statement:
                name = "case"
        if name:
            seen.append(name)
            if name == cut:
                raise Killed()

    event.listen(engine, "after_cursor_execute", kill)
    try:
        with pytest.raises(Killed):
            item.cycle.run()
    finally:
        event.remove(engine, "after_cursor_execute", kill)
    assert cut in seen
    assert db.scalar(select(func.count()).select_from(t.plan)) == 1
    assert db.scalar(select(func.count()).select_from(t.task)) == 5
    assert db.scalar(select(func.count()).select_from(t.manager_decision)) == initial_decisions
    assert db.scalar(select(t.task.c.status).where(t.task.c.key == "TASK-3")) == "failed"
    db.rollback()
    at = item.case.at + timedelta(seconds=46)
    item.cycle.clock = lambda: at
    other = CaseCycle(
        engine,
        "worker-two",
        REGISTRY,
        item.case.store,
        clock=lambda: at,
        pick=item.cycle.pick,
        call=item.cycle.call,
    )
    claims = []
    claim = other._claim

    def capture_claim():
        claimed = claim()
        if claimed is not None:
            claims.append(claimed)
        return claimed

    other._claim = capture_claim
    assert other.run()
    claimed = claims[0] if claims else None
    assert claimed is not None and item.cycle._claim() is None
    assert len(item.calls) == 3
    assert sum(not key.startswith("split-") for key in item.calls) == 1
    assert sum(key.startswith("split-") for key in item.calls) == 2
    # Bên cũ mất fence, không được ghi cả khi câu trả lời đã có.
    item.cycle._finish(claimed, ticket=item.ticket, proposal=Proposal(pieces=item.proposed))
    other._finish(claimed, ticket=item.ticket, proposal=Proposal(pieces=item.proposed))
    other._finish(claimed, ticket=item.ticket, proposal=Proposal(pieces=item.proposed))
    assert db.scalar(select(func.count()).select_from(t.plan)) == 2
    assert db.scalar(select(func.count()).select_from(t.task)) == 8
    assert db.scalar(select(func.count()).select_from(t.manager_decision)) == initial_decisions + 1
    assert db.scalar(select(func.count()).select_from(t.manager_question)) == 0


@pytest.mark.parametrize("saved_kind", ["unfinished_diff", "diff"])
@pytest.mark.parametrize("first_has_predecessor", [False, True])
@pytest.mark.parametrize("inside", [True, False])
def test_reproduction_first_piece_ignores_split_seed_and_starts_at_base(
    engine, db, split_case, tmp_path, inside, first_has_predecessor, saved_kind
):
    from aegisflow.contracts.base import digest_of
    from aegisflow.delivery.git import _run, run_git
    from aegisflow.execution.task_source import load_task_source
    from tests.delivery.test_checkpoints import patch

    item = split_case
    repo = tmp_path / "seed.git"
    repo.mkdir()
    run_git(repo, "init", "--bare", "--quiet")
    tree = run_git(repo, "mktree", input=b"").decode().strip()
    env = {
        f"GIT_{role}_{field}": value
        for role in ("AUTHOR", "COMMITTER")
        for field, value in (("NAME", "Test"), ("EMAIL", "test@localhost"), ("DATE", "1767225600 +0000"))
    }
    base = _run(repo, ("commit-tree", tree), b"base", None, 60, 1024, env).decode().strip()
    raw = patch("src/a.py" if inside else "src/b.py", "work")
    digest = item.case.store.write(raw)
    with engine.begin() as conn:
        value = Plan.model_validate(conn.scalar(select(t.plan.c.payload)))
        tasks = tuple(
            task.model_copy(update={"allowed_files": ("src/a.py", "src/b.py")})
            if task.key == "TASK-3"
            else task
            for task in value.tasks
        )
        value = value.model_copy(update={"base_sha": base, "tasks": tasks})
        value = value.model_copy(update={"digest": digest_of(value, {"digest"})})
        conn.execute(update(t.request).values(base_sha=base))
        conn.execute(update(t.plan).values(payload=value.model_dump(mode="json"), digest=value.digest))
        approval = dict(conn.execute(select(t.approval)).one()._mapping)
        conn.execute(delete(t.approval))
        conn.execute(insert(t.approval).values(approval | {"digest": value.digest}))
        seed_run, seed_attempt = item.case.run, item.case.lease.attempt_id
        if saved_kind == "diff":
            seed_run, seed_attempt = uuid4().hex, uuid4().hex
            conn.execute(
                insert(t.stage_run).values(
                    project_id=item.case.p,
                    request_id=item.case.r,
                    id=seed_run,
                    task_id=item.case.task,
                    stage_id=REGISTRY.workflows["feature"].per_task[0],
                    scope="task",
                    status="succeeded",
                    revision=1,
                    plan_version=1,
                )
            )
            conn.execute(
                insert(t.attempt).values(
                    project_id=item.case.p,
                    request_id=item.case.r,
                    id=seed_attempt,
                    stage_run_id=seed_run,
                    generation=1,
                    policy_epoch=0,
                    ended_at=item.case.at,
                )
            )
        conn.execute(
            insert(t.artifact).values(
                **artifact_row(
                    item.case.p,
                    item.case.r,
                    seed_run,
                    seed_attempt,
                    saved_kind,
                    task_id=item.case.task,
                    scope="task",
                    base_sha=base,
                    sha256=digest,
                    blob_sha256=digest,
                    size_bytes=len(raw),
                )
            )
        )
    item.proposed = tuple(
        piece.model_copy(update={"allowed_files": (("src/b.py",) if i == 1 else ("src/a.py",))})
        for i, piece in enumerate(item.proposed)
    )
    if first_has_predecessor:
        item.proposed = tuple(
            piece.model_copy(update={"depends_on": deps})
            for piece, deps in zip(item.proposed, ((1,), (), (0,)), strict=True)
        )
    original = item.cycle.call

    def answer(*args, **kwargs):
        result = original(*args, **kwargs)
        return (
            result.model_copy(update={"text": Proposal(pieces=item.proposed).model_dump_json()})
            if kwargs["call_id"].startswith("split-")
            else result
        )

    item.cycle.call = answer
    assert item.cycle.run()
    first = db.scalar(select(t.manager_case.c.repair_run_id))
    data = SimpleNamespace(
        project_id=item.case.p,
        request_id=item.case.r,
        plan_version=2,
        task_key="TASK-6",
        run_id=first or "later-first-piece",
        base_sha=base,
    )
    db.rollback()
    result = load_task_source(
        engine, item.case.store, clone=repo, stage_input=cast(StageInput, data), standalone=True
    )
    assert result is not None
    assert result.seed is None and not result.seed_dropped
    assert result.start_sha == base and result.work_sha == base
    data.task_key, data.run_id = "TASK-7", "second-piece"
    result = load_task_source(
        engine, item.case.store, clone=repo, stage_input=cast(StageInput, data), standalone=True
    )
    assert result is not None
    assert result.seed is None and not result.seed_dropped


def test_completed_independent_task_is_not_scheduled_again(engine, db, split_case):
    from aegisflow.contracts.base import digest_of
    from aegisflow.execution.fake_adapter import FakeAdapter

    item = split_case
    with engine.begin() as conn:
        value = Plan.model_validate(conn.scalar(select(t.plan.c.payload)))
        value = value.model_copy(
            update={
                "tasks": tuple(
                    task.model_copy(update={"depends_on": ("TASK-2",)}) if task.key == "TASK-5" else task
                    for task in value.tasks
                )
            }
        )
        value = value.model_copy(update={"digest": digest_of(value, {"digest"})})
        conn.execute(update(t.plan).values(payload=value.model_dump(mode="json"), digest=value.digest))
        approval = dict(conn.execute(select(t.approval)).one()._mapping)
        conn.execute(delete(t.approval))
        conn.execute(insert(t.approval).values(approval | {"digest": value.digest}))
        conn.execute(update(t.task).where(t.task.c.key == "TASK-5").values(status="completed"))
        before = dict(conn.execute(select(t.task).where(t.task.c.key == "TASK-5")).one()._mapping)
    assert item.cycle.run()
    keys = []

    class Capture(FakeAdapter):
        def run(self, stage_input, output_dir, stop):
            data, output = stage_input, output_dir
            keys.append(data.task_key)
            return super().run(data, output, stop)

    run_jobs(engine, item.case.store, Capture(REGISTRY))
    assert "TASK-5" not in keys
    assert dict(db.execute(select(t.task).where(t.task.c.key == "TASK-5")).one()._mapping) == before


def test_two_simultaneous_workers_split_once(engine, db, split_case):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Barrier

    from aegisflow.manager.cycle import CaseCycle

    item = split_case
    other = CaseCycle(
        engine,
        "worker-two",
        REGISTRY,
        item.case.store,
        clock=item.cycle.clock,
        pick=item.cycle.pick,
        call=item.cycle.call,
    )
    barrier = Barrier(2)

    def run(cycle):
        barrier.wait(timeout=5)
        return cycle.run()

    with ThreadPoolExecutor(max_workers=2) as pool:
        futures = [pool.submit(run, cycle) for cycle in (item.cycle, other)]
        assert sorted(future.result(timeout=15) for future in futures) == [False, True]
    assert db.scalar(select(func.count()).select_from(t.plan)) == 2
    assert db.scalar(select(func.count()).select_from(t.task)) == 8
    assert len(item.calls) == 2


def test_seal_checkpoints_exclude_retired_task(engine, db, split_case):
    from aegisflow.orchestration.commit import _task_checkpoints

    item = split_case
    expected = {}
    with engine.begin() as conn:
        for key in ("TASK-1", "TASK-3"):
            task_id = conn.scalar(select(t.task.c.id).where(t.task.c.key == key))
            run, attempt, checkpoint = uuid4().hex, uuid4().hex, uuid4().hex
            expected[key] = checkpoint
            conn.execute(
                insert(t.system_record).values(
                    project_id=item.case.p,
                    request_id=item.case.r,
                    id=checkpoint,
                    kind="checkpoint",
                    producer="worker",
                    payload={},
                )
            )
            conn.execute(
                insert(t.stage_run).values(
                    project_id=item.case.p,
                    request_id=item.case.r,
                    id=run,
                    task_id=task_id,
                    stage_id=REGISTRY.workflows["feature"].per_task[0],
                    scope="task",
                    status="succeeded",
                    revision=1,
                    plan_version=1,
                )
            )
            conn.execute(
                insert(t.attempt).values(
                    project_id=item.case.p,
                    request_id=item.case.r,
                    id=attempt,
                    stage_run_id=run,
                    generation=1,
                    policy_epoch=0,
                    ended_at=item.case.at,
                    checkpoint_id=checkpoint,
                )
            )
    assert item.cycle.run()
    request = db.execute(select(t.request)).one()
    checkpoints = _task_checkpoints(db, request)
    assert expected["TASK-1"] in checkpoints
    assert expected["TASK-3"] not in checkpoints


def test_final_bugfix_check_retains_repros_from_completed_tasks(
    engine, db, split_case, monkeypatch, tmp_path
):
    from aegisflow.execution import system_stages as module
    from aegisflow.execution.checks import CheckOutcome
    from aegisflow.execution.fake_delivery_content import build_repro
    from tests.orchestration.test_system_stages import make_system

    item = split_case
    assert item.cycle.run()
    with engine.begin() as conn:
        value = Plan.model_validate(conn.scalar(select(t.plan.c.payload).where(t.plan.c.version == 2)))
        for task in value.tasks:
            task_id = conn.scalar(select(t.task.c.id).where(t.task.c.key == task.key))
            run, attempt = uuid4().hex, uuid4().hex
            conn.execute(
                insert(t.stage_run).values(
                    project_id=item.case.p,
                    request_id=item.case.r,
                    id=run,
                    task_id=task_id,
                    stage_id=REGISTRY.workflows["bugfix"].per_task[0],
                    scope="task",
                    status="succeeded",
                    revision=1,
                    plan_version=1 if task.key in ("TASK-1", "TASK-2") else 2,
                )
            )
            conn.execute(
                insert(t.attempt).values(
                    project_id=item.case.p,
                    request_id=item.case.r,
                    id=attempt,
                    stage_run_id=run,
                    generation=1,
                    policy_epoch=0,
                    ended_at=item.case.at,
                )
            )
            content = build_repro(None, 1, None, None, REGISTRY, task.key) | {"test_id": task.key}
            conn.execute(
                insert(t.artifact).values(
                    **artifact_row(
                        item.case.p,
                        item.case.r,
                        run,
                        attempt,
                        "repro",
                        task_id=task_id,
                        scope="task",
                        content=content,
                    )
                )
            )
    monkeypatch.setattr(module, "_snapshot", lambda *args: (value, (), (), None))
    monkeypatch.setattr(module, "load_candidate", lambda *args, **kwargs: SimpleNamespace(head_sha="a" * 40))
    monkeypatch.setattr(module, "queue_task_graph", lambda *args: None)
    monkeypatch.setattr(module, "load_scripts", lambda *args: ())
    monkeypatch.setattr(module, "load_commands", lambda *args: ())
    seen = []

    def verify(**kwargs):
        assert kwargs["plan"].version == 2
        seen.extend(item.test_id for item in kwargs["repros"])
        return CheckOutcome(outputs={}, head_sha=None, error_kind=None, detail=None)

    stages = make_system(
        engine,
        item.case.store,
        SimpleNamespace(github="simulated", dependencies="off"),
        root=tmp_path,
        docker=SimpleNamespace(install_id="test"),
        verify=verify,
    )
    data = SimpleNamespace(
        workflow="bugfix",
        task_key=None,
        project_id=item.case.p,
        request_id=item.case.r,
        plan_version=2,
        attempt_id="test-attempt",
        generation=1,
        policy_epoch=0,
        manager_note=None,
        fresh_environment=False,
    )
    result = stages.run(data, tmp_path, lambda: False, clone=tmp_path, outputs=frozenset({"verify"}))
    assert result.error_kind is None
    assert set(seen) == {task.key for task in value.tasks}


def test_api_difference_uses_new_owner_approval_root(engine, db, split_case, owner):
    from aegisflow.api.request_views import load_requests

    item = split_case
    assert item.cycle.run()
    with engine.begin() as conn:
        latest = conn.execute(select(t.plan).where(t.plan.c.version == 2)).one()
        original = conn.execute(select(t.approval)).one()
        run = dict(
            conn.execute(select(t.stage_run).where(t.stage_run.c.id == original.gate_run_id)).one()._mapping
        )
        run.pop("seq")
        gate_id = uuid4().hex
        number = (
            conn.scalar(
                select(func.max(t.stage_run.c.run_no)).where(t.stage_run.c.step_index == run["step_index"])
            )
            + 1
        )
        conn.execute(insert(t.stage_run).values(run | {"id": gate_id, "run_no": number}))
        gate = dict(conn.execute(select(t.gate)).one()._mapping)
        conn.execute(
            insert(t.gate).values(
                gate | {"gate_run_id": gate_id, "target_revision": 2, "digest": latest.digest}
            )
        )
        conn.execute(
            insert(t.approval).values(
                project_id=item.case.p,
                request_id=item.case.r,
                id=uuid4().hex,
                gate_run_id=gate_id,
                gate="plan",
                target_id=item.case.r,
                revision=2,
                digest=latest.digest,
                decision="approved",
                actor_id=owner,
            )
        )
    request = db.execute(select(t.request)).one()
    views, _, _ = load_requests(db, REGISTRY, item.case.p, [request])
    latest_view = views[0].plans[-1]
    assert latest_view.refinement is not None
    assert latest_view.refinement.approved_version == 2
    assert latest_view.refinement.approved_digest == latest.digest
    assert latest_view.refinement.approved_plan == latest_view.data
