"""Khóa bằng chứng bằng quyết định chất lượng và kiểm lại snapshot."""

from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy
from datetime import timedelta
from threading import Barrier
from uuid import uuid4

import pytest
from sqlalchemy import insert, select, text, update

from aegisflow.contracts.artifacts import ArtifactError, Evidence
from aegisflow.contracts.base import canonical_json
from aegisflow.contracts.entities import ErrorKind
from aegisflow.db import tables as t
from aegisflow.orchestration import commit as c
from aegisflow.orchestration import outputs as o
from aegisflow.orchestration.policy import EnginePolicy
from tests.api.conftest import artifact_row
from tests.orchestration.conftest import REGISTRY
from tests.orchestration.test_commit import outputs, report_rows, snapshot


def ready(db, commit_case):
    stage = next(
        name
        for name in REGISTRY.workflows["feature"].final.stages
        if "review" in c.adapter_outputs(REGISTRY.stages[name], "feature")
    )
    case = commit_case(stage, final=True)
    report_rows(db, case)
    return case


def seal(db, case, prepared=None):
    row = db.execute(select(t.request).where(t.request.c.id == case.r)).one()
    return c.seal_evidence(db, case.store, case.scope, row, outputs(case) if prepared is None else prepared)


@pytest.mark.parametrize(
    ("fault", "kind", "code", "items"),
    [
        ("verify_head", ErrorKind.STALE_REVISION, "stale_head", ("verify",)),
        ("verify_row_head", ErrorKind.STALE_REVISION, "stale_head", ("verify",)),
        ("security_head", ErrorKind.STALE_REVISION, "stale_head", ("security",)),
        ("zero", ErrorKind.TEST_FAIL, "no_tests", ("unit",)),
        ("missing", ErrorKind.TEST_FAIL, "suite_missing", ("unit",)),
        ("criterion", ErrorKind.TEST_FAIL, "criteria_missing", ("AC-1",)),
        ("task_only", ErrorKind.TEST_FAIL, "criteria_missing", ("AC-1",)),
        ("security", ErrorKind.SECURITY_BLOCKED, "security_open", ("semgrep:rule:README.md:1",)),
        ("review_head", ErrorKind.STALE_REVISION, "stale_head", ("review",)),
        ("outside", ErrorKind.REVIEW_CHANGES, "review_invalid", ("outside_task",)),
        ("plan", ErrorKind.STALE_REVISION, "stale_head", ("plan",)),
    ],
)
def test_seal_refusal_kind_and_reasons(db, commit_case, fault, kind, code, items):
    case = ready(db, commit_case)
    if fault in ("verify_head", "zero", "missing", "criterion", "task_only"):
        value = deepcopy(db.scalar(select(t.artifact.c.content).where(t.artifact.c.kind == "verify")))
        if fault == "verify_head":
            value["head_sha"] = "c" * 40
        elif fault == "zero":
            value["suites"][0].update(executed=0, passed=0, test_ids=[])
            value["suites"].append(
                dict(id="extra", executed=1, passed=1, failed=0, skipped=0, test_ids=["other"])
            )
        elif fault == "missing":
            value["suites"][0]["id"] = "extra"
        elif fault == "criterion":
            value["suites"][0]["test_ids"] = ["other"]
        else:
            value["scope"] = "task"
        if fault == "task_only":
            run = db.execute(select(t.stage_run).where(t.stage_run.c.task_id == case.task)).one()
            attempt = db.scalar(select(t.attempt.c.id).where(t.attempt.c.stage_run_id == run.id))
            db.execute(
                update(t.artifact)
                .where(t.artifact.c.kind == "verify")
                .values(
                    content=value, scope="task", task_id=case.task, stage_run_id=run.id, attempt_id=attempt
                )
            )
        else:
            db.execute(update(t.artifact).where(t.artifact.c.kind == "verify").values(content=value))
    elif fault in ("verify_row_head", "security_head"):
        db.execute(
            update(t.artifact)
            .where(t.artifact.c.kind == fault.removesuffix("_row_head").removesuffix("_head"))
            .values(head_sha="c" * 40)
        )
    elif fault == "security":
        value = dict(
            passed=False,
            llm_notes="",
            findings=[
                dict(tool="semgrep", rule="rule", file="README.md", line=1, severity="high", status="open")
            ],
        )
        db.execute(update(t.artifact).where(t.artifact.c.kind == "security").values(content=value))
    elif fault == "review_head":
        case.scope = case.scope.model_copy(update={"head_sha": "c" * 40})
    elif fault == "outside":
        value = dict(
            verdict="changes",
            must_fix=[dict(task_key="TASK-001", file="outside.py", problem="repair", fix="repair")],
            follow_up=[],
        )
        (case.output / "review.json").write_bytes(canonical_json(value))
    else:
        db.execute(update(t.plan).values(digest="c" * 64))
    before = snapshot(db)
    with pytest.raises(ArtifactError) as caught:
        seal(db, case)
    error = caught.value
    assert isinstance(error, c.EvidenceRefused)
    assert o.evidence_error(error.reasons) == kind
    assert (code, items) in [(r.code, r.items) for r in error.reasons]
    assert snapshot(db) == before
    c.fail_attempt(
        db, case.lease, kind, registry=REGISTRY, policy=EnginePolicy(), reasons=error.reasons, now=case.at
    )
    event = db.execute(select(t.event).where(t.event.c.type == "stage.failed")).one()
    assert event.payload["reasons"] == [dict(code=r.code, items=list(r.items)) for r in error.reasons]
    assert db.scalar(select(t.attempt.c.error_kind).where(t.attempt.c.id == case.lease.attempt_id)) == kind


@pytest.mark.parametrize("changed", ["head", "verify", "refused"])
def test_seal_accept_race_rechecks_snapshot(engine, db, commit_case, changed):
    case = ready(db, commit_case)
    prepared = outputs(case)
    sealed = seal(db, case, prepared)
    assert (
        c._evidence(db, db.execute(select(t.request)).one(), prepared).model_dump(mode="json")
        == sealed.content
    )
    db.commit()
    barrier = Barrier(2, timeout=10)

    def mutate():
        with engine.begin() as conn:
            conn.execute(text("SET LOCAL lock_timeout = '5s'"))
            barrier.wait()
            if changed == "head":
                conn.execute(update(t.request).where(t.request.c.id == case.r).values(head_sha="c" * 40))
            elif changed == "refused":
                conn.execute(update(t.plan).where(t.plan.c.request_id == case.r).values(digest="c" * 64))
            else:
                run, attempt = uuid4().hex, uuid4().hex
                stage = next(
                    name
                    for name in REGISTRY.workflows["feature"].final.stages
                    if "verify" in c.adapter_outputs(REGISTRY.stages[name], "feature")
                )
                conn.execute(
                    insert(t.stage_run).values(
                        project_id=case.p,
                        request_id=case.r,
                        id=run,
                        stage_id=stage,
                        scope="request",
                        status="succeeded",
                        revision=1,
                        plan_version=1,
                    )
                )
                conn.execute(
                    insert(t.attempt).values(
                        project_id=case.p,
                        request_id=case.r,
                        stage_run_id=run,
                        id=attempt,
                        generation=1,
                        policy_epoch=0,
                        ended_at=case.at,
                    )
                )
                value = conn.scalar(select(t.artifact.c.content).where(t.artifact.c.kind == "verify"))
                conn.execute(
                    insert(t.artifact).values(
                        **artifact_row(
                            case.p,
                            case.r,
                            run,
                            attempt,
                            "verify",
                            content=value,
                            head_sha="b" * 40,
                            created_at=sealed.ref.created_at + timedelta(seconds=1),
                        )
                    )
                )
        barrier.wait()

    def accept():
        with engine.connect() as conn:
            conn.execute(text("SET LOCAL lock_timeout = '5s'"))
            barrier.wait()
            barrier.wait()
            before = snapshot(conn)
            with pytest.raises(ArtifactError, match="^stale_revision$"):
                c.accept(conn, case.lease, (*prepared, sealed), registry=REGISTRY, now=case.at)
            assert snapshot(conn) == before
            assert conn.scalar(select(t.artifact.c.id).where(t.artifact.c.kind == "evidence")) is None

    with ThreadPoolExecutor(max_workers=2) as pool:
        futures = [pool.submit(mutate), pool.submit(accept)]
        for future in futures:
            future.result(timeout=20)


def test_task_verifies_use_current_accepted_latest(db, commit_case):
    case = ready(db, commit_case)
    source = db.execute(select(t.stage_run).where(t.stage_run.c.task_id == case.task)).one()
    verify = deepcopy(case.values["verify"])
    verify["scope"] = "task"
    chosen = None
    for index, (status, reason, version) in enumerate(
        (
            ("succeeded", None, 1),
            ("succeeded", None, 1),
            ("succeeded", "superseded", 1),
            ("failed", None, 1),
            ("succeeded", None, 2),
        )
    ):
        run, attempt = uuid4().hex, uuid4().hex
        db.execute(
            insert(t.stage_run).values(
                **(
                    {k: v for k, v in source._mapping.items() if k != "seq"}
                    | dict(id=run, run_no=index + 2, status=status, reason=reason, plan_version=version)
                )
            )
        )
        db.execute(
            insert(t.attempt).values(
                project_id=case.p,
                request_id=case.r,
                stage_run_id=run,
                id=attempt,
                generation=1,
                policy_epoch=0,
                ended_at=case.at,
            )
        )
        artifact = artifact_row(
            case.p,
            case.r,
            run,
            attempt,
            "verify",
            content=verify,
            head_sha="b" * 40,
            created_at=case.at + timedelta(days=400, seconds=index),
            task_id=case.task,
            scope="task",
        )
        db.execute(insert(t.artifact).values(**artifact))
        if index == 1:
            chosen = artifact["id"]
    evidence = Evidence.model_validate(seal(db, case).content)
    assert evidence.criteria[0].artifact_ids == (evidence.verify_id, chosen)


def test_accepted_follow_up_creates_no_request(db, commit_case):
    case = ready(db, commit_case)
    review = dict(verdict="approve", must_fix=[], follow_up=[dict(title="Later", why="Separate work")])
    (case.output / "review.json").write_bytes(canonical_json(review))
    prepared = outputs(case)
    row = db.execute(select(t.request).where(t.request.c.id == case.r)).one()
    sealed = c.seal_evidence(db, case.store, case.scope, row, prepared)
    before = db.scalars(select(t.request.c.id)).all()
    c.accept(db, case.lease, (*prepared, sealed), registry=REGISTRY, now=case.at)
    assert db.scalars(select(t.request.c.id)).all() == before
    stored = db.scalar(
        select(t.artifact.c.content).where(
            t.artifact.c.id == Evidence.model_validate(sealed.content).review_id
        )
    )
    assert stored == review


def test_worker_records_seal_failure_then_repairs(
    client, signed_in, member_project, bind_repository, engine, tmp_path
):
    import json

    from aegisflow.execution.fake_adapter import FakeAdapter
    from tests.orchestration.test_simulation import simulate_to_pr

    class Adapter(FakeAdapter):
        changed = False

        def run(self, stage_input, output_dir, stop):
            result = super().run(stage_input, output_dir, stop)
            if not self.changed and stage_input.task_key is None and (output_dir / "verify.json").exists():
                path = output_dir / "verify.json"
                value = json.loads(path.read_bytes())
                value["suites"][0]["id"] = "other"
                path.write_bytes(canonical_json(value))
                self.changed = True
            return result

    adapter = Adapter(REGISTRY)
    simulate_to_pr(
        client, signed_in, member_project, bind_repository, engine, tmp_path, "small-change", False, adapter
    )
    assert adapter.changed
    with engine.connect() as conn:
        events = conn.execute(select(t.event).where(t.event.c.type == "stage.failed")).all()
        assert len(events) == 1
        assert events[0].payload["errorKind"] == ErrorKind.TEST_FAIL
        assert events[0].payload["reasons"] == [
            dict(code="suite_missing", items=["unit"]),
            dict(code="criteria_missing", items=["AC-1"]),
        ]


def test_failure_event_bounds_reason_items(db, commit_case):
    from aegisflow.quality.seal import Reason

    case = commit_case()
    reasons = (Reason(code="security_open", items=tuple("path/" * 50 + str(i) for i in range(25))),)
    c.fail_attempt(
        db,
        case.lease,
        ErrorKind.SECURITY_BLOCKED,
        registry=REGISTRY,
        policy=EnginePolicy(),
        reasons=reasons,
        now=case.at,
    )
    payload = db.scalar(select(t.event.c.payload).where(t.event.c.type == "stage.failed"))
    assert payload["reasons"] == [
        dict(code="security_open", items=[item[:200] for item in reasons[0].items[:20]])
    ]
