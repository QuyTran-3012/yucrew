"""Quyết định khóa bằng chứng từ kết quả kiểm tra."""

from aegisflow.contracts.artifacts import Acceptance, CriterionEvidence, Plan, Review, Security, Verify
from aegisflow.contracts.base import Contract
from aegisflow.quality.criteria import Receipt, VerifyRecord, build_matrix, missing, tests_dropped
from aegisflow.quality.review import check_review


class SealInput(Contract):
    plan: Plan
    plan_digest: str
    acceptance: Acceptance
    base_sha: str
    plan_bases: tuple[str, ...] = ()
    head_sha: str
    verify: VerifyRecord
    task_verifies: tuple[VerifyRecord, ...]
    base_verify: Verify | None
    security: Security
    security_head_sha: str
    review: Review
    review_head_sha: str
    receipts: tuple[Receipt, ...]


class Reason(Contract):
    code: str
    items: tuple[str, ...]


class EvidenceDecision(Contract):
    matrix: tuple[CriterionEvidence, ...]
    reasons: tuple[Reason, ...]

    @property
    def allowed(self) -> bool:
        return not self.reasons


def decide(data: SealInput) -> EvidenceDecision:
    verify = data.verify.verify
    matrix = build_matrix(
        data.plan,
        data.acceptance,
        head_sha=data.head_sha,
        final=data.verify,
        tasks=data.task_verifies,
        receipts=data.receipts,
    )
    reasons: list[Reason] = []

    def add(code: str, items: tuple[str, ...], *, failed: bool = False) -> None:
        if items or failed:
            reasons.append(Reason(code=code, items=tuple(sorted(set(items)))))

    stale = tuple(
        name
        for name, actual, expected in (
            ("verify", verify.head_sha, data.head_sha),
            ("security", data.security_head_sha, data.head_sha),
            ("review", data.review_head_sha, data.head_sha),
            (
                "plan",
                (data.plan.base_sha, data.plan.digest),
                (data.base_sha, data.plan_digest),
            ),
        )
        if actual != expected
    )
    if data.plan.base_sha in data.plan_bases and data.plan.digest == data.plan_digest:
        stale = tuple(item for item in stale if item != "plan")
    add("stale_head", stale)
    broken = tuple(s.id for s in verify.suites if s.failed) + tuple(
        f"library:{c.id}" for c in verify.library if c.mode == "blocking" and c.state == "failed"
    )
    add("verify_failed", broken, failed=not verify.passed)
    required = {s for s in data.plan.required_suites if not s.startswith("library:")}
    add("no_tests", tuple(s.id for s in verify.suites if s.id in required and s.executed == 0))
    add("suite_missing", tuple(required - {s.id for s in verify.suites}))
    add("tests_dropped", tests_dropped(data.base_verify, verify))
    add("criteria_missing", missing(matrix, data.acceptance))
    findings = tuple(
        f"{f.tool}:{f.rule}:{f.file}:{f.line}"
        for f in data.security.findings
        if f.status == "open" and f.severity in ("high", "critical")
    )
    add("security_open", findings, failed=not data.security.passed)
    add("review_changes", (), failed=data.review.verdict != "approve" or bool(data.review.must_fix))
    add("review_invalid", check_review(data.review, data.plan))
    return EvidenceDecision(matrix=matrix, reasons=tuple(reasons))


def to_evidence_criteria(decision: EvidenceDecision) -> tuple[CriterionEvidence, ...]:
    if not decision.allowed:
        raise ValueError("evidence_not_allowed")
    return decision.matrix
