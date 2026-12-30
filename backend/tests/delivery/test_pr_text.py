import re

import pytest

from aegisflow.contracts.artifacts import (
    Acceptance,
    Criterion,
    CriterionEvidence,
    Evidence,
    Security,
    Verify,
)
from aegisflow.delivery.pr_text import PullText, pull_text

BASE = "a" * 40
HEAD = "b" * 40


def criterion(number: int, text: str = "Kiểm tra chức năng") -> Criterion:
    return Criterion.model_validate(
        {
            "id": f"AC-{number}",
            "text": text,
            "how_to_check": "test",
            "required": True,
            "expected": "Đạt",
            "producer": "verify",
            "scope": "request",
            "check_revision": 1,
            "evidence_source": "verify-artifact",
            "test": {"suite": "unit", "test_id": f"test_{number}"},
        }
    )


def inputs(criteria: tuple[Criterion, ...] = (criterion(1),)):
    acceptance = Acceptance(criteria=criteria)
    evidence = Evidence(
        base_sha=BASE,
        head_sha=HEAD,
        plan_digest="c" * 64,
        config_digest="d" * 64,
        task_checkpoints=(),
        criteria=tuple(
            CriterionEvidence(id=item.id, task_keys=(), artifact_ids=("verify",), result="pass")
            for item in criteria
        ),
        verify_id="verify",
        security_id="security",
        review_id="review",
        digest="e" * 64,
    )
    verify = Verify.model_validate(
        {
            "scope": "request",
            "snapshot_id": "snapshot",
            "head_sha": HEAD,
            "commands": [{"cmd": "pytest", "exit_code": 0, "duration_s": 1.0, "output_tail": "ok"}],
            "suites": [
                {
                    "id": "unit",
                    "executed": len(criteria),
                    "passed": len(criteria),
                    "failed": 0,
                    "skipped": 0,
                    "test_ids": tuple(item.test.test_id for item in criteria if item.test),
                }
            ],
            "passed": True,
        }
    )
    security = Security(findings=(), llm_notes="", passed=True)
    return acceptance, evidence, verify, security


def render(*, title="Thêm kiểm tra") -> PullText:
    acceptance, evidence, verify, security = inputs()
    return pull_text(
        request_key="REQ-071",
        title=title,
        acceptance=acceptance,
        evidence=evidence,
        verify=verify,
        security=security,
        head_sha=HEAD,
        base_sha=BASE,
    )


def test_title_is_one_line_bounded_and_cut_at_a_word():
    result = render(title="một tiêu đề rất dài " * 20)
    assert "\n" not in result.title
    assert len(result.title) <= 120
    assert result.title.endswith("…")


def test_body_has_required_sections_and_counts_without_sensitive_details():
    result = render()
    assert result.body.index("## Yêu cầu") < result.body.index("## Tiêu chí")
    assert result.body.index("## Tiêu chí") < result.body.index("## Bộ kiểm tra")
    assert result.body.index("## Bộ kiểm tra") < result.body.index("## Quét bảo mật")
    assert result.body.index("## Quét bảo mật") < result.body.index("## SHA")
    assert "Đạt" in result.body and "unit" in result.body
    assert "a" * 40 in result.body and "b" * 40 in result.body
    assert result.body.endswith("YuCrew thực hiện. Đây là bản nháp và không tự động merge.")


def test_adversarial_text_is_plain_and_cannot_break_markdown_or_trigger_github():
    hostile = (
        "@name @org/team #12 GH-12 owner/repo#12 fixes #12 "
        "https://github.com/a/b/issues/12 <b>x</b><!-- c --> |\n ![x](https://x/y)"
    )
    result = render(title=hostile)
    assert hostile not in result.body
    assert "@name" in result.body and "https://github.com" in result.body
    assert "<!--" in result.body and "![x]" in result.body
    assert len(result.body.splitlines()) == len(render().body.splitlines())
    assert not re.search(r"@\w|#\d|GH-\d|://", result.title)


def outside_code(line: str) -> str:
    return re.sub(r"(`+)(?!`).*?(?<!`)\1(?!`)", "", line)


@pytest.mark.parametrize(
    "text",
    [
        "a|b",
        "a\\|b",
        "`a|b",
        "``|``",
        "a\nb",
        "a\u202eb",
        "@name fixes #12",
        "<b>x</b>",
        "__CRITERIA__",
        "\u200b",
    ],
)
def test_untrusted_text_never_leaves_its_cell(text):
    acceptance, evidence, verify, security = inputs((criterion(1, text), criterion(2)))
    body = pull_text(
        request_key="REQ-071",
        title=text,
        acceptance=acceptance,
        evidence=evidence,
        verify=verify,
        security=security,
        head_sha=HEAD,
        base_sha=BASE,
    ).body
    rows = [line for line in body.splitlines() if line.startswith("|")]
    assert len(rows) == 4
    assert all(row.count("|") == 5 for row in rows)
    rest = "\n".join(outside_code(line) for line in body.splitlines())
    assert not re.search(r"@|<|#\d|`", rest)
    assert "\u202e" not in body


def test_secrets_are_redacted_and_redaction_is_checked_again():
    secret = "sk-" + "x" * 24
    result = render(title=f"token={secret}")
    assert secret not in result.title + result.body
    assert "[đã che]" in result.title + result.body


def test_three_hundred_criteria_are_truncated_by_complete_rows():
    acceptance, evidence, verify, security = inputs(tuple(criterion(i, "x" * 500) for i in range(300)))
    result = pull_text(
        request_key="REQ-071",
        title="Tiêu đề",
        acceptance=acceptance,
        evidence=evidence,
        verify=verify,
        security=security,
        head_sha=HEAD,
        base_sha=BASE,
    )
    assert len(result.body) <= 60_000
    assert "… và" in result.body
    assert result.body.endswith("YuCrew thực hiện. Đây là bản nháp và không tự động merge.")
