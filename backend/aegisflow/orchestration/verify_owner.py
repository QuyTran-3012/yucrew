"""Chỉ định task khi mọi bằng chứng lỗi đều có cùng chủ sở hữu."""

from pathlib import PurePosixPath

from pydantic import TypeAdapter, ValidationError

from aegisflow.context.globs import matches
from aegisflow.contracts.artifacts import Plan, RepoPath, Verify
from aegisflow.contracts.entities import Scope
from aegisflow.quality.commands import diagnostic_paths

# Dòng đầu do bước kiểm thêm vào khi mất ca hoặc ca tái hiện chưa đạt.
_NO_FILE = ("repro_changed:", "repro_not_fixed:", "tests_lost:", "tests_dropped:")


def verify_owner(report: Verify, plan: Plan) -> str | None:
    if report.scope != Scope.REQUEST or report.passed or sum(s.failed for s in report.suites) > 50:
        return None
    # Lệnh của thư viện xét riêng ở dưới. Lệnh còn lại cho đúng một bộ test, cùng thứ tự;
    # lệch là có lỗi không gắn được với file nào.
    exit_commands = [c for c in report.commands if c.cmd in ("typecheck", "lint", "build")]
    commands = [c for c in report.commands if not c.cmd.startswith("library:") and c not in exit_commands]
    if len(commands) != len(report.suites):
        return None
    for command, suite in zip(commands, report.suites, strict=True):
        code = command.exit_code
        if code is None or code < 0 or code in (130, 137, 143) or command.output_tail.startswith(_NO_FILE):
            return None
        if suite.executed == 0 or (code != 0) != (suite.failed > 0):
            return None
    paths: list[str] = []
    for command in exit_commands:
        if command.exit_code == 0:
            continue
        if command.exit_code is None or command.exit_code < 0 or command.exit_code in (130, 137, 143):
            return None
        if "diagnostics_omitted" in command.output_tail:
            return None
        found = diagnostic_paths(command.output_tail)
        if not found:
            return None
        for path in found:
            try:
                TypeAdapter(RepoPath).validate_python(path)
            except ValidationError:
                return None
            if not PurePosixPath(path).suffix or any(c in path for c in "*?[]"):
                return None
            paths.append(path)
    for suite in report.suites:
        if len(set(suite.failed_ids)) != suite.failed:
            return None
        for test_id in suite.failed_ids:
            path = test_id.split("::", 1)[0].split(" > ", 1)[0]
            try:
                TypeAdapter(RepoPath).validate_python(path)
            except ValidationError:
                return None
            if not PurePosixPath(path).suffix or any(c in path for c in "*?[]"):
                return None
            paths.append(path)
    for check in report.library:
        if check.mode != "blocking" or check.state in ("passed", "sample_only"):
            continue
        findings = [item for item in check.findings if item.new]
        if check.state != "failed" or check.omitted or not findings:
            return None
        for finding in findings:
            try:
                TypeAdapter(RepoPath).validate_python(finding.path)
            except ValidationError:
                return None
            paths.append(finding.path)
    owner = None
    for path in paths:
        owners = [task.key for task in plan.tasks if any(matches(path, p) for p in task.allowed_files)]
        if len(owners) != 1 or (owner is not None and owner != owners[0]):
            return None
        owner = owners[0]
    return owner
