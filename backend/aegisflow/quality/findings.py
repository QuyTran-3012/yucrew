"""Chuẩn hóa metadata từ các báo cáo kiểm tra."""

import hashlib
import json
import re
from typing import Any, Literal
from urllib.parse import unquote

from pydantic import TypeAdapter, ValidationError

from aegisflow.context.projection import mask_secrets
from aegisflow.contracts.artifacts import RepoPath, SecurityFinding
from aegisflow.contracts.base import Contract
from aegisflow.quality.errors import ReportRejected

Severity = Literal["info", "low", "medium", "high", "critical"]
_PATH = TypeAdapter(RepoPath)
_MAX_BYTES = 20_000_000
_MAX_FINDINGS = 50_000
_TOLERATED = ("Syntax error", "PartialParsing")


class Finding(Contract):
    tool: str
    rule: str
    file: RepoPath
    line: int
    severity: Severity
    fingerprint: str
    commit: str | None


def _json(data: bytes) -> Any:
    if len(data) > _MAX_BYTES:
        raise ReportRejected("too_large")
    try:
        return json.loads(data)
    except (ValueError, UnicodeError, RecursionError):
        raise ReportRejected("malformed") from None


def _dict(value: Any) -> dict[str, Any]:
    if not isinstance(value, dict):
        raise ReportRejected("shape")
    return value


def _list(value: Any) -> list[Any]:
    if not isinstance(value, list):
        raise ReportRejected("shape")
    return value


def _text(value: Any) -> str:
    if not isinstance(value, str) or not value or mask_secrets(value.encode()) != value.encode():
        raise ReportRejected("shape")
    return value


def _path(value: Any) -> str:
    if not isinstance(value, str):
        raise ReportRejected("path")
    if value.startswith("/workspace/"):
        value = value[len("/workspace/") :]
    try:
        if mask_secrets(value.encode()) != value.encode():
            raise ValueError
        return _PATH.validate_python(value)
    except (ValueError, ValidationError):
        raise ReportRejected("path") from None


def _finding(
    tool: str, rule: Any, file: Any, line: Any, severity: Severity, key: Any = None, commit: Any = None
) -> Finding:
    rule = _text(rule)
    file = _path(file)
    if type(line) is not int or line < 1:
        raise ReportRejected("shape")
    if commit is not None:
        commit = _text(commit)
    if key is not None and (not isinstance(key, str) or not key):
        raise ReportRejected("shape")
    fingerprint = hashlib.sha256(
        json.dumps(
            [tool, rule, file, key if key is not None else line], ensure_ascii=True, separators=(",", ":")
        ).encode()
    ).hexdigest()
    return Finding(
        tool=tool, rule=rule, file=file, line=line, severity=severity, fingerprint=fingerprint, commit=commit
    )


def _add(out: list[Finding], finding: Finding) -> None:
    out.append(finding)
    if len(out) > _MAX_FINDINGS:
        raise ReportRejected("too_many_findings")


def read_gitleaks(data: bytes) -> tuple[Finding, ...]:
    out: list[Finding] = []
    for value in _list(_json(data)):
        row = _dict(value)
        # Fingerprint của gitleaks trùng nhau khi một file có hai bí mật: thêm vị trí.
        key = f"{row.get('Commit') or ''}:{row.get('StartLine')}:{row.get('StartColumn')}"
        _add(
            out,
            _finding(
                "gitleaks",
                row.get("RuleID"),
                row.get("File"),
                row.get("StartLine"),
                "critical",
                key,
                row.get("Commit") or None,
            ),
        )
    return tuple(out)


def _level(value: Any) -> Severity:
    return (
        {"error": "high", "warning": "medium", "note": "low", "information": "low"}.get(value, "high")
        if isinstance(value, str)
        else "high"
    )  # type: ignore[return-value]


def read_sarif(data: bytes, *, path_prefix: str | None = None) -> tuple[Finding, ...]:
    root = _dict(_json(data))
    if root.get("version") != "2.1.0":
        raise ReportRejected("shape")
    out: list[Finding] = []
    for item in _list(root.get("runs")):
        run = _dict(item)
        driver = _dict(_dict(run.get("tool")).get("driver"))
        _text(driver.get("name"))
        defaults: dict[str, Any] = {}
        for item in _list(driver.get("rules", [])):
            rule = _dict(item)
            defaults[_text(rule.get("id"))] = _dict(rule.get("defaultConfiguration", {})).get("level")
        for item in _list(run.get("invocations", [])):
            invocation = _dict(item)
            if invocation.get("executionSuccessful") is False:
                raise ReportRejected("scan_failed")
            for notice in _list(invocation.get("toolExecutionNotifications", [])):
                # semgrep chỉ cảnh báo khi bỏ dở một file vì quá giờ hay hết bộ nhớ.
                kind = _dict(_dict(notice).get("descriptor", {})).get("id")
                if _dict(notice).get("level", "error") == "error" or kind not in _TOLERATED:
                    raise ReportRejected("scan_failed")
        for item in _list(run.get("results", [])):
            result = _dict(item)
            rule = _text(result.get("ruleId"))
            locations = _list(result.get("locations"))
            if not locations:
                raise ReportRejected("shape")
            physical = _dict(_dict(locations[0]).get("physicalLocation"))
            file = _dict(physical.get("artifactLocation")).get("uri")
            line = _dict(physical.get("region")).get("startLine")
            if isinstance(file, str):
                file = unquote(file)
                if path_prefix is not None and file.startswith(path_prefix.rstrip("/") + "/"):
                    file = file[len(path_prefix.rstrip("/")) + 1 :]
            # semgrep không đăng nhập ghi "requires login" cho mọi phát hiện.
            key = _dict(result.get("fingerprints", {})).get("matchBasedId/v1")
            if key == "requires login":
                key = None
            _add(
                out,
                _finding("semgrep", rule, file, line, _level(result.get("level", defaults.get(rule))), key),
            )
    return tuple(out)


def read_eslint(data: bytes) -> tuple[Finding, ...]:
    out: list[Finding] = []
    for item in _list(_json(data)):
        row = _dict(item)
        for item in _list(row.get("messages")):
            message = _dict(item)
            severity: Severity = (
                "high" if message.get("fatal") is True or message.get("severity") == 2 else "medium"
            )
            _add(
                out,
                _finding(
                    "eslint",
                    message.get("ruleId") or "parse-error",
                    row.get("filePath"),
                    message.get("line"),
                    severity,
                ),
            )
    return tuple(out)


def read_typecheck(data: bytes) -> tuple[Finding, ...]:
    if len(data) > _MAX_BYTES:
        raise ReportRejected("too_large")
    if data.lstrip().startswith(b"{"):
        root = _dict(_json(data))
        out: list[Finding] = []
        for item in _list(root.get("generalDiagnostics")):
            row = _dict(item)
            start = _dict(_dict(row.get("range")).get("start"))
            line = start.get("line")
            if type(line) is not int or line < 0:
                raise ReportRejected("shape")
            _add(
                out,
                _finding(
                    "pyright",
                    row.get("rule") or "diagnostic",
                    row.get("file"),
                    line + 1,
                    _level(row.get("severity")),
                ),
            )
        return tuple(out)
    try:
        text = data.decode("utf-8")
    except UnicodeError:
        raise ReportRejected("malformed") from None
    out = []
    for line in text.splitlines():
        if out and line.startswith("  "):  # tsc giải thích tiếp lỗi phía trên
            continue
        match = re.fullmatch(r"(.+)\((\d+),\d+\): (error|warning) (TS\d+):.*", line)
        if match is None:
            raise ReportRejected("shape")
        _add(out, _finding("tsc", match[4], match[1], int(match[2]), _level(match[3])))
    return tuple(out)


def to_security(findings: tuple[Finding, ...]) -> tuple[SecurityFinding, ...]:
    seen: set[tuple[str, str]] = set()
    out: list[SecurityFinding] = []
    for finding in findings:
        key = (finding.tool, finding.fingerprint)
        if key not in seen:
            seen.add(key)
            try:
                out.append(
                    SecurityFinding(
                        tool=finding.tool,
                        rule=finding.rule,
                        file=finding.file,
                        line=finding.line,
                        severity=finding.severity,
                        status="open",
                    )
                )
            except ValidationError:
                raise ReportRejected("shape") from None
    return tuple(out)
