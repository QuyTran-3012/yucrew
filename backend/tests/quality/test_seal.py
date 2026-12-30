import pytest

from aegisflow.contracts.artifacts import (
    Acceptance,
    Criterion,
    MustFix,
    Plan,
    PlanTask,
    Review,
    Security,
    SecurityFinding,
    Verify,
    VerifyCommand,
    VerifySuite,
)
from aegisflow.contracts.artifacts import TestCheck as CriterionTestCheck
from aegisflow.contracts.entities import Scope
from aegisflow.quality.criteria import VerifyRecord
from aegisflow.quality.seal import SealInput, decide, to_evidence_criteria


def sample():
    suite = VerifySuite(id="suite", executed=2, passed=2, failed=0, skipped=0, test_ids=("case",))
    command = VerifyCommand(cmd="test", exit_code=0, duration_s=1, output_tail="")
    verify = Verify(
        scope=Scope.REQUEST,
        snapshot_id="snapshot",
        head_sha="a" * 40,
        commands=(command,),
        suites=(suite,),
        passed=True,
    )
    task = PlanTask(
        key="TASK-1",
        title="Task",
        goal="Goal",
        depends_on=(),
        allowed_files=("src/**",),
        criteria=("criterion",),
        tests=(),
        touches_ui=False,
        touches_backend=True,
        risk="low",
        skills=(),
    )
    plan = Plan(
        version=1,
        digest="c" * 64,
        base_sha="b" * 40,
        workflow="workflow",
        acceptance_digest="d" * 64,
        config_digest="e" * 64,
        tasks=(task,),
        required_suites=("suite",),
        missing_skills=(),
    )
    criterion = Criterion(
        id="criterion",
        text="Criterion",
        expected="Pass",
        scope=Scope.REQUEST,
        check_revision=1,
        evidence_source="verify",
        required=True,
        how_to_check="test",
        producer="producer",
        test=CriterionTestCheck(suite="suite", test_id="case"),
    )
    return SealInput(
        plan=plan,
        plan_digest="c" * 64,
        acceptance=Acceptance(criteria=(criterion,)),
        base_sha="b" * 40,
        head_sha="a" * 40,
        verify=VerifyRecord(artifact_id="verify", verify=verify),
        task_verifies=(),
        base_verify=None,
        security=Security(findings=(), llm_notes="", passed=True),
        security_head_sha="a" * 40,
        review=Review(verdict="approve", must_fix=(), follow_up=()),
        review_head_sha="a" * 40,
        receipts=(),
    )


def mutate(data, kind):
    verify = data.verify.verify
    suite = verify.suites[0]
    if kind in ("verify", "security", "review", "plan", "plan_digest"):
        if kind == "verify":
            return data.model_copy(
                update={
                    "verify": data.verify.model_copy(
                        update={"verify": verify.model_copy(update={"head_sha": "d" * 40})}
                    )
                }
            )
        if kind == "plan_digest":
            return data.model_copy(update={"plan_digest": "f" * 64})
        if kind == "plan":
            return data.model_copy(update={"plan": data.plan.model_copy(update={"base_sha": "d" * 40})})
        return data.model_copy(update={kind + "_head_sha": "d" * 40})
    if kind == "verify_failed":
        verify = verify.model_copy(update={"passed": False})
    elif kind == "suite_failed":
        verify = verify.model_copy(
            update={"passed": False, "suites": (suite.model_copy(update={"passed": 1, "failed": 1}),)}
        )
    elif kind == "no_tests":
        verify = verify.model_copy(
            update={"passed": False, "suites": (suite.model_copy(update={"executed": 0, "passed": 0}),)}
        )
    elif kind == "suite_missing":
        return data.model_copy(
            update={"plan": data.plan.model_copy(update={"required_suites": ("suite", "missing")})}
        )
    elif kind == "tests_dropped":
        return data.model_copy(
            update={
                "base_verify": verify.model_copy(
                    update={"suites": (suite.model_copy(update={"executed": 3, "passed": 3}),)}
                )
            }
        )
    elif kind == "criteria_missing":
        return data.model_copy(
            update={
                "acceptance": Acceptance(
                    criteria=(
                        data.acceptance.criteria[0].model_copy(
                            update={"test": CriterionTestCheck(suite="suite", test_id="absent")}
                        ),
                    )
                )
            }
        )
    elif kind == "security_open":
        finding = SecurityFinding(
            tool="scanner", rule="rule", file="src/a.py", line=1, severity="high", status="open"
        )
        return data.model_copy(update={"security": Security(findings=(finding,), llm_notes="", passed=False)})
    elif kind == "security_failed":
        return data.model_copy(update={"security": Security(findings=(), llm_notes="", passed=False)})
    elif kind in ("review_changes", "review_invalid"):
        item = MustFix(
            task_key="TASK-1",
            file="src/a.py" if kind == "review_changes" else "elsewhere.py",
            problem="private problem",
            fix="private fix",
        )
        return data.model_copy(update={"review": Review(verdict="changes", must_fix=(item,), follow_up=())})
    return data.model_copy(update={"verify": data.verify.model_copy(update={"verify": verify})})


def test_passing_and_evidence():
    decision = decide(sample())
    assert decision.allowed and decision.reasons == ()
    assert to_evidence_criteria(decision) == decision.matrix


def test_plan_base_can_be_carried_but_digest_must_match():
    data = sample().model_copy(update={"plan_bases": ("d" * 40,)})
    data = data.model_copy(update={"plan": data.plan.model_copy(update={"base_sha": "d" * 40})})
    assert decide(data).allowed
    assert "stale_head" in tuple(
        reason.code for reason in decide(data.model_copy(update={"plan_digest": "f" * 64})).reasons
    )


@pytest.mark.parametrize(
    ("change", "expected"),
    [
        ("verify", ("stale_head", "criteria_missing")),
        ("security", ("stale_head",)),
        ("review", ("stale_head",)),
        ("plan", ("stale_head",)),
        ("plan_digest", ("stale_head",)),
        ("verify_failed", ("verify_failed",)),
        ("suite_failed", ("verify_failed", "criteria_missing")),
        ("no_tests", ("verify_failed", "no_tests", "criteria_missing")),
        ("suite_missing", ("suite_missing",)),
        ("tests_dropped", ("tests_dropped",)),
        ("criteria_missing", ("criteria_missing",)),
        ("security_open", ("security_open",)),
        ("security_failed", ("security_open",)),
        ("review_changes", ("review_changes",)),
        ("review_invalid", ("review_changes", "review_invalid")),
    ],
)
def test_each_reason(change, expected):
    decision = decide(mutate(sample(), change))
    assert tuple(reason.code for reason in decision.reasons) == expected
    assert not decision.allowed
    with pytest.raises(ValueError):
        to_evidence_criteria(decision)
    assert all("private" not in item for reason in decision.reasons for item in reason.items)


def test_reason_items_and_order():
    data = sample()
    for change in ("review_invalid", "security_open", "tests_dropped", "suite_missing", "security"):
        data = mutate(data, change)
    decision = decide(data)
    assert tuple((r.code, r.items) for r in decision.reasons) == (
        ("stale_head", ("security",)),
        ("suite_missing", ("missing",)),
        ("tests_dropped", ("suite",)),
        ("security_open", ("scanner:rule:src/a.py:1",)),
        ("review_changes", ()),
        ("review_invalid", ("outside_task",)),
    )


def test_shuffled_inputs_have_same_decision():
    data = sample()
    suite = data.verify.verify.suites[0]
    second = suite.model_copy(update={"id": "other"})
    verify = data.verify.verify.model_copy(update={"suites": (suite, second)})
    plan = data.plan.model_copy(update={"required_suites": ("suite", "other")})
    first = SecurityFinding(tool="scanner", rule="a", file="src/a.py", line=1, severity="high", status="open")
    second_finding = first.model_copy(update={"rule": "b"})
    data = data.model_copy(
        update={
            "verify": data.verify.model_copy(update={"verify": verify}),
            "plan": plan,
            "security": Security(findings=(first, second_finding), llm_notes="", passed=False),
        }
    )
    shuffled = data.model_copy(
        update={
            "verify": data.verify.model_copy(
                update={"verify": verify.model_copy(update={"suites": tuple(reversed(verify.suites))})}
            ),
            "plan": plan.model_copy(update={"required_suites": tuple(reversed(plan.required_suites))}),
            "security": data.security.model_copy(
                update={"findings": tuple(reversed(data.security.findings))}
            ),
        }
    )
    assert decide(data) == decide(shuffled)


@pytest.mark.parametrize("name", ("verify", "security", "review", "plan"))
def test_stale_item_names(name):
    assert decide(mutate(sample(), name)).reasons[0].items == (name,)


def test_failed_suite_and_zero_case_items():
    assert decide(mutate(sample(), "suite_failed")).reasons[0].items == ("suite",)
    assert next(r for r in decide(mutate(sample(), "no_tests")).reasons if r.code == "no_tests").items == (
        "suite",
    )
