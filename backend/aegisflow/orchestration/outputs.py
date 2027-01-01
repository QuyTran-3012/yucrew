"""Stage nào giao file gì, và đầu vào nào đã sẵn sàng. Suy từ registry, không nêu tên stage."""

from collections.abc import Mapping, Set
from typing import Any

from aegisflow.contracts.artifacts import ARTIFACT_KINDS
from aegisflow.contracts.entities import ErrorKind
from aegisflow.orchestration.registry import Registry, RequestFlags, StageDef, workflow_outputs
from aegisflow.quality.seal import Reason

# Spec 5.1: sau review worker mới thêm ID báo cáo rồi khóa evidence. Adapter không bao giờ viết file này.
SEALED = "evidence"
_SEALED_AFTER = "review"


def file_name(kind: str) -> str:
    """Tên file trong thư mục đầu ra của một lượt."""
    return f"{kind}.json" if kind in ARTIFACT_KINDS else kind


def adapter_outputs(stage: StageDef, workflow: str, design_choice: str | None = None) -> frozenset[str]:
    """Các file adapter phải viết, đúng bằng tập này."""
    return frozenset(
        output.name
        for output in workflow_outputs(stage, workflow)
        if output.classification != "system_ref"
        and output.name != SEALED
        and (output.name != "intake_facts" or design_choice is not None)
    )


def accepted_outputs(stage: StageDef, workflow: str, design_choice: str | None = None) -> frozenset[str]:
    """Các artifact worker chốt cùng stage: file của adapter và evidence khi stage là review."""
    names = adapter_outputs(stage, workflow, design_choice)
    return names | {SEALED} if _SEALED_AFTER in names else names


def available_inputs(
    registry: Registry,
    workflow_name: str,
    flags: RequestFlags,
    kinds: Set[str],
    *,
    in_final: bool,
    design_approved: bool,
) -> frozenset[str]:
    """Tên đầu vào có sẵn, theo cùng luật registry dùng khi nạp workflow."""
    workflow = registry.workflows[workflow_name]
    names = set(kinds) | {
        source.name
        for source in workflow.request_sources
        if (source.origin != "approved_baseline" or flags.has_approved_baseline)
        and (source.when is None or registry.condition(source.when, workflow_name, flags))
    }
    if in_final and {"diff", "handoff", "verify"} <= names:
        names.add("candidate")
        if workflow.baseline_from_base and "repo_base" in names:
            names.add("baseline")
    if design_approved and "prototype" in names:
        names.add("baseline")
    if "verify" in names:  # bảng tiêu chí dựng từ verify, trước khi evidence được khóa
        names.add(SEALED)
    return frozenset(names)


def verdict(kinds_to_content: Mapping[str, Any]) -> ErrorKind | None:
    """Phân loại kết quả trong các báo cáo đã kiểm tra."""
    for kind, error in (
        ("verify", ErrorKind.TEST_FAIL),
        ("design_check", ErrorKind.DESIGN_CHECK_FAIL),
        ("browser_qa", ErrorKind.QA_FAIL),
    ):
        content = kinds_to_content.get(kind)
        if content is not None and content.get("passed") is False:
            return error
    review = kinds_to_content.get("review")
    if review is not None and (review.get("verdict") == "changes" or review.get("must_fix")):
        return ErrorKind.REVIEW_CHANGES
    security = kinds_to_content.get("security")
    if security is not None and (
        security.get("passed") is False
        or any(
            finding.get("status") == "open" and finding.get("severity") in ("high", "critical")
            for finding in security.get("findings", ())
        )
    ):
        return ErrorKind.SECURITY_BLOCKED
    return None


def evidence_error(reasons: tuple[Reason, ...]) -> ErrorKind:
    """Ưu tiên mã từ chối seal, độc lập thứ tự ma trận."""
    codes = {reason.code for reason in reasons}
    for code, kind in (
        ("stale_head", ErrorKind.STALE_REVISION),
        ("security_open", ErrorKind.SECURITY_BLOCKED),
        ("review_changes", ErrorKind.REVIEW_CHANGES),
        ("verify_failed", ErrorKind.TEST_FAIL),
        ("no_tests", ErrorKind.TEST_FAIL),
        ("suite_missing", ErrorKind.TEST_FAIL),
        ("tests_dropped", ErrorKind.TEST_FAIL),
        ("criteria_missing", ErrorKind.TEST_FAIL),
        ("review_invalid", ErrorKind.ARTIFACT_INVALID),
    ):
        if code in codes:
            return kind
    return ErrorKind.ARTIFACT_INVALID
