"""Đọc báo cáo JUnit không giữ nội dung lỗi."""

import math
import re
from typing import Literal, Never
from xml.parsers import expat

from aegisflow.contracts.artifacts import VerifySuite
from aegisflow.contracts.base import Contract
from aegisflow.quality.errors import ReportRejected

Status = Literal["passed", "failed", "skipped"]
_NODE_ASSERTION = re.compile(r"^\s*code: 'ERR_ASSERTION',?\s*$", re.MULTILINE)
_WORST: tuple[Status, ...] = ("passed", "skipped", "failed")


class CaseResult(Contract):
    id: str
    status: Status
    duration: float | None
    message: str | None
    assertion: bool = False


class SuiteResult(Contract):
    suite: str
    cases: tuple[CaseResult, ...]

    @property
    def passed(self) -> int:
        return sum(case.status == "passed" for case in self.cases)

    @property
    def failed(self) -> int:
        return sum(case.status == "failed" for case in self.cases)

    @property
    def skipped(self) -> int:
        return sum(case.status == "skipped" for case in self.cases)

    @property
    def executed(self) -> int:
        return self.passed + self.failed

    def to_verify(self) -> VerifySuite:
        return VerifySuite(
            id=self.suite,
            executed=self.executed,
            passed=self.passed,
            failed=self.failed,
            skipped=self.skipped,
            # Chỉ ca đã chạy: ca bị bỏ qua không chứng minh được gì.
            test_ids=tuple(case.id for case in self.cases if case.status != "skipped"),
        )


def read_junit(data: bytes, suite: str) -> SuiteResult:
    if len(data) > 20 * 1024 * 1024:
        raise ReportRejected("too_large")
    if not data:
        raise ReportRejected("no_report")
    parser = expat.ParserCreate()
    cases: dict[str, CaseResult] = {}
    seen = 0
    stack: list[tuple[str, dict[str, str], list[int]]] = []
    current: dict[str, str] | None = None
    status: Status = "passed"
    message: str | None = None
    failure_seen = False
    all_assertions = True
    element_text = ""
    element_tag: str | None = None
    root_seen = False

    def append_text(text: str) -> None:
        nonlocal element_text
        if element_tag is not None and len(element_text) < 64 * 1024:
            element_text += text[: 64 * 1024 - len(element_text)]

    def reject_dtd(*_args: object) -> Never:
        raise ReportRejected("doctype")

    def add_case(
        case_id: str, state: Status, duration: float | None, code: str | None, assertion: bool = False
    ) -> None:
        nonlocal seen
        seen += 1
        if seen > 100_000:
            raise ReportRejected("too_many_cases")
        # pytest ghi lại ca khi teardown lỗi, vitest và node cho phép trùng tên: giữ kết quả xấu nhất.
        old = cases.get(case_id)
        if old is None or _WORST.index(state) > _WORST.index(old.status):
            cases[case_id] = CaseResult(
                id=case_id, status=state, duration=duration, message=code, assertion=assertion
            )
        elif old.status == state == "failed":
            cases[case_id] = old.model_copy(update={"assertion": old.assertion and assertion})
        for tag, _, counts in stack:
            if tag in ("testsuite", "testsuites"):
                counts[0] += 1
                counts[1 if state == "failed" else 2 if state == "skipped" else 3] += 1

    def start(tag: str, attrs: dict[str, str]) -> None:
        nonlocal current, status, message, root_seen, failure_seen, all_assertions, element_text, element_tag
        if len(stack) >= 64:
            raise ReportRejected("too_deep")
        if not stack:
            if root_seen or tag not in ("testsuite", "testsuites"):
                raise ReportRejected("malformed")
            root_seen = True
        stack.append((tag, attrs, [0, 0, 0, 0, 0]))
        if tag == "testcase":
            if current is not None or "name" not in attrs or "classname" not in attrs:
                raise ReportRejected("malformed")
            current = attrs
            status = "passed"
            message = None
            failure_seen = False
            all_assertions = True
        elif tag in ("failure", "error", "skipped"):
            if current is not None:
                if tag != "skipped" or status != "failed":
                    status = "skipped" if tag == "skipped" else "failed"
                    message = tag
                if tag != "skipped":
                    failure_seen = True
                    if suite == "pytest":
                        assertion = attrs.get("message", "").startswith(("AssertionError", "assert "))
                    elif suite == "vitest":
                        assertion = (attrs.get("type", "") or attrs.get("message", "")).startswith(
                            "AssertionError"
                        )
                    else:
                        assertion = True
                    all_assertions = all_assertions and assertion
                    element_tag = tag
                    element_text = ""
                if tag == "error":
                    for parent, _, counts in stack:
                        if parent in ("testsuite", "testsuites"):
                            counts[4] += 1
            elif tag == "error" and len(stack) >= 2 and stack[-2][0] == "testsuite":
                name = stack[-2][1].get("name")
                if not name:
                    raise ReportRejected("malformed")
                add_case(f"{suite}::{name}", "failed", None, "error")
                for parent, _, counts in stack:
                    if parent in ("testsuite", "testsuites"):
                        counts[4] += 1

    def end(tag: str) -> None:
        nonlocal current, element_text, element_tag, all_assertions
        _, attrs, counts = stack[-1]
        if tag == element_tag:
            # Dòng riêng do node in ra, không phải chữ nằm trong thông báo lỗi.
            if suite not in ("pytest", "vitest"):
                all_assertions = all_assertions and bool(_NODE_ASSERTION.search(element_text))
            element_tag = None
            element_text = ""
        if tag == "testcase" and current is not None:
            try:
                duration = float(current["time"]) if "time" in current else None
                if duration is not None and (not math.isfinite(duration) or duration < 0):
                    raise ValueError
            except ValueError:
                raise ReportRejected("malformed") from None
            path = [current["classname"], current["name"]]
            if current["classname"] == "test":  # node --test: tên nhóm chỉ nằm ở testsuite
                path[1:1] = [a.get("name", "") for name, a, _ in stack if name == "testsuite"]
            add_case("::".join(path), status, duration, message, failure_seen and all_assertions)
            current = None
        if tag in ("testsuite", "testsuites"):
            expected = {
                "tests": counts[0],
                "failures": counts[1] - counts[4],
                "errors": counts[4],
                "skipped": counts[2],
            }
            for key, actual in expected.items():
                if key in attrs:
                    try:
                        value = int(attrs[key])
                        if value < 0:
                            raise ValueError
                    except ValueError:
                        raise ReportRejected("malformed") from None
                    if value != actual:
                        raise ReportRejected("count_mismatch")
        stack.pop()

    parser.StartElementHandler = start
    parser.EndElementHandler = end
    parser.CharacterDataHandler = append_text
    parser.StartDoctypeDeclHandler = reject_dtd
    parser.EntityDeclHandler = reject_dtd
    parser.ExternalEntityRefHandler = reject_dtd
    try:
        for offset in range(0, len(data), 65536):
            parser.Parse(data[offset : offset + 65536], False)
        parser.Parse(b"", True)
    except expat.ExpatError:
        raise ReportRejected("malformed") from None
    return SuiteResult(suite=suite, cases=tuple(cases.values()))
