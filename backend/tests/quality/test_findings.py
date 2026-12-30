import json

import pytest

from aegisflow.quality.errors import ReportRejected
from aegisflow.quality.findings import read_eslint, read_gitleaks, read_sarif, read_typecheck, to_security


def data(value):
    return json.dumps(value).encode()


def sarif(level=None, key="stable", line=3):
    result = {
        "ruleId": "rule",
        "locations": [
            {
                "physicalLocation": {
                    "artifactLocation": {"uri": "/workspace/b%20a.py"},
                    "region": {"startLine": line},
                }
            }
        ],
        "fingerprints": {"matchBasedId/v1": key},
    }
    if level is not None:
        result["level"] = level
    return {
        "version": "2.1.0",
        "runs": [
            {
                "tool": {
                    "driver": {
                        "name": "semgrep",
                        "rules": [{"id": "rule", "defaultConfiguration": {"level": "warning"}}],
                    }
                },
                "results": [result],
            }
        ],
    }


def test_severity_and_fingerprints():
    for level, expected in [
        ("error", "high"),
        ("warning", "medium"),
        ("note", "low"),
        ("other", "high"),
        (None, "medium"),
    ]:
        assert read_sarif(data(sarif(level)))[0].severity == expected
    assert read_sarif(data(sarif(line=3)))[0].fingerprint == read_sarif(data(sarif(line=8)))[0].fingerprint


def test_gitleaks_metadata_and_deduplication():
    marker = "gh" + "p_" + "A" * 36
    row = {
        "RuleID": "rule",
        "File": "/workspace/a.py",
        "StartLine": 2,
        "Fingerprint": "stable",
        "Commit": "abc",
        "Secret": marker,
        "Match": marker,
        "Line": marker,
        "Message": marker,
        "Author": marker,
        "Email": marker,
    }
    findings = read_gitleaks(data([row, row]))
    leaked = marker in repr(findings)
    assert not leaked
    assert findings[0].severity == "critical"
    assert len(to_security(findings)) == 1
    other = read_sarif(data(sarif("error")))
    assert len(to_security(findings + other)) == 2


def test_eslint_and_typecheck():
    marker = "gh" + "p_" + "A" * 36
    eslint = [
        {
            "filePath": "/workspace/a.ts",
            "messages": [{"ruleId": None, "fatal": True, "severity": 2, "line": 1, "message": marker}],
        }
    ]
    assert read_eslint(data(eslint))[0].severity == "high"
    leaked = marker in repr(read_eslint(data(eslint)))
    assert not leaked
    pyright = {
        "generalDiagnostics": [
            {
                "file": "/workspace/a.py",
                "severity": "warning",
                "message": marker,
                "range": {"start": {"line": 0, "character": 0}},
                "rule": "reportThing",
            }
        ]
    }
    assert read_typecheck(data(pyright))[0].severity == "medium"
    assert read_typecheck(b"a.ts(2,3): error TS1234: issue\n")[0].rule == "TS1234"


@pytest.mark.parametrize(
    "reader,content,code",
    [
        (read_gitleaks, b"{", "malformed"),
        (read_gitleaks, b"{}", "shape"),
        (read_eslint, b" " * (20_000_001), "too_large"),
        (read_gitleaks, data([{"RuleID": "x", "File": "../x", "StartLine": 1}]), "path"),
        (
            read_sarif,
            data(
                {
                    "version": "2.1.0",
                    "runs": [
                        {
                            "tool": {"driver": {"name": "semgrep"}},
                            "invocations": [{"executionSuccessful": False}],
                        }
                    ],
                }
            ),
            "scan_failed",
        ),
    ],
)
def test_rejections(reader, content, code):
    with pytest.raises(ReportRejected) as exc:
        reader(content)
    assert exc.value.code == code


def test_finding_count_limit():
    row = {"RuleID": "x", "File": "a.py", "StartLine": 1}
    with pytest.raises(ReportRejected) as exc:
        read_gitleaks(data([row] * 50001))
    assert exc.value.code == "too_many_findings"


def test_two_secrets_in_one_file_stay_two():
    # gitleaks 8.30 ghi cùng Fingerprint cho cả hai khi quét lịch sử Git.
    row = {"RuleID": "rule", "File": "a.py", "Commit": "abc", "Fingerprint": "abc:a.py:rule"}
    rows = [row | {"StartLine": line, "StartColumn": column} for line, column in ((2, 1), (3, 1), (3, 60))]
    assert len(to_security(read_gitleaks(data(rows)))) == 3


def test_semgrep_without_login_keeps_every_finding():
    first, second = (sarif(key="requires login", line=line) for line in (3, 8))
    first["runs"][0]["results"] += second["runs"][0]["results"]
    findings = read_sarif(data(first))
    assert findings[0].file == "b a.py"
    assert len(to_security(findings)) == 2


def test_tsc_explanation_lines_are_not_findings():
    report = (
        b"a.ts(2,7): error TS2322: Type\n  Types of parameters\n    Type 'number'\nb.ts(1,1): error TS1: x\n"
    )
    assert [finding.file for finding in read_typecheck(report)] == ["a.ts", "b.ts"]
    with pytest.raises(ReportRejected):
        read_typecheck(b"  something else\n")


def test_sarif_error_notification_and_secret_message():
    marker = "gh" + "p_" + "A" * 36
    report = sarif()
    report["runs"][0]["results"][0]["message"] = {"text": marker}
    leaked = marker in repr(read_sarif(data(report)))
    assert not leaked
    report["runs"][0]["invocations"] = [
        {"toolExecutionNotifications": [{"level": "error", "message": {"text": marker}}]}
    ]
    with pytest.raises(ReportRejected) as exc:
        read_sarif(data(report))
    assert exc.value.code == "scan_failed"
    leaked = marker in repr(exc.value)
    assert not leaked


def test_a_file_the_scanner_gave_up_on_is_not_clean():
    # semgrep 1.190 báo quá giờ ở mức warning và executionSuccessful vẫn là true.
    for kind, rejected in (("Timeout", True), ("Out of memory", True), ("Syntax error", False)):
        report = sarif("error")
        notice = {"descriptor": {"id": kind}, "level": "warning", "message": {"text": "x"}}
        report["runs"][0]["invocations"] = [
            {"executionSuccessful": True, "toolExecutionNotifications": [notice]}
        ]
        if rejected:
            with pytest.raises(ReportRejected, match="scan_failed"):
                read_sarif(data(report))
        else:
            assert len(read_sarif(data(report))) == 1
