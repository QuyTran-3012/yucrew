import re

import pytest

from aegisflow.context.projection import DEFAULT_MANDATORY, ProjectionLimits, mask_secrets, project_result


def test_projection_preserves_mandatory_lines_and_digest():
    raw = b"head\n" + b"ordinary line\n" * 10000 + b"ERROR failure\n42 passed\n" + b"end\n" * 10000
    result = project_result(raw, 1, ProjectionLimits(), (re.compile(rb"ERROR|passed"),))
    assert "ERROR failure" in result.text
    assert "42 passed" in result.text
    assert result.omitted
    assert len(result.text.encode()) <= 16384
    assert result == project_result(raw, 1, ProjectionLimits(), (re.compile(rb"ERROR|passed"),))
    assert result.digest != project_result(raw, 0, ProjectionLimits(), (re.compile(rb"ERROR|passed"),)).digest


def test_mask_secrets_removes_entire_line():
    secret = b"sk-" + b"a" * 24
    result = mask_secrets(b"visible\n" + secret + b"\nend\n")
    assert secret not in result
    assert b"[line withheld]" in result
    assert b"visible" in result and b"end" in result


def test_projection_respects_limit_with_many_matches():
    raw = b"error\n" * 100000
    result = project_result(raw, 1, ProjectionLimits(), (re.compile(b"error"),))
    assert len(result.text.encode()) <= 16384


def test_projection_replaces_invalid_utf8_within_limit():
    result = project_result(b"\xff" * 20000, 0, ProjectionLimits(), ())
    assert len(result.text.encode()) <= 16384


def test_long_line_middle_match_and_utf8_limit():
    raw = (
        ("đầu" * 2000).encode()
        + b"x" * 2500000
        + b" ERROR middle "
        + b"x" * 2500000
        + ("cuối" * 2000).encode()
    )
    result = project_result(raw, 1, ProjectionLimits(), (re.compile(b"ERROR"),))
    assert "ERROR middle" in result.text
    assert len(result.text.encode()) <= 16384
    assert result.omitted


def test_default_patterns_ignore_prose_and_keep_totals():
    raw = b"a\n" * 10000 + b"ok ordinary prose\nPASS the salt\n42 passed\n" + b"z\n" * 10000
    result = project_result(raw, 0, ProjectionLimits(), DEFAULT_MANDATORY)
    assert "42 passed" in result.text
    assert "ok ordinary prose" not in result.text
    assert "PASS the salt" not in result.text


def test_mask_unterminated_private_key_and_store_wrapper():
    from aegisflow.context.projection import store_masked

    data = b"visible\n" + b"-----BEGIN " + b"PRIVATE KEY-----\n" + b"body\nmore\n"
    saved = []
    assert store_masked(lambda value: saved.append(value) or "digest")(data) == "digest"
    assert saved == [b"visible\n[line withheld]\n[line withheld]\n[line withheld]\n"]


def test_middle_error_and_totals_in_five_megabytes():
    raw = b"normal line\n" * 210000 + b"ERROR middle\n42 passed\n" + b"normal line\n" * 210000
    result = project_result(raw, 7, ProjectionLimits(), DEFAULT_MANDATORY)
    assert "ERROR middle" in result.text and "42 passed" in result.text
    assert (
        result.omitted
        and result.digest != project_result(raw, 0, ProjectionLimits(), DEFAULT_MANDATORY).digest
    )


def test_large_inputs_finish_in_linear_time():
    from time import monotonic

    for raw in (b"x" * (8 * 1024 * 1024), b"x\n" * 1000000):
        start = monotonic()
        result = project_result(raw, 0, ProjectionLimits(), (re.compile(b"ERROR"),))
        assert monotonic() - start < 2
        assert result.omitted


def test_many_matches_keep_first_and_last():
    raw = b"head\n" * 2000 + b"ERROR first\n" + b"ERROR middle\n" * 100000 + b"ERROR last\n" + b"end\n" * 3000
    result = project_result(raw, 0, ProjectionLimits(), (re.compile(b"ERROR"),))
    assert "ERROR first" in result.text and "ERROR last" in result.text
    assert len(result.text.encode()) <= 16384


def test_utf8_boundaries_do_not_introduce_replacement_characters():
    raw = ("á" * 20000).encode()
    result = project_result(raw, 0, ProjectionLimits(head_bytes=4095, tail_bytes=8191), ())
    assert "\ufffd" not in result.text
    assert len(result.text.encode()) <= 16384


def test_invalid_matching_line_respects_per_line_limit():
    raw = b"a\n" * 5000 + b"ERROR " + b"\xff" * 500 + b"\n" + b"z\n" * 5000
    result = project_result(raw, 0, ProjectionLimits(), (re.compile(b"ERROR"),))
    matching = next(line for line in result.text.splitlines() if "ERROR" in line)
    assert len(matching.encode()) <= 400


@pytest.mark.parametrize(
    "line", ["E   AssertionError: boom", "TypeError: boom", "java.io.IOException: boom", "2 failures boom"]
)
def test_exception_names_survive_in_the_middle(line):
    raw = b"noise line\n" * 20000 + line.encode() + b"\n" + b"noise line\n" * 20000
    assert line in project_result(raw, 1, ProjectionLimits(), DEFAULT_MANDATORY).text
