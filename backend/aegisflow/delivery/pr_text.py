"""Dựng tiêu đề và nội dung PR nháp, không có I/O."""

import re
import unicodedata

from aegisflow.api.secret_filter import find_secrets
from aegisflow.contracts.artifacts import Acceptance, Evidence, Security, Verify
from aegisflow.contracts.base import Contract


class PullText(Contract):
    title: str
    body: str


_RESULTS = {"pass": "Đạt", "fail": "Không đạt", "unverified": "Chưa chứng minh"}
_SEVERITIES = ("critical", "high", "medium", "low", "info")
_FINAL_LINE = "Yêu cầu này do YuCrew thực hiện. Đây là bản nháp và không tự động merge."
_SUITES = 50


def _plain(value: str) -> str:
    """Bỏ ký tự điều khiển và giữ dữ liệu trên một dòng."""
    return "".join(
        " " if char in "\r\n" else char
        for char in value
        if unicodedata.category(char) not in {"Cc", "Cf", "Cs"}
    )


def _safe(value: str) -> str:
    value = _plain(value)
    return "[đã che]" if find_secrets(value.encode()) else value


def _code(value: str, limit: int = 1000) -> str:
    """Bọc dữ liệu để Markdown không diễn giải nó."""
    # Trong code của ô bảng, thực thể HTML hiện nguyên chữ và `\\|` vẫn tách ô, nên đổi hẳn ký tự.
    value = _safe(value).replace("|", "¦").strip() or "(trống)"
    if len(value) > limit:
        value = value[: limit - 1] + "…"
    longest = 0
    current = 0
    for char in value:
        if char == "`":
            current += 1
            longest = max(longest, current)
        else:
            current = 0
    fence = "`" * (longest + 1)
    if value.startswith("`") or value.endswith("`"):
        value = f" {value} "
    return f"{fence}{value}{fence}"


def _title(request_key: str, title: str) -> str:
    value = _plain(f"{request_key}: {title}")
    if find_secrets(value.encode()):
        value = "[đã che]"
    # Tiêu đề không có định dạng code và có thể thành commit message khi squash.
    value = re.sub(r"@(?=\w)", "＠", value)
    value = re.sub(r"#(?=\d)", "＃", value)
    value = re.sub(r"(?i)\b(GH)-(?=\d)", "\\1\u2011", value).replace("://", "：//")
    if len(value) <= 120:
        return value
    prefix = value[:119].rstrip()
    cut = prefix.rfind(" ")
    return f"{prefix[:cut] if cut > 0 else prefix}…"


def _criterion_rows(acceptance: Acceptance, evidence: Evidence) -> list[str]:
    results = {item.id: item.result for item in evidence.criteria}
    rows = []
    for item in acceptance.criteria:
        test = "Không có"
        if item.test is not None:
            test = f"{item.test.suite}: {item.test.test_id}"
        rows.append(
            f"| {_code(item.id)} | {_code(item.text)} | "
            f"{_RESULTS[results.get(item.id, 'unverified')]} | {_code(test)} |"
        )
    return rows


def _suite_lines(verify: Verify) -> list[str]:
    lines = [
        f"- {_code(suite.id, 200)}: {suite.executed} chạy, {suite.passed} đạt, "
        f"{suite.failed} không đạt, {suite.skipped} bỏ qua"
        for suite in verify.suites[:_SUITES]
    ]
    if len(verify.suites) > _SUITES:
        lines.append(f"- … và {len(verify.suites) - _SUITES} bộ khác")
    return lines or ["- Chưa có số liệu"]


def _security_lines(security: Security) -> list[str]:
    counts = {severity: 0 for severity in _SEVERITIES}
    for finding in security.findings:
        counts[finding.severity] += 1
    return [f"- {severity}: {counts[severity]}" for severity in _SEVERITIES]


def _around(title: str, verify: Verify, security: Security, base_sha: str, head_sha: str) -> tuple[str, str]:
    """Phần trước và sau các hàng tiêu chí."""
    suites = "\n".join(_suite_lines(verify))
    findings = "\n".join(_security_lines(security))
    return (
        f"## Yêu cầu\n\n{_code(title)}\n\n"
        "## Tiêu chí\n\n"
        "| ID | Nội dung | Kết quả | Kiểm tra |\n| --- | --- | --- | --- |\n",
        f"\n\n## Bộ kiểm tra\n\n{suites}\n\n"
        f"## Quét bảo mật\n\n{findings}\n\n"
        f"## SHA\n\n- Base: {_code(base_sha)}\n- Head: {_code(head_sha)}\n\n"
        f"{_FINAL_LINE}",
    )


def _redact_finished(text: str) -> str:
    """Quét lần cuối; dòng chứa secret được thay toàn bộ."""
    if not find_secrets(text.encode()):
        return text
    lines = ["[đã che]" if find_secrets(line.encode()) else line for line in text.splitlines()]
    result = "\n".join(lines)
    return result if not find_secrets(result.encode()) else "[đã che]"


def pull_text(
    *,
    request_key: str,
    title: str,
    acceptance: Acceptance,
    evidence: Evidence,
    verify: Verify,
    security: Security,
    head_sha: str,
    base_sha: str,
) -> PullText:
    """Tạo nội dung PR nháp ổn định từ bằng chứng đã đóng dấu."""
    pull_title = _title(request_key, title)
    rows = _criterion_rows(acceptance, evidence)
    before, after = _around(title, verify, security, base_sha, head_sha)

    def render(criteria: list[str]) -> str:
        return _redact_finished(before + "\n".join(criteria) + after)

    body = render(rows)
    if len(body) > 60_000:
        for count in range(len(rows) - 1, -1, -1):
            omitted = len(rows) - count
            marker = f"| … và {omitted} tiêu chí khác | | | |"
            candidate = render([*rows[:count], marker])
            if len(candidate) <= 60_000:
                body = candidate
                break
    return PullText(title=pull_title, body=body)
