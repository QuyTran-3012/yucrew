"""Duyệt chỉ truyền qua chuỗi chia nhỏ đã được kiểm lại."""

import copy
from datetime import UTC, datetime
from hashlib import sha256
from types import SimpleNamespace
from typing import cast
from uuid import uuid4

import pytest
from pydantic import ValidationError
from sqlalchemy import Row, delete, insert, select, update

from aegisflow.api.controls import _unapproved_gate
from aegisflow.api.decisions import request_steps
from aegisflow.contracts.artifacts import OutsideLibrary, Plan
from aegisflow.contracts.base import canonical_json, digest_of
from aegisflow.contracts.entities import ApprovalCarryover, GateKind, TaskStatus
from aegisflow.db import tables as t
from aegisflow.delivery.carried_base import carried_bases
from aegisflow.manager.decide import collect
from aegisflow.manager.plan_approval import approved_plan, persist_refinement
from aegisflow.manager.refine import TaskState, TaskStates
from aegisflow.orchestration.claim import _blocked
from aegisflow.orchestration.claim_route import _scope
from aegisflow.orchestration.cli_scope import gate_scope
from tests.manager.test_refine import pieces, plan
from tests.orchestration.conftest import REGISTRY


def test_unproved_newest_plan_cannot_reuse_approval(engine, db, task_run_seed):
    with engine.begin() as conn:
        p, r, _, _, _ = task_run_seed(conn)
        task_run_seed.approve(conn)
        old = conn.execute(select(t.plan)).one()
        conn.execute(
            insert(t.plan).values(
                project_id=p,
                request_id=r,
                version=2,
                digest="changed",
                payload=old.payload,
                artifact_id=old.artifact_id,
            )
        )
        request = conn.execute(select(t.request)).one()
        steps = request_steps(conn, REGISTRY, request)
        result = _unapproved_gate(
            conn, REGISTRY, request, steps, len(REGISTRY.workflows[request.workflow].planning)
        )
        assert result is not None and result[1] == GateKind.PLAN


def test_approval_chain_replays_every_rule(engine, db, task_run_seed):
    from aegisflow.manager.plan_approval import approved_plan

    with engine.begin() as conn:
        p, r, _, _, _ = task_run_seed(conn)
        task_run_seed.approve(conn)
        assert approved_plan(conn, p, r) is not None


@pytest.fixture
def refined_case(engine, db, task_run_seed):
    with engine.begin() as conn:
        p, r, run, task, dep = task_run_seed(conn)
        task_run_seed.approve(conn)
        value = plan().model_copy(
            update={
                "workflow": "feature",
                "outside_library": (
                    OutsideLibrary(ecosystem="npm", name="date-fns", purpose="Dates", reason="Needed"),
                ),
            }
        )
        value = value.model_copy(update={"digest": digest_of(value, {"digest"})})
        conn.execute(update(t.request).where(t.request.c.id == r).values(base_sha=value.base_sha))
        conn.execute(update(t.task).where(t.task.c.id == task).values(key="TASK-1", status="failed"))
        conn.execute(update(t.task).where(t.task.c.id == dep).values(key="TASK-2", status="completed"))
        conn.execute(
            update(t.stage_run).where(t.stage_run.c.id == run).values(plan_version=1, status="failed")
        )
        conn.execute(
            update(t.plan)
            .where(t.plan.c.request_id == r)
            .values(payload=value.model_dump(mode="json"), digest=value.digest)
        )
        original = conn.execute(select(t.plan)).one()
        conn.execute(update(t.stage_run).where(t.stage_run.c.id != run).values(status="succeeded"))
        content = canonical_json(value.model_dump(mode="json"))
        conn.execute(
            update(t.artifact)
            .where(t.artifact.c.id == original.artifact_id)
            .values(
                content=value.model_dump(mode="json"),
                base_sha=value.base_sha,
                sha256=sha256(content).hexdigest(),
                blob_sha256=sha256(content).hexdigest(),
                size_bytes=len(content),
            )
        )
        approval = dict(conn.execute(select(t.approval)).one()._mapping)
        conn.execute(delete(t.approval))
        conn.execute(
            insert(t.approval).values(
                approval | {"digest": value.digest} | gate_scope(conn, REGISTRY, original, ("claude",))
            )
        )
        attempt, case_id = uuid4().hex, uuid4().hex
        conn.execute(
            insert(t.attempt).values(
                project_id=p, request_id=r, stage_run_id=run, id=attempt, generation=1, policy_epoch=0
            )
        )
        conn.execute(
            insert(t.manager_case).values(
                project_id=p,
                request_id=r,
                id=case_id,
                stage_run_id=run,
                attempt_id=attempt,
                task_id=task,
                stage_id=REGISTRY.workflows["feature"].per_task[0],
                error_kind="no_change",
                blocked_reason="no_change",
                original_status="failed",
                signature="a" * 64,
            )
        )
        history = TaskStates(
            tasks=(
                TaskState(key="TASK-1", status=TaskStatus.FAILED, depth=0),
                TaskState(key="TASK-2", status=TaskStatus.COMPLETED, depth=0),
            ),
            max_tasks=40,
        )
        result = persist_refinement(conn, p, r, case_id, "TASK-1", pieces(), history)
        assert isinstance(result, Plan)
        # Một lượt mới đúng phiên bản, sau gate Plan; không cần ghi task ở điểm 3.
        conn.execute(update(t.stage_run).where(t.stage_run.c.id == run).values(plan_version=2))
        request = conn.execute(select(t.request)).one()
        run_row = conn.execute(select(t.stage_run).where(t.stage_run.c.id == run)).one()
        carried = ApprovalCarryover(
            approval_id=approval["id"],
            gate="plan",
            from_base_sha="a" * 40,
            to_base_sha=value.base_sha,
            changed_paths=(),
            rule_version="v1",
            overlap=(),
            patch_applies=True,
            refactor_ui=False,
        )
        conn.execute(
            insert(t.approval_carryover).values(
                project_id=p,
                id=uuid4().hex,
                approval_id=approval["id"],
                payload=carried.model_dump(mode="json"),
            )
        )
    return p, r, run_row, request, case_id


@pytest.mark.parametrize(
    "fault",
    [None, "missing", "file", "criterion", "risk", "rejected", "replaced", "base", "digest", "extra_proof"],
)
def test_each_approval_reader_rejects_invalid_chain(fault, engine, refined_case):
    p, r, run, request, case_id = refined_case
    with engine.begin() as conn:
        change_chain(conn, fault)
        valid = fault is None
        assert (approved_plan(conn, p, r) is not None) == valid
        steps = request_steps(conn, REGISTRY, request)
        assert (
            _unapproved_gate(conn, REGISTRY, request, steps, len(REGISTRY.workflows["feature"].planning))
            is None
        ) == valid
        # Kiểm bước cấp request sau gate, không phụ thuộc task.
        run = SimpleNamespace(
            **(dict(run._mapping) | {"stage_id": REGISTRY.workflows["feature"].final.stages[0]})
        )
        assert (_blocked(conn, request, None, cast(Row, run), REGISTRY) != "gate") == valid
        assert (_scope(conn, REGISTRY, request, run, None)[0] is not None) == valid
        assert bool(carried_bases(conn, p, r)) == valid
        case = conn.execute(select(t.manager_case).where(t.manager_case.c.id == case_id)).one()
        assert collect(conn, case, request, REGISTRY, datetime.now(UTC)).approved == valid


def test_proof_is_not_agent_or_api_plan_input(engine, refined_case):
    with engine.begin() as conn:
        row = conn.execute(select(t.plan).where(t.plan.c.version == 2)).one()
        with pytest.raises(ValidationError):
            Plan.model_validate(row.payload | {"derived_from": row.derived_from})


def test_refinement_and_proof_rollback_together(engine, refined_case):
    p, r, _, _, _ = refined_case
    with engine.begin() as conn:
        assert approved_plan(conn, p, r, version=1) is None
        proof = conn.scalar(select(t.plan.c.derived_from).where(t.plan.c.version == 2))
        with conn.begin_nested() as transaction:
            conn.execute(delete(t.plan).where(t.plan.c.version == 2))
            accepted = approved_plan(conn, p, r)
            assert accepted is not None and accepted.plan.version == 1
            transaction.rollback()
        assert conn.scalar(select(t.plan.c.derived_from).where(t.plan.c.version == 2)) == proof


@pytest.mark.parametrize("fault", [False, True])
def test_qa_reads_verified_refined_plan(engine, refined_case, tmp_path, fault):
    from aegisflow.api.blobs import BlobStore
    from aegisflow.delivery.candidate import DeliveryRejected
    from aegisflow.execution.adapter import StageInput
    from aegisflow.execution.qa_stage import _approved_plan

    p, r, _, _, _ = refined_case
    with engine.begin() as conn:
        if fault:
            conn.execute(update(t.plan).where(t.plan.c.version == 2).values(derived_from=None))
    source = SimpleNamespace(project_id=p, request_id=r, plan_version=2)
    if fault:
        with pytest.raises(DeliveryRejected):
            _approved_plan(engine, BlobStore(tmp_path), cast(StageInput, source))
    else:
        result = _approved_plan(engine, BlobStore(tmp_path), cast(StageInput, source))
        assert result.version == 2 and tuple(task.key for task in result.tasks) == ("TASK-3", "TASK-4")


def test_owner_new_decision_starts_a_new_root(engine, refined_case, owner):
    p, r, _, _, _ = refined_case
    with engine.begin() as conn:
        row = conn.execute(select(t.plan).where(t.plan.c.version == 2)).one()
        old = conn.execute(select(t.approval)).one()
        gate_run = dict(
            conn.execute(select(t.stage_run).where(t.stage_run.c.id == old.gate_run_id)).one()._mapping
        )
        gate_run.pop("seq")
        gate_id = uuid4().hex
        conn.execute(insert(t.stage_run).values(gate_run | {"id": gate_id, "run_no": gate_run["run_no"] + 1}))
        gate = dict(conn.execute(select(t.gate)).one()._mapping)
        conn.execute(
            insert(t.gate).values(gate | {"gate_run_id": gate_id, "target_revision": 2, "digest": row.digest})
        )
        conn.execute(
            insert(t.approval).values(
                project_id=p,
                request_id=r,
                id=uuid4().hex,
                gate_run_id=gate_id,
                gate="plan",
                target_id=r,
                revision=2,
                digest=row.digest,
                decision="approved",
                actor_id=owner,
            )
        )
        accepted = approved_plan(conn, p, r)
        assert accepted is not None and accepted.root.version == 2
        case = conn.execute(select(t.manager_case)).one()
        conn.execute(update(t.task).where(t.task.c.id == case.task_id).values(key="TASK-3"))
        history = TaskStates(
            tasks=(
                TaskState(key="TASK-1", status=TaskStatus.CANCELLED, depth=0),
                TaskState(key="TASK-2", status=TaskStatus.COMPLETED, depth=0),
                TaskState(key="TASK-3", status=TaskStatus.FAILED, depth=1),
                TaskState(key="TASK-4", status=TaskStatus.PLANNED, depth=1),
            ),
            max_tasks=40,
        )
        proposed = (pieces()[0], pieces()[0].model_copy(update={"depends_on": (0,)}))
        result = persist_refinement(conn, p, r, case.id, "TASK-3", proposed, history)
        assert isinstance(result, Plan)
        accepted = approved_plan(conn, p, r)
        assert accepted is not None and accepted.root.version == 2 and accepted.plan.version == 3
        assert len(accepted.plan.derived_from["chain"]) == 1
        from aegisflow.api.request_views import load_requests

        request = conn.execute(select(t.request).where(t.request.c.id == r)).one()
        views, _, _ = load_requests(conn, REGISTRY, p, [request])
        latest = views[0].plans[-1].refinement
        assert latest is not None and latest.approved_version == 2
        assert ("TASK-4", "TASK-1") in tuple((piece.task_key, piece.split_from) for piece in latest.pieces)


def test_qa_cannot_read_unproved_payload_even_with_matching_artifact(engine, refined_case, tmp_path):
    from aegisflow.api.blobs import BlobStore
    from aegisflow.contracts.base import canonical_json
    from aegisflow.delivery.candidate import DeliveryRejected
    from aegisflow.execution.adapter import StageInput
    from aegisflow.execution.qa_stage import _approved_plan

    p, r, _, _, _ = refined_case
    store = BlobStore(tmp_path)
    with engine.begin() as conn:
        row = conn.execute(select(t.plan).where(t.plan.c.version == 2)).one()
        content = canonical_json(row.payload)
        digest = store.write(content)
        conn.execute(update(t.plan).where(t.plan.c.version == 2).values(derived_from=None))
        conn.execute(
            update(t.artifact)
            .where(t.artifact.c.id == row.artifact_id)
            .values(content=row.payload, sha256=digest, blob_sha256=digest, size_bytes=len(content))
        )
    source = SimpleNamespace(project_id=p, request_id=r, plan_version=2)
    with pytest.raises(DeliveryRejected):
        _approved_plan(engine, store, cast(StageInput, source))


def change_chain(conn, fault):
    row = conn.execute(select(t.plan).where(t.plan.c.version == 2)).one()
    payload, proof = copy.deepcopy(row.payload), copy.deepcopy(row.derived_from)
    if fault in ("file", "criterion", "risk"):
        field, value = {
            "file": ("allowed_files", ["src/extra.py"]),
            "criterion": ("criteria", []),
            "risk": ("risk", "low"),
        }[fault]
        payload["tasks"][0][field] = value
        proof["chain"][0]["pieces"][0][field] = value
        parsed = Plan.model_validate(payload)
        payload["digest"] = digest_of(parsed, {"digest"})
    if fault == "extra_proof":
        proof["extra"] = True
    if fault in ("file", "criterion", "risk", "extra_proof", "missing", "digest"):
        conn.execute(
            update(t.plan)
            .where(t.plan.c.version == 2)
            .values(
                payload=payload,
                digest="f" * 64 if fault == "digest" else payload["digest"],
                derived_from=None if fault == "missing" else proof,
            )
        )
    if fault in ("rejected", "replaced"):
        approval = dict(conn.execute(select(t.approval)).one()._mapping)
        conn.execute(delete(t.approval_carryover))
        conn.execute(delete(t.approval))
        conn.execute(
            insert(t.approval).values(
                approval | {"id": uuid4().hex, "decision": "rejected" if fault == "rejected" else "approved"}
            )
        )
    if fault == "base":
        conn.execute(update(t.request).values(base_sha="c" * 40))


@pytest.mark.parametrize("fault", [None, "missing", "file", "criterion", "risk", "rejected", "replaced"])
def test_other_approval_readers_replay_chain(engine, refined_case, owner, tmp_path, monkeypatch, fault):
    from aegisflow.api.blobs import BlobStore
    from aegisflow.api.commands import Blocked
    from aegisflow.api.library_outside import _planned
    from aegisflow.api.sessions import Actor
    from aegisflow.db.engine import etag_of
    from aegisflow.delivery.candidate import DeliveryRejected
    from aegisflow.delivery.carryover import BaseDecision
    from aegisflow.execution.adapter import StageInput
    from aegisflow.execution.qa_stage import _approved_plan
    from aegisflow.manager import answer as answers
    from aegisflow.manager import carry_out, independent
    from aegisflow.manager.question import open_question
    from aegisflow.orchestration import base_change

    p, r, _, _, case_id = refined_case
    valid = fault is None
    at = datetime.now(UTC)
    store = BlobStore(tmp_path)
    actor = Actor(id=owner, kind="owner")

    class ApprovalReached(Exception):
        pass

    def reached(*args, **kwargs):
        raise ApprovalReached

    monkeypatch.setattr(answers, "authorize_extra_attempt", reached)
    monkeypatch.setattr(carry_out, "authorize_extra_attempt", reached)
    packs = []
    monkeypatch.setattr(base_change, "_pack", lambda *args: packs.append(True))
    with engine.begin() as conn:
        change_chain(conn, fault)
        conn.execute(insert(t.project_member).values(project_id=p, actor_id=owner))
        assert bool(_planned(conn, actor)) == valid
        request = conn.execute(select(t.request)).one()
        assert base_change.impact_for(conn, store, tmp_path, request) is None
        assert bool(packs) == valid
        case = conn.execute(select(t.manager_case).where(t.manager_case.c.id == case_id)).one()
        steps = request_steps(conn, REGISTRY, request)
        target = next(i for i, step in enumerate(steps) if step.task_key == "TASK-3")
        with conn.begin_nested() as transaction:
            conn.execute(update(t.request).values(status="blocked", blocked_reason="manager_fixing"))
            current = conn.execute(select(t.request)).one()
            if valid:
                with pytest.raises(ApprovalReached):
                    carry_out.restart(conn, case, current, at, REGISTRY, steps, target, case.task_id)
            else:
                carry_out.restart(conn, case, current, at, REGISTRY, steps, target, case.task_id)
                assert conn.scalar(select(t.manager_question.c.id)) is not None
            transaction.rollback()
        with conn.begin_nested() as transaction:
            conn.execute(update(t.attempt).values(ended_at=at))
            open_question(conn, case, request, at, code="manager_no_choice")
            question = conn.execute(select(t.manager_question)).one()
            ctx = SimpleNamespace(
                actor=actor,
                project_id=p,
                if_match=etag_of(question.id, question.revision),
                sessions=SimpleNamespace(clock=lambda: at),
            )
            body = answers.ManagerAnswer(
                questionId=question.id, revision=question.revision, optionId="retry", text=None
            )
            with conn.begin_nested() as answer_transaction:
                if valid:
                    with pytest.raises(ApprovalReached):
                        answers.answer(conn, ctx, r, body, REGISTRY)
                else:
                    assert answers.answer(conn, ctx, r, body, REGISTRY) == Blocked(("approval_required",))
                answer_transaction.rollback()
            for key in ("TASK-3", "TASK-4"):
                conn.execute(
                    insert(t.task).values(
                        project_id=p,
                        request_id=r,
                        id=uuid4().hex,
                        key=key,
                        title="Piece",
                        status="planned",
                        revision=1,
                        token_estimate=1,
                    )
                )
            current = conn.execute(select(t.request)).one()
            assert bool(independent.schedule(conn, current, REGISTRY, at)) == valid
            transaction.rollback()
        with conn.begin_nested() as transaction:
            final = len(steps) - len(REGISTRY.workflows["feature"].final.stages)
            conn.execute(update(t.request).values(status="running", cursor=final))
            current = conn.execute(select(t.request)).one()
            assert (
                base_change.apply_base_change(
                    conn,
                    REGISTRY,
                    r,
                    from_base=current.base_sha,
                    to_base="c" * 40,
                    assessed=current,
                    plan_version=2,
                    decision=BaseDecision(
                        outcome="stale",
                        reason="history_rewritten",
                        changed_paths=(),
                        overlap=(),
                        patch_applies=None,
                    ),
                    now=at,
                )
                == valid
            )
            transaction.rollback()
    source = cast(StageInput, SimpleNamespace(project_id=p, request_id=r, plan_version=2))
    if valid:
        assert _approved_plan(engine, store, source).version == 2
    else:
        with pytest.raises(DeliveryRejected):
            _approved_plan(engine, store, source)


@pytest.mark.parametrize("fault", [False, True])
def test_worker_passes_verified_refined_payload(engine, refined_case, tmp_path, fault):
    from aegisflow.api.blobs import BlobStore
    from aegisflow.contracts.entities import ErrorKind
    from aegisflow.execution.adapter import StageResult
    from aegisflow.execution.fake_adapter import FakeAdapter
    from aegisflow.orchestration.execute import run_stage
    from aegisflow.orchestration.policy import EnginePolicy

    p, r, run, _, _ = refined_case
    captured = []
    store = BlobStore(tmp_path)
    with engine.begin() as conn:
        store.write(canonical_json(conn.scalar(select(t.artifact.c.content))))
        request = conn.execute(select(t.request)).one()
        steps = request_steps(conn, REGISTRY, request)
        target = next(i for i, step in enumerate(steps) if step.task_key == "TASK-3")
        conn.execute(update(t.task).where(t.task.c.id == run.task_id).values(key="TASK-3", status="queued"))
        conn.execute(
            update(t.stage_run).where(t.stage_run.c.id == run.id).values(status="queued", step_index=target)
        )
        conn.execute(update(t.request).values(status="running", cursor=target))
        if fault:
            change_chain(conn, "missing")

    class Capture(FakeAdapter):
        def run(self, stage_input, output_dir, stop):
            captured.append(Plan.model_validate_json(stage_input.artifacts["plan"].content))
            return StageResult(error_kind=ErrorKind.NO_CHANGE, model_called=False)

    outcome = run_stage(engine, store, Capture(REGISTRY), REGISTRY, EnginePolicy(), p, run.id, "worker")
    if fault:
        assert outcome == "gate" and captured == []
    else:
        assert outcome == "failed"
        with engine.connect() as conn:
            errors = tuple(
                conn.scalars(select(t.attempt.c.error_kind).where(t.attempt.c.stage_run_id == run.id))
            )
        assert len(captured) == 1 and captured[0].version == 2, errors
        assert tuple(task.key for task in captured[0].tasks) == ("TASK-3", "TASK-4")


def test_multiple_links_are_replayed_and_rollback_keeps_approval(engine, refined_case):
    p, r, run, _, case_id = refined_case
    with engine.begin() as conn:
        before = conn.execute(select(t.approval)).one()
        conn.execute(update(t.task).where(t.task.c.id == run.task_id).values(key="TASK-3"))
        history = TaskStates(
            tasks=(
                TaskState(key="TASK-1", status=TaskStatus.CANCELLED, depth=0),
                TaskState(key="TASK-2", status=TaskStatus.COMPLETED, depth=0),
                TaskState(key="TASK-3", status=TaskStatus.FAILED, depth=1),
                TaskState(key="TASK-4", status=TaskStatus.PLANNED, depth=1),
            ),
            max_tasks=40,
        )
        proposed = (pieces()[0], pieces()[0].model_copy(update={"depends_on": (0,)}))
        with conn.begin_nested() as transaction:
            result = persist_refinement(conn, p, r, case_id, "TASK-3", proposed, history)
            assert isinstance(result, Plan)
            accepted = approved_plan(conn, p, r)
            assert accepted is not None and accepted.plan.version == 3 and accepted.root.version == 1
            assert len(accepted.plan.derived_from["chain"]) == 2
            middle = conn.scalar(select(t.plan.c.payload).where(t.plan.c.version == 2))
            middle["tasks"][0]["risk"] = "low"
            conn.execute(update(t.plan).where(t.plan.c.version == 2).values(payload=middle))
            assert approved_plan(conn, p, r) is None
            transaction.rollback()
        accepted = approved_plan(conn, p, r)
        assert accepted is not None and accepted.plan.version == 2
        assert conn.execute(select(t.approval)).one() == before


@pytest.mark.parametrize("decision", ["approved", "rejected"])
def test_new_gate_wins_when_decision_times_are_equal(engine, refined_case, owner, decision):
    p, r, _, _, _ = refined_case
    with engine.begin() as conn:
        old = conn.execute(select(t.approval)).one()
        run = dict(
            conn.execute(select(t.stage_run).where(t.stage_run.c.id == old.gate_run_id)).one()._mapping
        )
        run.pop("seq")
        gate_id = uuid4().hex
        conn.execute(insert(t.stage_run).values(run | {"id": gate_id, "run_no": run["run_no"] + 1}))
        gate = dict(conn.execute(select(t.gate)).one()._mapping)
        row = conn.execute(select(t.plan).where(t.plan.c.version == 2)).one()
        conn.execute(
            insert(t.gate).values(gate | {"gate_run_id": gate_id, "target_revision": 2, "digest": row.digest})
        )
        if decision == "approved":
            conn.execute(update(t.approval).values(active=False))
        conn.execute(
            insert(t.approval).values(
                project_id=p,
                request_id=r,
                id="0" * 32,
                gate_run_id=gate_id,
                gate="plan",
                target_id=r,
                revision=2,
                digest=row.digest,
                decision=decision,
                actor_id=owner,
                decided_at=old.decided_at,
            )
        )
        accepted = approved_plan(conn, p, r)
        if decision == "approved":
            assert accepted is not None and accepted.root.version == 2
        else:
            assert accepted is None


@pytest.mark.parametrize(
    "fault", ["inactive", "same_revision_digest", "approved_digest", "approved_revision"]
)
def test_approval_binding_guards(engine, refined_case, fault):
    p, r, _, _, _ = refined_case
    with engine.begin() as conn:
        if fault == "inactive":
            conn.execute(update(t.approval).values(active=False))
        elif fault == "same_revision_digest":
            conn.execute(delete(t.plan).where(t.plan.c.version == 2))
            conn.execute(update(t.plan).values(digest="f" * 64))
        else:
            # Thay hàng bất biến trong fixture; mô phỏng dữ liệu không khớp chứng cứ.
            approval = dict(conn.execute(select(t.approval)).one()._mapping)
            conn.execute(delete(t.approval_carryover))
            conn.execute(delete(t.approval))
            change = {"digest": "f" * 64} if fault == "approved_digest" else {"revision": 9}
            conn.execute(insert(t.approval).values(approval | change))
        assert approved_plan(conn, p, r) is None


def three_refinement_rows(engine):
    from aegisflow.manager.plan_approval import Derivation, Refinement
    from aegisflow.manager.refine import refine

    with engine.begin() as conn:
        rows = conn.execute(select(t.plan).order_by(t.plan.c.version)).all()
    root, second = rows
    value = Plan.model_validate(second.payload)
    history = TaskStates(
        tasks=(
            TaskState(key="TASK-1", status=TaskStatus.CANCELLED, depth=0),
            TaskState(key="TASK-2", status=TaskStatus.COMPLETED, depth=0),
            TaskState(key="TASK-3", status=TaskStatus.FAILED, depth=1),
            TaskState(key="TASK-4", status=TaskStatus.PLANNED, depth=1),
        ),
        max_tasks=40,
    )
    proposed = (pieces()[0], pieces()[0].model_copy(update={"depends_on": (0,)}))
    result = refine(value, "TASK-3", proposed, history)
    assert isinstance(result, Plan)
    proof = Derivation.model_validate(second.derived_from)
    proof = proof.model_copy(
        update={
            "chain": proof.chain
            + (Refinement(case_id="next-case", task_key="TASK-3", pieces=proposed, task_states=history),)
        }
    )
    third = SimpleNamespace(
        version=3,
        digest=result.digest,
        payload=result.model_dump(mode="json"),
        derived_from=proof.model_dump(mode="json"),
    )
    return root, second, cast(Row, third)


def test_replay_checks_intermediate_proof(engine, refined_case):
    from aegisflow.manager.plan_approval import _replay

    root, second, third = three_refinement_rows(engine)
    corrupt_second = SimpleNamespace(**(dict(second._mapping) | {"derived_from": None}))
    with pytest.raises(ValueError, match="derivation_invalid"):
        _replay([root, cast(Row, corrupt_second), third], third)


def test_replay_rehashes_root_payload(engine, refined_case):
    from aegisflow.manager.plan_approval import _replay

    with engine.begin() as conn:
        rows = conn.execute(select(t.plan).order_by(t.plan.c.version)).all()
    root, second = rows
    forged_digest = "f" * 64
    root_payload = root.payload | {"digest": forged_digest}
    corrupt_root = SimpleNamespace(
        **(dict(root._mapping) | {"payload": root_payload, "digest": forged_digest})
    )
    proof = copy.deepcopy(second.derived_from)
    proof["derived_from"] = forged_digest
    corrupt_second = SimpleNamespace(**(dict(second._mapping) | {"derived_from": proof}))
    with pytest.raises(ValueError, match="derivation_invalid"):
        _replay([cast(Row, corrupt_root), cast(Row, corrupt_second)], cast(Row, corrupt_second))


def test_replay_history_cannot_omit_retired_key(engine, refined_case):
    from aegisflow.manager.plan_approval import _replay

    root, second, third = three_refinement_rows(engine)
    proof = copy.deepcopy(third.derived_from)
    proof["chain"][1]["task_states"]["tasks"] = [
        state for state in proof["chain"][1]["task_states"]["tasks"] if state["key"] != "TASK-1"
    ]
    corrupt = SimpleNamespace(**(vars(third) | {"derived_from": proof}))
    with pytest.raises(ValueError, match="derivation_invalid"):
        _replay([root, second, cast(Row, corrupt)], cast(Row, corrupt))


@pytest.mark.parametrize("fault", ["run_version", "run_status", "other_task", "base"])
def test_persist_checks_case_binding(engine, refined_case, fault):
    p, r, run, _, case_id = refined_case
    with engine.begin() as conn:
        proof = conn.scalar(select(t.plan.c.derived_from).where(t.plan.c.version == 2))
        history = TaskStates.model_validate(proof["chain"][0]["task_states"])
        conn.execute(delete(t.plan).where(t.plan.c.version == 2))
        conn.execute(update(t.stage_run).where(t.stage_run.c.id == run.id).values(plan_version=1))
        if fault == "run_version":
            conn.execute(update(t.stage_run).where(t.stage_run.c.id == run.id).values(plan_version=9))
        elif fault == "run_status":
            conn.execute(update(t.stage_run).where(t.stage_run.c.id == run.id).values(status="succeeded"))
        elif fault == "other_task":
            other = conn.scalar(select(t.task.c.id).where(t.task.c.key == "TASK-2"))
            conn.execute(update(t.task).where(t.task.c.id == other).values(status="failed"))
            conn.execute(update(t.manager_case).where(t.manager_case.c.id == case_id).values(task_id=other))
        else:
            conn.execute(update(t.request).where(t.request.c.id == r).values(base_sha="c" * 40))
        result = persist_refinement(conn, p, r, case_id, "TASK-1", pieces(), history)
        from aegisflow.manager.refine import Refused

        assert result == Refused(code="stale_revision" if fault == "base" else "task_state")
        assert conn.scalar(select(t.plan.c.version).where(t.plan.c.version == 2)) is None
