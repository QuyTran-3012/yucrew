from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from pathlib import Path
from threading import Barrier

import pytest
from sqlalchemy import insert, select, text, update

from aegisflow.api.artifacts import prepare
from aegisflow.contracts.artifacts import ArtifactError
from aegisflow.contracts.base import canonical_json, digest_of
from aegisflow.contracts.entities import ErrorKind
from aegisflow.db import tables as t
from aegisflow.orchestration import commit as c
from aegisflow.orchestration.policy import EnginePolicy
from tests.orchestration.conftest import REGISTRY

pytestmark = pytest.mark.usefixtures("manager_fix_off")

TABLES = (
    t.request,
    t.task,
    t.stage_run,
    t.attempt,
    t.artifact,
    t.plan,
    t.system_record,
    t.event,
    t.outbox,
    t.stream_counter,
    t.retry_grant,
    t.manager_decision,
)


def snapshot(conn):
    return [sorted(repr(row) for row in conn.execute(select(table))) for table in TABLES]


def outputs(case):
    return c.prepare_outputs(case.store, case.scope, case.stage, "feature", case.output)


def test_accept_atomic_rows_and_replay(db, commit_case):
    case = commit_case()
    prepared = outputs(case)
    receipt = c.accept(db, case.lease, prepared, registry=REGISTRY, now=case.at)
    attempt = db.execute(select(t.attempt).where(t.attempt.c.id == case.lease.attempt_id)).one()
    assert attempt.output_artifact_ids == [p.ref.id for p in prepared]
    assert attempt.ended_at == case.at and not attempt.holds_write
    assert attempt.checkpoint_id == receipt.checkpoint_id
    assert db.scalar(select(t.stage_run.c.status).where(t.stage_run.c.id == case.run)) == "succeeded"
    assert db.scalar(select(t.request.c.cursor)) == case.index + 1
    assert len(receipt.next_run_ids) == 1
    assert db.scalar(select(t.outbox.c.dedupe_key)) == f"stage.ready:{receipt.next_run_ids[0]}:1"
    assert db.scalar(select(t.system_record.c.kind)) == "checkpoint"
    assert db.scalar(select(t.artifact.c.id).where(t.artifact.c.id == prepared[0].ref.id))
    assert db.execute(select(t.event).where(t.event.c.type == "stage.succeeded")).one()
    before = snapshot(db)
    again = c.accept(db, case.lease, (), registry=REGISTRY, now=case.lease.expires_at)
    assert again == receipt.model_copy(update={"replayed": True})
    assert snapshot(db) == before


@pytest.mark.parametrize("fault", ["missing", "extra", "invalid", "symlink"])
def test_prepare_requires_exact_valid_files(commit_case, fault):
    case = commit_case()
    if fault == "missing":
        (case.output / "acceptance.json").unlink()
    elif fault == "extra":
        (case.output / "extra").write_text("extra")
    elif fault == "invalid":
        (case.output / "acceptance.json").write_text("{}")
    else:
        (case.output / "requirements").unlink()
        (case.output / "requirements").symlink_to(case.output / "acceptance.json")
    with pytest.raises(ArtifactError, match="^artifact_invalid$"):
        outputs(case)


@pytest.mark.parametrize("fault", ["generation", "policy_epoch", "expired", "cancelled", "blocked", "failed"])
def test_lost_lease_writes_nothing_and_rejection_once(db, commit_case, fault):
    case = commit_case()
    prepared = outputs(case)
    lease, at = case.lease, case.at
    if fault in ("generation", "policy_epoch"):
        lease = lease.model_copy(update={fault: 99})
    elif fault == "expired":
        at = lease.expires_at
    else:
        db.execute(update(t.request).where(t.request.c.id == case.r).values(status=fault))
    before = snapshot(db)
    with pytest.raises(c.LeaseLost):
        c.accept(db, lease, prepared, registry=REGISTRY, now=at)
    assert snapshot(db) == before
    db.commit()
    c.reject_output(db, lease, "lease_lost", now=at)
    db.commit()
    c.reject_output(db, lease, "lease_lost", now=at)
    events = db.execute(select(t.event).where(t.event.c.type == "attempt.output_rejected")).all()
    assert len(events) == 1
    assert events[0].payload == {
        "actor": "worker",
        "at": at.isoformat(),
        "requestId": case.r,
        "runId": case.run,
        "attemptId": lease.attempt_id,
        "reason": "lease_lost",
    }


def test_plan_digest_mismatch_writes_nothing(db, commit_case):
    case = commit_case("plan")
    value = dict(case.values["plan"], digest="f" * 64)
    (case.output / "plan.json").write_bytes(canonical_json(value))
    prepared = outputs(case)
    before = snapshot(db)
    with pytest.raises(ArtifactError, match="digest_mismatch"):
        c.accept(db, case.lease, prepared, registry=REGISTRY, now=case.at)
    assert snapshot(db) == before


@pytest.mark.parametrize(
    "point", ["insert_prepared", "change", "_checkpoint", "_save_plan", "schedule_next", "append_event"]
)
def test_accept_rolls_back_after_each_called_write(engine, commit_case, monkeypatch, point):
    case = commit_case("plan")
    prepared = outputs(case)
    with engine.connect() as conn:
        before = snapshot(conn)
    original = getattr(c, point)
    calls = []

    def explode(*args, **kwargs):
        original(*args, **kwargs)
        calls.append(True)
        raise RuntimeError("injected")

    monkeypatch.setattr(c, point, explode)
    with pytest.raises(RuntimeError, match="injected"), engine.begin() as conn:
        c.accept(conn, case.lease, prepared, registry=REGISTRY, now=case.at)
    assert calls
    with engine.connect() as conn:
        assert snapshot(conn) == before


def test_plan_versions_keep_keys_and_cancel_removed(db, commit_case):
    case = commit_case("plan")
    db.execute(update(t.task).where(t.task.c.id == case.task).values(status="planned"))
    db.execute(
        insert(t.task).values(
            project_id=case.p,
            request_id=case.r,
            id="old",
            key="TASK-OLD",
            title="Old",
            revision=1,
            status="planned",
            token_estimate=1,
        )
    )
    from aegisflow.contracts.artifacts import Plan

    value = Plan.model_validate(case.values["plan"])
    extra = value.tasks[0].model_copy(
        update={
            "key": "TASK-002",
            "depends_on": ("TASK-001",),
            "design_refs": (),
            "allowed_files": ("README.md",),
        }
    )
    value = value.model_copy(update={"tasks": (*value.tasks, extra)})
    value = value.model_copy(update={"digest": digest_of(value, {"digest"})})
    (case.output / "plan.json").write_bytes(canonical_json(value.model_dump(mode="json")))
    c.accept(db, case.lease, outputs(case), registry=REGISTRY, now=case.at)
    assert list(db.scalars(select(t.plan.c.version).order_by(t.plan.c.version))) == [1, 2]
    tasks = {row.key: row for row in db.execute(select(t.task))}
    assert tasks["TASK-001"].id == case.task
    assert tasks["TASK-OLD"].status == "cancelled"
    assert tasks["TASK-002"].status == "planned"
    assert db.scalar(select(t.request.c.status)) == "waiting_approval"


def test_last_task_stage_completes_task_and_changes_head_atomically(db, commit_case):
    case = commit_case("verify")
    case.scope = case.scope.model_copy(update={"head_sha": "c" * 40})
    value = dict(case.values["verify"], head_sha="c" * 40)
    (case.output / "verify.json").write_bytes(canonical_json(value))
    receipt = c.accept(db, case.lease, outputs(case), registry=REGISTRY, now=case.at, head_sha="c" * 40)
    assert db.scalar(select(t.task.c.status)) == "completed"
    assert db.scalar(select(t.request.c.head_sha)) == "c" * 40
    assert receipt.next_run_ids


@pytest.mark.parametrize("cancel", [False, True])
def test_accept_races_twenty_rounds(engine, commit_case, cancel, owner):
    from aegisflow.api.commands import CommandContext, Recorded, etag_of
    from aegisflow.api.controls import VersionBody, _control
    from aegisflow.api.sessions import Actor, SessionStore

    sessions = SessionStore(engine)
    for _ in range(20):
        case = commit_case()
        prepared = outputs(case)
        barrier = Barrier(2, timeout=10)

        sessions.clock = lambda at=case.at: at

        def race(index, case=case, prepared=prepared, barrier=barrier):
            with engine.begin() as conn:
                conn.execute(text("SET LOCAL lock_timeout = '5s'"))
                barrier.wait()
                if cancel and index:
                    row = conn.execute(
                        select(t.request).where(t.request.c.id == case.r).with_for_update()
                    ).one()
                    ctx = CommandContext(
                        engine=engine,
                        sessions=sessions,
                        token="unused",
                        actor=Actor(id=owner, kind="owner"),
                        project_id=case.p,
                        idempotency_key="cancel",
                        if_match=etag_of(case.r, row.revision),
                        trace_id="race",
                    )
                    result = _control(
                        ctx, REGISTRY, "cancel", case.r, VersionBody(revision=row.revision), conn
                    )
                    assert isinstance(result, Recorded)
                    return result
                try:
                    return c.accept(conn, case.lease, prepared, registry=REGISTRY, now=case.at)
                except c.LeaseLost:
                    return None

        with ThreadPoolExecutor(max_workers=2) as pool:
            results = list(pool.map(race, (0, 1)))
        with engine.connect() as conn:
            checkpoints = conn.execute(
                select(t.system_record).where(t.system_record.c.request_id == case.r)
            ).all()
            assert len(checkpoints) == (int(results[0] is not None) if cancel else 1)
            if cancel:
                assert conn.scalar(select(t.request.c.status).where(t.request.c.id == case.r)) == "cancelled"
                assert not conn.execute(
                    select(t.stage_run).where(
                        t.stage_run.c.request_id == case.r, t.stage_run.c.status.in_(("queued", "running"))
                    )
                ).all()
            else:
                left, right = results
                assert isinstance(left, c.CommitReceipt) and isinstance(right, c.CommitReceipt)
                assert sorted((left.replayed, right.replayed)) == [False, True]
                assert left.checkpoint_id == right.checkpoint_id


@pytest.mark.parametrize(
    "kind", [ErrorKind.TIMEOUT, ErrorKind.CRASH, ErrorKind.PREVIEW_UNAVAILABLE, ErrorKind.ARTIFACT_INVALID]
)
def test_temporary_retry_backoff_and_grant(db, commit_case, kind):
    case = commit_case()
    result = c.fail_attempt(db, case.lease, kind, registry=REGISTRY, policy=EnginePolicy(), now=case.at)
    run = db.execute(select(t.stage_run).where(t.stage_run.c.id == case.run)).one()
    assert result.action == "retry" and result.next_run_ids == (case.run,)
    assert run.status == "queued" and run.not_before == case.at + timedelta(seconds=5)
    assert db.scalar(select(t.outbox.c.dedupe_key)) == f"stage.ready:{case.run}:2"
    assert db.scalar(select(t.retry_grant.c.stage_run_id)) == case.run
    attempt = db.execute(select(t.attempt).where(t.attempt.c.id == case.lease.attempt_id)).one()
    assert attempt.ended_at == case.at and not attempt.holds_write and attempt.error_kind == kind


@pytest.mark.parametrize(
    ("stage", "kind", "target"),
    [
        ("verify", ErrorKind.TEST_FAIL, "implement"),
        ("implement", ErrorKind.SCOPE_VIOLATION, "implement"),
        ("design_check", ErrorKind.DESIGN_CHECK_FAIL, "ui_prototype"),
        ("browser_qa", ErrorKind.QA_FAIL, "implement"),
        ("review", ErrorKind.REVIEW_CHANGES, "implement"),
    ],
)
def test_routed_retry_and_used_grant(db, commit_case, task_run_seed, stage, kind, target):
    case = commit_case(stage, touches_ui=stage in ("design_check", "browser_qa"))
    task_run_seed.p, task_run_seed.r = case.p, case.r
    task_run_seed.approve(db)
    result = c.fail_attempt(db, case.lease, kind, registry=REGISTRY, policy=EnginePolicy(), now=case.at)
    assert result.action == "route" and len(result.next_run_ids) == 1
    run = db.execute(select(t.stage_run).where(t.stage_run.c.id == result.next_run_ids[0])).one()
    assert run.stage_id == target and run.status == "queued"
    assert db.scalar(select(t.retry_grant.c.stage_run_id)) == run.id
    assert db.scalar(select(t.stage_run.c.status).where(t.stage_run.c.id == case.run)) == "failed"
    assert db.scalar(select(t.request.c.cursor)) == run.step_index
    if target == "implement":
        assert run.task_id == case.task


@pytest.mark.parametrize(
    "kind",
    [
        k
        for k in ErrorKind
        if k
        not in {
            ErrorKind.TIMEOUT,
            ErrorKind.CRASH,
            ErrorKind.PREVIEW_UNAVAILABLE,
            ErrorKind.ARTIFACT_INVALID,
            ErrorKind.TEST_FAIL,
            ErrorKind.NO_CHANGE,
            ErrorKind.SCOPE_VIOLATION,
            ErrorKind.DESIGN_CHECK_FAIL,
            ErrorKind.QA_FAIL,
            ErrorKind.REVIEW_CHANGES,
        }
    ],
)
def test_not_retryable_blocks_with_error_kind(db, commit_case, kind):
    case = commit_case("implement")
    result = c.fail_attempt(db, case.lease, kind, registry=REGISTRY, policy=EnginePolicy(), now=case.at)
    assert result.action == "blocked" and result.reason == kind
    request = db.execute(select(t.request)).one()
    assert request.status == "blocked" and request.blocked_reason == kind
    assert request.policy_epoch == 1
    assert db.scalar(select(t.task.c.status)) == "failed"
    assert not db.execute(select(t.outbox)).all()


def test_no_change_retries_using_task_fix_grant(db, commit_case):
    case = commit_case("implement")
    result = c.fail_attempt(
        db, case.lease, ErrorKind.NO_CHANGE, registry=REGISTRY, policy=EnginePolicy(), now=case.at
    )
    assert result.action == "retry"
    grant = db.execute(select(t.retry_grant)).one()
    assert (grant.cause, grant.task_id, grant.stage_run_id) == ("fix", case.task, case.run)


def test_retry_limit_fails_request_and_task(db, commit_case):
    case = commit_case("verify")
    db.execute(update(t.request).values(extra_attempts=4))
    result = c.fail_attempt(
        db, case.lease, ErrorKind.TEST_FAIL, registry=REGISTRY, policy=EnginePolicy(), now=case.at
    )
    assert result.action == "failed" and result.reason == "retry_limit"
    assert db.scalar(select(t.request.c.status)) == "failed"
    assert db.scalar(select(t.request.c.policy_epoch)) == 1
    assert db.scalar(select(t.task.c.status)) == "failed"
    assert not db.execute(select(t.outbox)).all()


def test_retryable_without_route_blocks_without_spending_grant(db, commit_case):
    case = commit_case()
    result = c.fail_attempt(
        db, case.lease, ErrorKind.TEST_FAIL, registry=REGISTRY, policy=EnginePolicy(), now=case.at
    )
    assert result.action == "blocked"
    assert db.scalar(select(t.request.c.extra_attempts)) == 0


def test_fail_attempt_fences_before_any_write(db, commit_case):
    case = commit_case()
    before = snapshot(db)
    with pytest.raises(c.LeaseLost):
        c.fail_attempt(
            db,
            case.lease,
            ErrorKind.TIMEOUT,
            registry=REGISTRY,
            policy=EnginePolicy(),
            now=case.lease.expires_at,
        )
    assert snapshot(db) == before


def report_rows(conn, case):
    from uuid import uuid4

    from tests.api.conftest import artifact_row

    for kind in ("verify", "security"):
        value = dict(case.values[kind])
        if kind == "verify":
            value["scope"] = "request"
        conn.execute(
            insert(t.artifact).values(
                **artifact_row(
                    case.p, case.r, case.run, case.lease.attempt_id, kind, content=value, head_sha="b" * 40
                )
            )
        )
    if case.scope.task_id is None and case.stage == REGISTRY.stages["review"]:
        value = dict(
            baseline_digest="a" * 64,
            routes=[
                dict(
                    url="/",
                    console_errors=[],
                    request_errors=[],
                    axe=[],
                    screenshot=dict(comparison_key="home", path="home.png", sha256="a" * 64),
                )
            ],
            visual_diff=[],
            criteria=[],
            passed=True,
        )
        conn.execute(
            insert(t.artifact).values(
                **artifact_row(
                    case.p,
                    case.r,
                    case.run,
                    case.lease.attempt_id,
                    "browser_qa",
                    content=value,
                    head_sha="b" * 40,
                )
            )
        )
    checkpoint = c.CommitReceipt(
        run_id=case.run, attempt_id=case.lease.attempt_id, checkpoint_id=uuid4().hex, next_run_ids=()
    )
    c._checkpoint(conn, case.lease, checkpoint)
    task_run, attempt = uuid4().hex, uuid4().hex
    conn.execute(
        insert(t.stage_run).values(
            project_id=case.p,
            request_id=case.r,
            id=task_run,
            task_id=case.task,
            stage_id=REGISTRY.workflows["feature"].per_task[-1],
            scope="task",
            step_index=case.index - 3,
            status="succeeded",
            revision=1,
        )
    )
    conn.execute(
        insert(t.attempt).values(
            project_id=case.p,
            request_id=case.r,
            stage_run_id=task_run,
            id=attempt,
            generation=1,
            policy_epoch=0,
            ended_at=case.at,
            checkpoint_id=checkpoint.checkpoint_id,
        )
    )
    return checkpoint.checkpoint_id


@pytest.mark.parametrize("touches_ui", [False, True])
def test_sealed_evidence_reaches_final_gate_with_only_capability_blockers(db, commit_case, touches_ui):
    from aegisflow.api.artifacts import load_system_record
    from aegisflow.api.decisions import approval_blockers
    from aegisflow.contracts.artifacts import Evidence, SystemRef

    case = commit_case("review", final=True, touches_ui=touches_ui)
    checkpoint = report_rows(db, case)
    prepared = outputs(case)
    row = db.execute(select(t.request)).one()
    sealed = c.seal_evidence(db, case.store, case.scope, row, prepared)
    evidence = Evidence.model_validate(sealed.content)
    assert evidence.task_checkpoints == (checkpoint,)
    assert evidence.digest == digest_of(evidence, {"digest"})
    assert len(evidence.criteria) == 1
    assert evidence.criteria[0].artifact_ids == (evidence.verify_id,)
    receipt = c.accept(db, case.lease, (*prepared, sealed), registry=REGISTRY, now=case.at)
    payload = db.scalar(
        select(t.system_record.c.payload).where(t.system_record.c.id == receipt.checkpoint_id)
    )
    ref = SystemRef.model_validate({key: payload[key] for key in SystemRef.model_fields})
    assert load_system_record(db, ref) is not None
    next_run = db.execute(select(t.stage_run).where(t.stage_run.c.id == receipt.next_run_ids[0])).one()
    from aegisflow.orchestration.claim import Lease

    # Chạy bước mở PR bằng output giả rồi để scheduler mở gate thật.
    db.execute(update(t.stage_run).where(t.stage_run.c.id == next_run.id).values(status="running"))
    from uuid import uuid4

    lease = Lease(
        project_id=case.p,
        request_id=case.r,
        run_id=next_run.id,
        attempt_id=uuid4().hex,
        generation=1,
        policy_epoch=0,
        expires_at=case.lease.expires_at,
    )
    db.execute(
        insert(t.attempt).values(
            project_id=case.p,
            request_id=case.r,
            id=lease.attempt_id,
            stage_run_id=next_run.id,
            generation=1,
            policy_epoch=0,
            holds_write=True,
            lease_expires_at=lease.expires_at,
        )
    )
    scope = case.scope.model_copy(
        update={"stage_run_id": next_run.id, "attempt_id": lease.attempt_id, "kind": "pr"}
    )
    pr = dict(
        repo="fake",
        branch="fake",
        base_sha="a" * 40,
        head_sha="b" * 40,
        evidence_digest=sealed.ref.sha256,
        url="fake",
        number=1,
    )
    (case.output / "pr.json").write_bytes(canonical_json(pr))
    output = prepare(case.store, scope, Path("pr.json"), "worker")
    c.accept(db, lease, (output,), registry=REGISTRY, now=case.at)
    request = db.execute(select(t.request)).one()
    gate = db.execute(select(t.gate)).one()
    assert request.status == "pr_open"
    from aegisflow.settings import Settings

    assert approval_blockers(db, request, gate, Settings(database_url="test", data_dir=case.store.root)) == (
        "merge_protection_required",
        "capability_unavailable",
    )


@pytest.mark.parametrize("changed", ["verify", "security", "browser_qa", "head", "plan", "checkpoint"])
def test_evidence_snapshot_changed_is_stale_and_writes_nothing(db, commit_case, changed):
    from tests.api.conftest import artifact_row

    case = commit_case("review", final=True, touches_ui=changed == "browser_qa")
    checkpoint = report_rows(db, case)
    prepared = outputs(case)
    sealed = c.seal_evidence(db, case.store, case.scope, db.execute(select(t.request)).one(), prepared)
    if changed in ("verify", "security", "browser_qa"):
        content = db.scalar(select(t.artifact.c.content).where(t.artifact.c.kind == changed))
        db.execute(
            insert(t.artifact).values(
                **artifact_row(
                    case.p,
                    case.r,
                    case.run,
                    case.lease.attempt_id,
                    changed,
                    content=content,
                    head_sha="b" * 40,
                    created_at=sealed.ref.created_at + timedelta(seconds=1),
                )
            )
        )
    elif changed == "head":
        db.execute(update(t.request).values(head_sha="c" * 40))
    elif changed == "plan":
        db.execute(update(t.plan).values(digest="c" * 64))
    else:
        db.execute(
            update(t.attempt).where(t.attempt.c.checkpoint_id == checkpoint).values(checkpoint_id=None)
        )
    before = snapshot(db)
    with pytest.raises(ArtifactError, match="stale_revision"):
        c.accept(db, case.lease, (*prepared, sealed), registry=REGISTRY, now=case.at)
    assert snapshot(db) == before


def test_routed_outputs_are_excluded_but_history_and_receipt_remain(db, commit_case):
    from aegisflow.api.decisions import _latest_artifacts

    case = commit_case("review", final=True)
    report_rows(db, case)
    assert "verify" in _latest_artifacts(db, db.execute(select(t.request)).one())
    c.fail_attempt(
        db, case.lease, ErrorKind.REVIEW_CHANGES, registry=REGISTRY, policy=EnginePolicy(), now=case.at
    )
    assert "verify" not in _latest_artifacts(db, db.execute(select(t.request)).one())
    assert db.execute(select(t.artifact).where(t.artifact.c.kind == "verify")).all()
    assert db.execute(select(t.system_record)).all()


@pytest.mark.parametrize("fault", ["digest", "content", "scope", "head"])
def test_prepared_integrity_is_checked_before_writes(db, commit_case, fault):
    case = commit_case()
    prepared = list(outputs(case))
    item = prepared[0]
    if fault == "digest":
        prepared[0] = item.model_copy(update={"ref": item.ref.model_copy(update={"sha256": "f" * 64})})
    elif fault == "content":
        prepared[0] = item.model_copy(update={"content": {"criteria": []}})
    elif fault == "scope":
        prepared[0] = item.model_copy(update={"ref": item.ref.model_copy(update={"request_id": "other"})})
    else:
        prepared[0] = item.model_copy(update={"ref": item.ref.model_copy(update={"head_sha": "f" * 40})})
    before = snapshot(db)
    with pytest.raises(ArtifactError):
        c.accept(db, case.lease, tuple(prepared), registry=REGISTRY, now=case.at)
    assert snapshot(db) == before


@pytest.mark.parametrize("stage", ["plan", "verify"])
def test_accept_rollback_after_every_database_write(engine, commit_case, stage):
    from sqlalchemy import event

    case = commit_case(stage)
    prepared = outputs(case)
    writes = []

    def observe(conn, cursor, statement, parameters, context, many):
        if statement.lstrip().split()[0].upper() in ("INSERT", "UPDATE", "DELETE"):
            writes.append(statement)

    with engine.connect() as conn:
        before = snapshot(conn)
        conn.rollback()
        event.listen(conn, "after_cursor_execute", observe)
        c.accept(conn, case.lease, prepared, registry=REGISTRY, now=case.at)
        conn.rollback()
        event.remove(conn, "after_cursor_execute", observe)
    assert len(writes) >= 10
    for target in range(len(writes)):
        seen = []

        def inject(conn, cursor, statement, parameters, context, many, target=target, seen=seen):
            if statement.lstrip().split()[0].upper() in ("INSERT", "UPDATE", "DELETE"):
                seen.append(statement)
                if len(seen) == target + 1:
                    raise RuntimeError("injected_write")

        with engine.connect() as conn:
            event.listen(conn, "after_cursor_execute", inject)
            with pytest.raises(RuntimeError, match="injected_write"), conn.begin():
                c.accept(conn, case.lease, prepared, registry=REGISTRY, now=case.at)
            event.remove(conn, "after_cursor_execute", inject)
            assert snapshot(conn) == before
        assert len(seen) == target + 1


@pytest.mark.parametrize(
    "status", ["planned", "queued", "running", "paused", "blocked", "failed", "completed"]
)
def test_replan_cancels_every_removed_task_status(db, commit_case, status):
    case = commit_case("plan")
    db.execute(
        insert(t.task).values(
            project_id=case.p,
            request_id=case.r,
            id="removed",
            key="TASK-OLD",
            title="Old",
            revision=1,
            status=status,
            token_estimate=1,
        )
    )
    c.accept(db, case.lease, outputs(case), registry=REGISTRY, now=case.at)
    assert db.scalar(select(t.task.c.status).where(t.task.c.id == "removed")) == "cancelled"


def test_final_verify_routes_to_task_and_charges_fix_grant(db, commit_case, task_run_seed):
    case = commit_case("verify", final=True)
    task_run_seed.p, task_run_seed.r = case.p, case.r
    task_run_seed.approve(db)
    result = c.fail_attempt(
        db, case.lease, ErrorKind.TEST_FAIL, registry=REGISTRY, policy=EnginePolicy(), now=case.at
    )
    assert result.action == "route"
    run = db.execute(select(t.stage_run).where(t.stage_run.c.id == result.next_run_ids[0])).one()
    assert run.task_id == case.task and run.stage_id == REGISTRY.workflows["feature"].per_task[0]
    assert db.scalar(select(t.retry_grant.c.task_id)) == case.task


@pytest.mark.parametrize("paused", [True, False])
def test_accept_paused_or_unsupported_next_stage(db, commit_case, paused):
    case = commit_case()
    if paused:
        db.execute(update(t.request).values(status="paused"))
    result = c.accept(db, case.lease, outputs(case), registry=REGISTRY, supported=frozenset(), now=case.at)
    assert result.next_run_ids == ()
    assert db.scalar(select(t.request.c.status)) == ("paused" if paused else "blocked")
    assert db.scalar(select(t.stage_run.c.status).where(t.stage_run.c.id == case.run)) == "succeeded"
    assert (
        db.scalar(select(t.attempt.c.checkpoint_id).where(t.attempt.c.id == case.lease.attempt_id))
        == result.checkpoint_id
    )


@pytest.mark.parametrize(
    "status", ["planned", "queued", "running", "paused", "blocked", "failed", "completed", "cancelled"]
)
def test_replan_keeps_task_row_and_resets_it_for_new_plan(db, commit_case, status):
    case = commit_case("plan")
    db.execute(update(t.task).where(t.task.c.id == case.task).values(status=status))
    c.accept(db, case.lease, outputs(case), registry=REGISTRY, now=case.at)
    row = db.execute(select(t.task).where(t.task.c.key == "TASK-001")).one()
    assert row.id == case.task and row.status == "planned"


def test_database_time_drives_failure_backoff(db, commit_case):
    from sqlalchemy import func

    case = commit_case()
    before = db.scalar(select(func.clock_timestamp()))
    db.execute(
        update(t.attempt)
        .where(t.attempt.c.id == case.lease.attempt_id)
        .values(lease_expires_at=before + timedelta(seconds=45))
    )
    result = c.fail_attempt(db, case.lease, ErrorKind.TIMEOUT, registry=REGISTRY, policy=EnginePolicy())
    after = db.scalar(select(func.clock_timestamp()))
    row = db.execute(select(t.stage_run).where(t.stage_run.c.id == case.run)).one()
    assert result.action == "retry"
    assert before + timedelta(seconds=5) <= row.not_before <= after + timedelta(seconds=5)


def test_invalid_new_head_is_rejected_without_writes(db, commit_case):
    case = commit_case()
    prepared = tuple(
        p.model_copy(update={"ref": p.ref.model_copy(update={"head_sha": None})}) for p in outputs(case)
    )
    before = snapshot(db)
    with pytest.raises(ArtifactError):
        c.accept(db, case.lease, prepared, registry=REGISTRY, head_sha="invalid", now=case.at)
    assert snapshot(db) == before


@pytest.mark.parametrize("limit", [False, True])
def test_failure_while_paused_ends_the_attempt_and_waits(db, commit_case, limit):
    case = commit_case("verify")
    db.execute(update(t.request).values(status="paused", previous_status="running"))
    if limit:
        db.execute(update(t.request).values(extra_attempts=4))
    result = c.fail_attempt(
        db, case.lease, ErrorKind.TEST_FAIL, registry=REGISTRY, policy=EnginePolicy(), now=case.at
    )
    assert (result.action, result.next_run_ids) == ("failed" if limit else "route", ())
    attempt = db.execute(select(t.attempt).where(t.attempt.c.id == case.lease.attempt_id)).one()
    assert attempt.ended_at == case.at and not attempt.holds_write
    assert db.scalar(select(t.request.c.status)) == ("failed" if limit else "paused")
    event = db.execute(select(t.event).where(t.event.c.type == "stage.failed")).one()
    assert (event.payload["errorKind"], event.payload["action"]) == ("test_fail", result.action)
    assert not db.execute(select(t.outbox)).all()


def test_accept_rejects_failed_report_without_writes(db, commit_case):
    case = commit_case("verify")
    value = dict(case.values["verify"], passed=False)
    (case.output / "verify.json").write_bytes(canonical_json(value))
    prepared = outputs(case)
    before = snapshot(db)
    with pytest.raises(ArtifactError, match="artifact_invalid"):
        c.accept(db, case.lease, prepared, registry=REGISTRY, now=case.at)
    assert snapshot(db) == before


def test_failed_report_insert_rolls_back(engine, commit_case, monkeypatch):
    case = commit_case("verify")
    value = dict(case.values["verify"], passed=False)
    (case.output / "verify.json").write_bytes(canonical_json(value))
    prepared = outputs(case)
    with engine.connect() as conn:
        before = snapshot(conn)
    original = c.insert_prepared
    calls = []

    def explode(*args, **kwargs):
        original(*args, **kwargs)
        calls.append(True)
        raise RuntimeError("injected")

    monkeypatch.setattr(c, "insert_prepared", explode)
    with pytest.raises(RuntimeError, match="injected"), engine.begin() as conn:
        c.fail_attempt(
            conn,
            case.lease,
            ErrorKind.TEST_FAIL,
            reports=prepared,
            registry=REGISTRY,
            policy=EnginePolicy(),
            now=case.at,
        )
    assert calls
    with engine.connect() as conn:
        assert snapshot(conn) == before


def test_failed_report_is_recorded_but_not_latest(db, commit_case):
    from aegisflow.api.decisions import _latest_artifacts

    case = commit_case("security", final=True)
    (case.output / "security.json").write_bytes(canonical_json(dict(case.values["security"], passed=False)))
    prepared = outputs(case)
    outcome = c.fail_attempt(
        db,
        case.lease,
        ErrorKind.SECURITY_BLOCKED,
        reports=prepared,
        registry=REGISTRY,
        policy=EnginePolicy(),
        now=case.at,
    )
    assert outcome.action == "blocked"
    attempt = db.execute(select(t.attempt).where(t.attempt.c.id == case.lease.attempt_id)).one()
    assert attempt.output_artifact_ids == [p.ref.id for p in prepared]
    request = db.execute(select(t.request).where(t.request.c.id == case.r)).one()
    latest = _latest_artifacts(db, request)
    assert "security" not in latest or latest["security"].id != prepared[0].ref.id


def test_review_unknown_task_is_invalid_without_writes(db, commit_case):
    case = commit_case("review", final=True)
    value = dict(
        verdict="changes",
        must_fix=[dict(task_key="TASK-999", file="README.md", problem="Issue", fix="Fix")],
        follow_up=[],
    )
    (case.output / "review.json").write_bytes(canonical_json(value))
    prepared = outputs(case)
    before = snapshot(db)
    with pytest.raises(ArtifactError, match="artifact_invalid"):
        c.fail_attempt(
            db,
            case.lease,
            ErrorKind.REVIEW_CHANGES,
            reports=prepared,
            registry=REGISTRY,
            policy=EnginePolicy(),
            now=case.at,
        )
    assert snapshot(db) == before


@pytest.mark.parametrize(
    ("kind", "error"), [("design_check", ErrorKind.DESIGN_CHECK_FAIL), ("browser_qa", ErrorKind.QA_FAIL)]
)
def test_failed_ui_report_is_saved_and_routes(db, commit_case, kind, error):
    from types import SimpleNamespace

    from aegisflow.execution.fake_delivery_content import BUILDERS
    from aegisflow.execution.fake_plan_content import _acceptance

    case = commit_case(kind, touches_ui=True)
    content = BUILDERS[kind](SimpleNamespace(), 1, "a" * 40, _acceptance(), REGISTRY, "TASK-001")
    content["passed"] = False
    if kind == "browser_qa":
        content["criteria"] = [dict(id="app", result="fail", note="app")]
    (case.output / f"{kind}.json").write_bytes(canonical_json(content))
    if "screenshots" in c.adapter_outputs(case.stage, "feature"):
        (case.output / "screenshots").write_bytes(b"simulated")
    prepared = outputs(case)
    result = c.fail_attempt(
        db, case.lease, error, reports=prepared, registry=REGISTRY, policy=EnginePolicy(), now=case.at
    )
    assert result.action == "route"
    assert db.scalar(select(t.attempt.c.error_kind).where(t.attempt.c.id == case.lease.attempt_id)) == error
    assert db.scalar(
        select(t.artifact.c.id).where(
            t.artifact.c.id == next(p.ref.id for p in prepared if p.ref.kind == kind)
        )
    )


def test_acceptance_reader_ignores_failed_run(db, commit_case):
    case = commit_case("verify")
    request = db.execute(select(t.request).where(t.request.c.id == case.r)).one()
    original = c._acceptance(db, request)
    (case.output / "acceptance.json").write_bytes(canonical_json({"criteria": []}))
    prepared = prepare(
        case.store, case.scope.model_copy(update={"kind": "acceptance"}), Path("acceptance.json"), "worker"
    )
    c.insert_prepared(db, prepared)
    db.execute(update(t.stage_run).where(t.stage_run.c.id == case.run).values(status="failed"))
    assert c._acceptance(db, request) == original


@pytest.mark.parametrize("previous", [None, "b" * 40])
def test_failed_request_verify_new_head_is_stored_and_routes(db, commit_case, task_run_seed, previous):
    case = commit_case("verify", final=True)
    task_run_seed.p, task_run_seed.r = case.p, case.r
    task_run_seed.approve(db)
    candidate = "c" * 40
    db.execute(update(t.request).where(t.request.c.id == case.r).values(head_sha=previous))
    value = dict(case.values["verify"], head_sha=candidate, passed=False)
    (case.output / "verify.json").write_bytes(canonical_json(value))
    scope = case.scope.model_copy(update={"head_sha": candidate})
    prepared = c.prepare_outputs(case.store, scope, case.stage, "feature", case.output)
    with pytest.raises(ArtifactError, match="stale_revision"):
        c.fail_attempt(
            db,
            case.lease,
            ErrorKind.TEST_FAIL,
            reports=prepared,
            registry=REGISTRY,
            policy=EnginePolicy(),
            now=case.at,
        )
    result = c.fail_attempt(
        db,
        case.lease,
        ErrorKind.TEST_FAIL,
        reports=prepared,
        registry=REGISTRY,
        policy=EnginePolicy(),
        now=case.at,
        head_sha=candidate,
    )
    assert result.action == "route"
    assert db.scalar(select(t.request.c.head_sha).where(t.request.c.id == case.r)) == previous
    assert db.scalar(select(t.artifact.c.id).where(t.artifact.c.id == prepared[0].ref.id))
    assert (
        db.scalar(select(t.stage_run.c.task_id).where(t.stage_run.c.id == result.next_run_ids[0]))
        == case.task
    )


def test_qa_without_ui_tasks_blocks_without_grant(db, commit_case):
    from types import SimpleNamespace

    from aegisflow.contracts.artifacts import Plan
    from aegisflow.execution.fake_delivery_content import BUILDERS
    from aegisflow.execution.fake_plan_content import _acceptance

    case = commit_case("browser_qa", touches_ui=True)
    row = db.execute(select(t.plan).where(t.plan.c.request_id == case.r)).one()
    plan = Plan.model_validate(row.payload)
    plan = plan.model_copy(
        update={
            "tasks": tuple(task.model_copy(update={"ui": None, "touches_ui": False}) for task in plan.tasks)
        }
    )
    db.execute(
        update(t.plan).where(t.plan.c.request_id == case.r).values(payload=plan.model_dump(mode="json"))
    )
    content = BUILDERS["browser_qa"](SimpleNamespace(), 1, "a" * 40, _acceptance(), REGISTRY, "TASK-001")
    content.update(passed=False, criteria=[dict(id="app", result="fail", note="app")])
    (case.output / "browser_qa.json").write_bytes(canonical_json(content))
    (case.output / "screenshots").write_bytes(b"simulated")
    result = c.fail_attempt(
        db,
        case.lease,
        ErrorKind.QA_FAIL,
        reports=outputs(case),
        registry=REGISTRY,
        policy=EnginePolicy(),
        now=case.at,
    )
    assert result.action == "blocked" and result.reason == "qa_fail"
    assert db.scalar(select(t.retry_grant.c.id).where(t.retry_grant.c.request_id == case.r)) is None


def test_accept_refuses_diff_without_package_check(db, commit_case):
    from aegisflow.orchestration.outputs import adapter_outputs

    stage = next(
        k for k, s in REGISTRY.stages.items() if s.kind == "llm" and "diff" in adapter_outputs(s, "feature")
    )
    case = commit_case(stage)
    row = db.execute(select(t.plan).where(t.plan.c.request_id == case.lease.request_id)).one()
    payload = dict(row.payload)
    payload["outside_library"] = [
        {"name": "allowed", "ecosystem": "npm", "purpose": "Feature", "reason": "Needed"}
    ]
    db.execute(update(t.plan).where(t.plan.c.request_id == case.lease.request_id).values(payload=payload))
    prepared = outputs(case)
    with pytest.raises(ArtifactError, match="package_undeclared"):
        c.accept(db, case.lease, prepared, registry=REGISTRY, now=case.at)


def test_package_cause_is_kept_in_owner_event(db, commit_case):
    from aegisflow.execution.adapter import LastError

    case = commit_case()
    cause = LastError(code="package_undeclared", items=("socket.io in package.json",))
    c.fail_attempt(
        db,
        case.lease,
        ErrorKind.ARTIFACT_INVALID,
        registry=REGISTRY,
        policy=EnginePolicy(),
        now=case.at,
        cause=cause,
    )
    payload = db.scalar(select(t.event.c.payload).where(t.event.c.type == "stage.failed"))
    assert payload["cause"] == cause.model_dump(mode="json")
