"""Dựng ma trận bằng chứng tiêu chí."""

from decimal import Decimal
from typing import Literal

from aegisflow.contracts.artifacts import Acceptance, Criterion, CriterionEvidence, Plan, Verify
from aegisflow.contracts.base import Contract
from aegisflow.contracts.entities import Scope


class VerifyRecord(Contract):
    artifact_id: str
    verify: Verify
    task_key: str | None = None


class Receipt(Contract):
    criterion_id: str
    artifact_id: str
    check_revision: int
    head_sha: str
    actor: str | None = None
    value: Decimal | None = None
    unit: str | None = None
    sample: str | None = None
    environment: str | None = None


def _test_result(
    criterion: Criterion, verify: Verify, head_sha: str
) -> Literal["pass", "fail", "unverified"]:
    check = criterion.test
    if check is None or verify.scope != Scope.REQUEST or verify.head_sha != head_sha:
        return "unverified"
    suite = next((s for s in verify.suites if s.id == check.suite), None)
    if suite is None or suite.executed == 0 or check.test_id not in suite.test_ids:
        return "unverified"
    if suite.failed:
        return "fail"
    return "pass"


def _receipt_result(
    criterion: Criterion, receipt: Receipt, head_sha: str
) -> Literal["pass", "fail", "unverified"]:
    if receipt.check_revision != criterion.check_revision or receipt.head_sha != head_sha:
        return "unverified"
    if criterion.manual is not None:
        return "pass" if receipt.actor == criterion.manual.authorized_actor else "unverified"
    check = criterion.metric
    if (
        check is None
        or receipt.value is None
        or (receipt.unit, receipt.sample, receipt.environment)
        != (check.unit, check.sample, check.environment)
    ):
        return "unverified"
    threshold = Decimal(str(check.threshold))
    value = receipt.value
    comparisons = {
        "<": value < threshold,
        "<=": value <= threshold,
        "==": value == threshold,
        "!=": value != threshold,
        ">=": value >= threshold,
        ">": value > threshold,
    }
    return "pass" if comparisons[check.comparator] else "fail"


def build_matrix(
    plan: Plan,
    acceptance: Acceptance,
    *,
    head_sha: str,
    final: VerifyRecord,
    tasks: tuple[VerifyRecord, ...],
    receipts: tuple[Receipt, ...] = (),
) -> tuple[CriterionEvidence, ...]:
    if len({receipt.artifact_id for receipt in receipts}) != len(receipts):
        raise ValueError("duplicate receipt artifact")
    by_task: dict[str, VerifyRecord] = {}
    for record in tasks:
        if record.task_key is None or record.task_key in by_task:
            raise ValueError("invalid task verify records")
        by_task[record.task_key] = record
    rows = []
    for criterion in acceptance.criteria:
        keys = tuple(task.key for task in plan.tasks if criterion.id in task.criteria)
        artifacts = [final.artifact_id, *(by_task[key].artifact_id for key in keys if key in by_task)]
        result: Literal["pass", "fail", "unverified"]
        if criterion.test is not None:
            result = _test_result(criterion, final.verify, head_sha)
        else:
            relevant = sorted(
                (r for r in receipts if r.criterion_id == criterion.id), key=lambda r: r.artifact_id
            )
            checked: list[tuple[Receipt, Literal["pass", "fail", "unverified"]]] = [
                (r, _receipt_result(criterion, r, head_sha)) for r in relevant
            ]
            chosen: tuple[Receipt, Literal["pass", "fail", "unverified"]] | None = None
            # Hai số đo trái nhau trên cùng commit: bản không đạt quyết định.
            for wanted in ("fail", "pass"):
                chosen = next((item for item in checked if item[1] == wanted), None)
                if chosen is not None:
                    break
            if chosen is None:
                result = "unverified"
            else:
                artifacts.append(chosen[0].artifact_id)
                result = chosen[1]
        rows.append(
            CriterionEvidence(id=criterion.id, task_keys=keys, artifact_ids=tuple(artifacts), result=result)
        )
    return tuple(rows)


def missing(matrix: tuple[CriterionEvidence, ...], acceptance: Acceptance) -> tuple[str, ...]:
    results = {row.id: row.result for row in matrix}
    return tuple(c.id for c in acceptance.criteria if c.required and results.get(c.id) != "pass")


def tests_dropped(base: Verify | None, final: Verify) -> tuple[str, ...]:
    if base is None:
        return ()
    counts = {suite.id: suite.executed for suite in final.suites}
    return tuple(
        sorted(
            suite.id for suite in base.suites if suite.id not in counts or counts[suite.id] < suite.executed
        )
    )
