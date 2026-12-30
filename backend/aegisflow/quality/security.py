"""Quét bảo mật và giữ metadata báo cáo."""

import os
import re
import subprocess
from collections.abc import Callable
from pathlib import Path
from typing import Literal

from pydantic import TypeAdapter, ValidationError

from aegisflow.contracts.base import Contract, GitSha
from aegisflow.quality.checks_config import ChecksConfig
from aegisflow.quality.errors import ReportRejected
from aegisflow.quality.findings import Finding, read_gitleaks, read_sarif


class ToolRun(Contract):
    exit_code: int | None
    stdout: bytes
    report: bytes | None
    timed_out: bool


_SHA = TypeAdapter(GitSha)
ScanTool = Callable[[tuple[str, ...], float], ToolRun]


class ScanPaths(Contract):
    git_dir: str  # không có file làm việc: gitleaks luôn đọc .gitleaksignore ở gốc nguồn
    tree: str
    rules: str
    report: str


class RangeFacts(Contract):
    commits: int
    adding: int  # commit có thêm dòng, tức là có nội dung để quét


class ScannerReceipt(Contract):
    name: str
    version: str
    sha256: str


class SecurityReceipt(Contract):
    status: Literal["done", "blocked"]
    reason: str | None
    scanners: tuple[ScannerReceipt, ...]
    findings: tuple[Finding, ...]
    base_sha: GitSha
    head_sha: GitSha


def scan(
    run: ScanTool, *, checks: ChecksConfig, paths: ScanPaths, base_sha: str, head_sha: str, facts: RangeFacts
) -> SecurityReceipt:
    findings: list[Finding] = []
    reason = "empty_range" if facts.commits < 1 else None
    scanners = tuple(
        ScannerReceipt(name=name, version=c.version, sha256=c.sha256)
        for name, c in (("gitleaks", checks.gitleaks), ("semgrep", checks.semgrep))
    )
    for name, config in (("gitleaks", checks.gitleaks), ("semgrep", checks.semgrep)):
        failure = None
        try:
            version_args = (
                (name, "version")
                if name == "gitleaks"
                else (name, "--version", "--disable-version-check", "--metrics=off")
            )
            version = run(version_args, config.timeout)
        except ReportRejected:
            version = ToolRun(exit_code=None, stdout=b"", report=None, timed_out=False)
            failure = "report_invalid"
        if failure is not None:
            pass
        elif version.timed_out:
            failure = "scanner_timeout"
        elif version.exit_code is None or version.exit_code != 0:
            failure = "scanner_missing"
        elif version.stdout.decode("utf-8", errors="replace").strip() != config.version:
            failure = "scanner_version"
        if failure is None and not (name == "gitleaks" and facts.commits < 1):
            rules = str(Path(paths.rules) / Path(config.ruleset).name)
            if name == "gitleaks":
                argv = (
                    name,
                    "git",
                    "--config",
                    rules,
                    "--ignore-gitleaks-allow",
                    "--gitleaks-ignore-path",
                    str(Path(paths.rules) / "empty"),
                    # --text, -m: .gitattributes, byte rỗng và commit gộp đều giấu được nội dung.
                    f"--log-opts=--text -m {base_sha}..{head_sha}",
                    "--report-format",
                    "json",
                    "--report-path",
                    paths.report,
                    "--exit-code",
                    "7",
                    "--redact",
                    "--no-banner",
                    paths.git_dir,
                )
            else:
                argv = (
                    name,
                    "scan",
                    "--metrics=off",
                    "--disable-version-check",
                    "--disable-nosem",
                    "--no-git-ignore",
                    "--x-ignore-semgrepignore-files",
                    "--config",
                    rules,
                    "--max-target-bytes",
                    "0",
                    "--timeout",
                    "30",
                    "--sarif",
                    "--output",
                    paths.report,
                    paths.tree,
                )
            try:
                result = run(argv, config.timeout)
            except ReportRejected:
                result = ToolRun(exit_code=None, stdout=b"", report=None, timed_out=False)
                failure = "report_invalid"
            if failure is not None:
                pass
            elif result.timed_out:
                failure = "scanner_timeout"
            elif result.exit_code is None:
                failure = "scanner_missing"
            elif result.exit_code not in ((0, 7) if name == "gitleaks" else (0,)):
                failure = "scanner_failed"
            else:
                try:
                    if name == "gitleaks":
                        output = re.sub(rb"\x1b\[[0-9;]*m", b"", result.stdout)
                        counts = re.findall(rb"\b(\d+) commits scanned\b", output)
                        # gitleaks không đếm commit chỉ xóa hay chỉ đổi tên file.
                        if len(counts) != 1 or not facts.adding <= int(counts[0]) <= facts.commits:
                            failure = "range_mismatch"
                        else:
                            parsed = read_gitleaks(result.report or b"[]")
                            if bool(parsed) != (result.exit_code == 7):
                                failure = "report_invalid"
                            else:
                                findings.extend(parsed)
                    else:
                        findings.extend(read_sarif(result.report or b"", path_prefix=paths.tree))
                except ReportRejected:
                    failure = "report_invalid"
        if reason is None and failure is not None:
            reason = failure
    return SecurityReceipt(
        status="blocked" if reason else "done",
        reason=reason,
        scanners=scanners,
        findings=tuple(findings),
        base_sha=base_sha,
        head_sha=head_sha,
    )


def read_range(clone: str | Path, base_sha: str, head_sha: str) -> RangeFacts:
    env = {**os.environ, "GIT_CONFIG_NOSYSTEM": "1", "GIT_CONFIG_GLOBAL": "/dev/null"}

    def git(*args: str) -> str:
        return subprocess.run(
            ("git", "-c", "core.hooksPath=/dev/null", "-C", str(clone), *args),
            env=env,
            timeout=30,
            check=True,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
        ).stdout.decode("utf-8", errors="replace")

    try:
        for value in (base_sha, head_sha):
            _SHA.validate_python(value)
        git("merge-base", "--is-ancestor", base_sha, head_sha)
        commits = int(git("rev-list", "--count", f"{base_sha}..{head_sha}"))
        adding: set[str] = set()
        commit = ""
        log = ("log", "--text", "-m", "--no-ext-diff", "--no-textconv", "--numstat", "--format=commit %H")
        for line in git(*log, f"{base_sha}..{head_sha}").splitlines():
            if line.startswith("commit "):
                commit = line
            elif line and line.split("\t", 1)[0] != "0":
                adding.add(commit)
        return RangeFacts(commits=commits, adding=len(adding))
    except (ValidationError, OSError, subprocess.SubprocessError, ValueError):
        raise ReportRejected("range") from None
