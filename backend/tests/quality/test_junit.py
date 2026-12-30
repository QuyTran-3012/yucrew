import time

import pytest

from aegisflow.quality.errors import ReportRejected
from aegisflow.quality.junit import read_junit


@pytest.mark.parametrize(
    ("xml", "ids", "counts"),
    [
        (
            b"<testsuites>"
            b'<testsuite name="pytest" errors="1" failures="1" skipped="1" tests="4" time="0.12">'
            b'<testcase classname="test_app" name="test_ok" time="0.01"/>'
            b'<testcase classname="test_app" name="test_fail" time="0.02">'
            b'<failure message="private">private</failure>'
            b"</testcase>"
            b'<testcase classname="test_app" name="test_skip" time="0.00">'
            b"<skipped/>"
            b"</testcase>"
            b'<testcase classname="test_app" name="test_error" time="0.00">'
            b"<error>private</error>"
            b"</testcase>"
            b"</testsuite>"
            b"</testsuites>",
            ("test_app::test_ok", "test_app::test_fail", "test_app::test_skip", "test_app::test_error"),
            (3, 1, 2, 1),
        ),
        (
            b'<?xml version="1.0" encoding="UTF-8"?>'
            b'<testsuites name="vitest" tests="2" failures="0" errors="0" time="0.1">'
            b'<testsuite name="test/a.test.ts" timestamp="2026-01-01T00:00:00.000Z" '
            b'hostname="localhost" tests="2" failures="0" errors="0" skipped="1" time="0.1">'
            b'<testcase classname="test/a.test.ts" name="works" time="0.1">'
            b"</testcase>"
            b'<testcase classname="test/a.test.ts" name="later" time="0">'
            b"<skipped/>"
            b"</testcase>"
            b"</testsuite>"
            b"</testsuites>",
            ("test/a.test.ts::works", "test/a.test.ts::later"),
            (1, 1, 0, 1),
        ),
        (
            b'<?xml version="1.0" encoding="utf-8"?>'
            b"<testsuites>"
            b'<testsuite name="suite" tests="1" failures="0" errors="0" skipped="0">'
            b'<testcase name="works" classname="file.js" time="0.01">'
            b"</testcase>"
            b"</testsuite>"
            b"</testsuites>",
            ("file.js::works",),
            (1, 1, 0, 0),
        ),
    ],
)
def test_report_shapes(xml, ids, counts):
    result = read_junit(xml, "unit")
    assert tuple(case.id for case in result.cases) == ids
    verify = result.to_verify()
    assert (verify.executed, verify.passed, verify.failed, verify.skipped) == counts
    assert verify.test_ids == tuple(case.id for case in result.cases if case.status != "skipped")
    assert "private" not in repr(result)


def test_empty_skipped_and_suite_error():
    assert read_junit(b'<testsuite tests="0"/>', "unit").to_verify().executed == 0
    assert (
        read_junit(b'<testsuite><testcase classname="c" name="n"><skipped/></testcase></testsuite>', "unit")
        .to_verify()
        .executed
        == 0
    )
    result = read_junit(
        b'<testsuite name="collection" tests="1" errors="1"><error>private</error></testsuite>', "unit"
    )
    assert result.cases[0].id == "unit::collection"
    assert result.cases[0].status == "failed"
    assert result.to_verify().failed == 1


@pytest.mark.parametrize(
    ("data", "code"),
    [
        (b"", "no_report"),
        (b"x" * (20 * 1024 * 1024 + 1), "too_large"),
        (b"<testsuite>", "malformed"),
        (b'<!DOCTYPE x [<!ENTITY a "x">]><testsuite/>', "doctype"),
        (b"<testsuite>" + b"<x>" * 64 + b"</x>" * 64 + b"</testsuite>", "too_deep"),
        (b'<testsuite tests="2"><testcase classname="c" name="n"/></testsuite>', "count_mismatch"),
    ],
)
def test_rejections(data, code):
    with pytest.raises(ReportRejected) as exc:
        read_junit(data, "unit")
    assert exc.value.code == code
    assert str(exc.value) == code


def test_entity_bomb_rejected_quickly():
    data = (
        b'<!DOCTYPE x [<!ENTITY a "1234567890">'
        b'<!ENTITY b "&a;&a;&a;&a;&a;&a;&a;&a;">]><testsuite>&b;</testsuite>'
    )
    start = time.monotonic()
    with pytest.raises(ReportRejected, match="doctype"):
        read_junit(data, "unit")
    assert time.monotonic() - start < 1


def test_case_limit_and_speed():
    cases = b"".join(f'<testcase classname="c" name="n{i}"/>'.encode() for i in range(100_001))
    start = time.monotonic()
    result = read_junit(b"<testsuite>" + cases[: cases.rfind(b"<testcase")] + b"</testsuite>", "unit")
    assert len(result.cases) == 100_000
    assert time.monotonic() - start < 3
    with pytest.raises(ReportRejected, match="too_many_cases"):
        read_junit(b"<testsuite>" + cases + b"</testsuite>", "unit")


def test_nested_suite_counts_and_duration():
    xml = (
        b'<testsuites tests="2" failures="1" skipped="0" errors="0">'
        b'<testsuite name="outer" tests="2" failures="1">'
        b'<testsuite name="inner" tests="2" failures="1">'
        b'<testcase classname="c" name="ok" time="0.25"/>'
        b'<testcase classname="c" name="bad"><failure message="private">private</failure></testcase>'
        b"</testsuite></testsuite></testsuites>"
    )
    result = read_junit(xml, "unit")
    assert result.cases[0].duration == 0.25
    assert result.cases[1].duration is None
    assert result.cases[1].message == "failure"
    assert result.to_verify().failed == 1
    with pytest.raises(ReportRejected, match="count_mismatch"):
        read_junit(xml.replace(b'tests="2"', b'tests="3"', 1), "unit")


def test_repeated_case_keeps_the_worst_result():
    # pytest ghi ca hai lần khi thân test và teardown cùng lỗi.
    xml = (
        b'<testsuites><testsuite name="pytest" errors="1" failures="1" skipped="1" tests="5">'
        b'<testcase classname="a" name="both"><failure/></testcase>'
        b'<testcase classname="a" name="both"><error/></testcase>'
        b'<testcase classname="a" name="twice"/>'
        b'<testcase classname="a" name="twice"><skipped/></testcase>'
        b'<testcase classname="a" name="ok"/>'
        b"</testsuite></testsuites>"
    )
    verify = read_junit(xml, "unit").to_verify()
    assert (verify.executed, verify.passed, verify.failed, verify.skipped) == (2, 1, 1, 1)
    assert verify.test_ids == ("a::both", "a::ok")


def test_node_cases_carry_their_groups():
    xml = (
        b'<testsuites><testsuite name="math" tests="2"><testcase name="adds" classname="test"/>'
        b'<testsuite name="inner" tests="1"><testcase name="adds" classname="test"/></testsuite></testsuite>'
        b'<testsuite name="math" tests="1"><testcase name="other" classname="test"/></testsuite>'
        b'<testcase name="top" classname="test"/></testsuites>'
    )
    assert read_junit(xml, "unit").to_verify().test_ids == (
        "test::math::adds",
        "test::math::inner::adds",
        "test::math::other",
        "test::top",
    )


# Rút gọn từ báo cáo thật của `node --test --test-reporter=junit`.
NODE_ASSERTION = """<failure type="testCodeFailure" message="Expected values to be strictly equal:">
[Error [ERR_TEST_FAILURE]: Expected values to be strictly equal:] {
  code: 'ERR_TEST_FAILURE',
  failureType: 'testCodeFailure',
  cause: AssertionError [ERR_ASSERTION]: Expected values to be strictly equal:
    generatedMessage: true,
    code: 'ERR_ASSERTION',
    operator: 'strictEqual'
}</failure>"""


@pytest.mark.parametrize(
    ("suite", "element", "expected"),
    [
        ("pytest", '<failure message="AssertionError: values differ"/>', True),
        ("pytest", '<failure message="Failed: AssertionError mentioned later"/>', False),
        ("pytest", '<failure message="assert 1 == 2"/>', True),
        ("pytest", '<failure message="NameError: missing"/>', False),
        ("vitest", '<failure type="AssertionError"/>', True),
        ("vitest", '<failure message="AssertionError: values differ"/>', True),
        ("vitest", '<failure message="Failed: AssertionError mentioned later"/>', False),
        ("node-test", NODE_ASSERTION, True),
        ("node-test", "<failure>[Error: ERR_ASSERTION in text]</failure>", False),
        (
            "node-test",
            "<failure>TypeError: bad</failure><system-out>\ncode: 'ERR_ASSERTION',\n</system-out>",
            False,
        ),
        ("node-test", "<failure>TypeError: bad</failure>", False),
        ("pytest", '<failure message="assert 1 == 2"/><error>NameError</error>', False),
    ],
)
def test_assertion_flag_uses_report_shapes(suite, element, expected):
    counts = (
        'tests="1" failures="0" errors="1"' if "<error>" in element else 'tests="1" failures="1" errors="0"'
    )
    xml = f'<testsuite {counts}><testcase classname="c" name="n">{element}</testcase></testsuite>'.encode()
    case = read_junit(xml, suite).cases[0]
    assert case.assertion is expected
    assert "AssertionError mentioned later" not in repr(case)
