from decimal import Decimal

import pytest

from aegisflow.contracts.artifacts import Acceptance, Criterion, Plan, PlanTask, Verify, VerifySuite
from aegisflow.quality.criteria import Receipt, VerifyRecord, build_matrix, missing
from aegisflow.quality.criteria import tests_dropped as dropped

HEAD = "a" * 40
OLD = "b" * 40


def criterion(kind="test", **changes):
    data = dict(
        id="c",
        text="criterion",
        how_to_check=kind,
        required=True,
        expected="yes",
        producer="p",
        scope="request",
        check_revision=1,
        evidence_source="source",
    )
    data[kind] = {
        "test": dict(suite="suite", test_id="case"),
        "metric": dict(
            unit="ms",
            comparator="<=",
            threshold=1.0,
            measurement_scope="request",
            sample="sample",
            environment="env",
        ),
        "manual": dict(authorized_actor="alice", observation="observe", receipt_scope="head"),
    }[kind]
    data.update(changes)
    return Criterion.model_validate(data)


def plan():
    def task(key, criteria):
        return PlanTask.model_validate(
            dict(
                key=key,
                title="title",
                goal="goal",
                allowed_files=["a.py"],
                depends_on=[],
                tests=[],
                criteria=criteria,
                touches_ui=False,
                touches_backend=True,
                risk="low",
                skills=[],
            )
        )

    return Plan.model_validate(
        dict(
            version=1,
            digest="a" * 64,
            base_sha=HEAD,
            workflow="flow",
            acceptance_digest="a" * 64,
            config_digest="a" * 64,
            tasks=[task("TASK-1", ["c"]), task("TASK-2", ["c"])],
            required_suites=[],
            missing_skills=[],
        )
    )


def verify(*, suite=None, head=HEAD, scope="request"):
    return Verify.model_validate(
        dict(
            scope=scope,
            snapshot_id="snap",
            head_sha=head,
            commands=[],
            suites=[] if suite is None else [suite],
            passed=False,
        )
    )


def suite(executed=1, failed=0, skipped=0, ids=("case",)):
    return VerifySuite(
        id="suite", executed=executed, passed=executed - failed, failed=failed, skipped=skipped, test_ids=ids
    )


def record(v, artifact="final", task=None):
    return VerifyRecord(artifact_id=artifact, verify=v, task_key=task)


def matrix(c, v, tasks=(), receipts=()):
    return build_matrix(
        plan(), Acceptance(criteria=(c,)), head_sha=HEAD, final=record(v), tasks=tasks, receipts=receipts
    )


@pytest.mark.parametrize(
    ("v", "expected"),
    [
        (verify(suite=suite()), "pass"),
        (verify(), "unverified"),
        (verify(suite=suite(ids=("other",))), "unverified"),
        (verify(suite=suite(executed=0, skipped=1)), "unverified"),
        (verify(suite=suite(failed=1)), "fail"),
        (verify(suite=suite(), head=OLD), "unverified"),
        (verify(suite=suite(), scope="task"), "unverified"),
    ],
)
def test_test_evidence(v, expected):
    assert matrix(criterion(), v)[0].result == expected


def test_task_evidence_order_and_duplicates():
    tasks = (
        record(verify(suite=suite(), scope="task"), "two", "TASK-2"),
        record(verify(scope="task"), "one", "TASK-1"),
    )
    result = matrix(criterion(), verify(), tasks)
    assert result[0].result == "unverified"
    assert result[0].artifact_ids == ("final", "one", "two")
    assert result == matrix(criterion(), verify(), tasks[::-1])
    with pytest.raises(ValueError):
        matrix(criterion(), verify(), tasks + (tasks[0],))


def receipt(**changes):
    data = dict(
        criterion_id="c",
        artifact_id="receipt",
        check_revision=1,
        head_sha=HEAD,
        actor=None,
        value=Decimal("1"),
        unit="ms",
        sample="sample",
        environment="env",
    )
    data.update(changes)
    return Receipt.model_validate(data)


@pytest.mark.parametrize(
    ("r", "expected"),
    [
        (receipt(), "pass"),
        (receipt(value=Decimal("1.0000000000000001")), "fail"),
        (receipt(unit="s"), "unverified"),
        (receipt(sample="other"), "unverified"),
        (receipt(environment="other"), "unverified"),
        (receipt(check_revision=2), "unverified"),
        (receipt(head_sha=OLD), "unverified"),
    ],
)
def test_metric(r, expected):
    assert matrix(criterion("metric"), verify(), receipts=(r,))[0].result == expected


def test_manual_and_missing():
    c = criterion("manual")
    assert matrix(c, verify())[0].result == "unverified"
    for r in (
        receipt(actor="bob"),
        receipt(actor="alice", head_sha=OLD),
        receipt(actor="alice", check_revision=2),
    ):
        assert matrix(c, verify(), receipts=(r,))[0].result == "unverified"
    assert matrix(c, verify(), receipts=(receipt(actor="alice"),))[0].result == "pass"
    optional = criterion("manual", id="optional", required=False)
    acceptance = Acceptance(criteria=(c, optional))
    rows = build_matrix(plan(), acceptance, head_sha=HEAD, final=record(verify()), tasks=())
    assert missing(rows, acceptance) == ("c",)
    assert rows[1].task_keys == ()


def test_dropped_suites():
    base = verify(suite=suite(executed=2))
    assert dropped(None, verify()) == ()
    assert dropped(base, verify()) == ("suite",)
    assert dropped(base, verify(suite=suite())) == ("suite",)
    assert dropped(base, verify(suite=suite(executed=2))) == ()


def test_metric_equal_threshold_and_receipt_order():
    c = criterion(
        "metric",
        metric=dict(
            unit="ms",
            comparator="==",
            threshold=1.0,
            measurement_scope="request",
            sample="sample",
            environment="env",
        ),
    )
    assert matrix(c, verify())[0].result == "unverified"
    a = receipt(artifact_id="a")
    b = receipt(artifact_id="b", value=Decimal("2"))
    first = matrix(c, verify(), receipts=(b, a))
    assert first[0].result == "fail"
    assert first[0].artifact_ids == ("final", "b")
    assert first == matrix(c, verify(), receipts=(a, b))


def test_other_skipped_cases_do_not_hide_a_case_that_ran():
    assert matrix(criterion(), verify(suite=suite(skipped=1)))[0].result == "pass"


def test_duplicate_receipt_ids_rejected():
    with pytest.raises(ValueError):
        matrix(criterion("metric"), verify(), receipts=(receipt(), receipt(value=Decimal("2"))))
