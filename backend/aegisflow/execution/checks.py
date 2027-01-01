"""Chạy kiểm tra và quét cho mã đã chọn."""

import re
from collections.abc import Callable
from pathlib import Path
from threading import Event, Thread

from aegisflow.context.projection import mask_secrets
from aegisflow.context.source_tree import SourceTree
from aegisflow.contracts.artifacts import (
    Plan,
    Repro,
    Security,
    VerifyCommand,
    VerifyLibraryCheck,
    VerifyLibraryFinding,
)
from aegisflow.contracts.base import Contract, FrozenMap
from aegisflow.contracts.entities import ErrorKind, Scope
from aegisflow.contracts.impact import ImpactCounts, ImpactResult
from aegisflow.delivery.candidate import Candidate, DeliveryRejected
from aegisflow.execution.adapter import AdapterStopped, StageInput
from aegisflow.execution.task_source import TaskSource
from aegisflow.library.checks import LibraryReport
from aegisflow.quality.checks_config import ChecksConfig
from aegisflow.quality.errors import ReportRejected
from aegisflow.quality.findings import to_security
from aegisflow.quality.repro import file_digests, prepend_output_tail
from aegisflow.quality.runner import INSTALL_REJECTED, Cancelled, CheckBlocked, Install, run_checks
from aegisflow.quality.scan_image import ScanTools
from aegisflow.quality.scan_run import run_scan
from aegisflow.quality.scripts import CheckScript, CommandCheck
from aegisflow.runtime.docker import Docker, DockerError
from aegisflow.runtime.sandbox import Grant


class CheckOutcome(Contract):
    outputs: FrozenMap[str, bytes]
    head_sha: str | None
    error_kind: ErrorKind | None
    detail: str | None


def _blocked(kind: ErrorKind, code: str | None) -> CheckOutcome:
    safe = code if code and re.fullmatch(r"[a-z][a-z0-9_:.-]{0,100}", code) else "blocked"
    if mask_secrets(safe.encode()) != safe.encode():
        safe = "blocked"
    return CheckOutcome(outputs={}, head_sha=None, error_kind=kind, detail=safe)


def stoppable_install(install: Install, owner: str, stop: Callable[[], bool]) -> Install:
    """Dừng thì gỡ container cài mang nhãn request=<owner>; bộ cài tự báo lỗi và dọn phần còn lại.

    `owner` phải riêng cho một lượt chạy: chung nhãn thì sẽ gỡ nhầm lượt cài đang chạy của task khác.
    """

    def run(docker: Docker, snapshot, *, deadline_s: float):
        finished = Event()

        def poll() -> None:
            while not finished.wait(0.1):
                if stop():
                    try:
                        for container in docker.owned("container", role="dependencies", request=owner):
                            docker.run("rm", "-f", container, check=False)
                    except DockerError:
                        continue

        watcher = Thread(target=poll, daemon=True)
        watcher.start()
        try:
            return install(docker, snapshot, deadline_s=deadline_s)
        finally:
            finished.set()
            watcher.join()

    return run


def _with_failed_ids(suites, cases):
    failed = {suite: {case.id for case in items if case.status == "failed"} for suite, items in cases}

    def ids(suite):
        known = (item for item in dict.fromkeys(suite.test_ids) if item in failed.get(suite.id, ()))
        return tuple(known)[: min(50, suite.failed)]

    return tuple(suite.model_copy(update={"failed_ids": ids(suite)}) for suite in suites)


def run_verify(
    *,
    docker: Docker,
    clone: Path,
    stage_input: StageInput,
    plan: Plan,
    scripts: tuple[CheckScript, ...],
    source: TaskSource | None,
    candidate: Candidate | None,
    grant: Grant,
    stop: Callable[[], bool],
    checks=run_checks,
    repros: tuple[Repro, ...] = (),
    keep_cases: bool = False,
    install: Install | None = None,
    packages_on: bool = False,
    library: Callable[[str, str], LibraryReport] | None = None,
    command_checks: tuple[CommandCheck, ...] = (),
    related_tests: tuple[str, ...] = (),
    impact: Callable[[str, str], ImpactResult] | None = None,
    impact_finish: Callable[[ImpactResult], ImpactResult] | None = None,
) -> CheckOutcome:
    if stop():
        raise AdapterStopped()
    selected = tuple(
        s for s in scripts if s.suite in plan.required_suites and not s.suite.startswith("library:")
    )
    for suite in plan.required_suites:
        if suite.startswith("library:"):
            continue
        if not any(s.suite == suite for s in selected):
            return _blocked(ErrorKind.ENVIRONMENT_MISSING, f"suite_unknown:{suite}")
    task = stage_input.task_key is not None
    if (task and source is None) or (not task and candidate is None):
        return _blocked(ErrorKind.ENVIRONMENT_MISSING, "source_missing")
    head = source.work_sha if task and source is not None else candidate.head_sha  # type: ignore[union-attr]
    impact_result = None
    if impact is not None:
        try:
            impact_result = impact(
                source.start_sha if task and source is not None else stage_input.base_sha, head
            )
        except Exception:
            impact_result = ImpactResult(
                state="not_checked",
                mode="without_map",
                counts=ImpactCounts(not_checked=1),
                reasons=("internal_error",),
            )
        related_tests = tuple(dict.fromkeys((*related_tests, *impact_result.tests)))
    scope = Scope.TASK if task else Scope.REQUEST
    command_checks = tuple(
        check for check in command_checks if check.id != "build" or (not task and not stage_input.touches_ui)
    )

    def invoke(sha: str, commands: tuple[CommandCheck, ...] = command_checks):
        return checks(
            docker,
            SourceTree(clone, sha),
            scripts=selected,
            grant=grant,
            scope=scope,
            snapshot_id=stage_input.snapshot_id,
            head_sha=sha,
            stop=stop,
            install=install,
            packages_on=packages_on,
            **({"commands": commands} if command_checks else {}),
            **({"related_tests": related_tests} if related_tests and sha == head else {}),
        )

    try:
        receipt = invoke(head)
        if stop():
            raise Cancelled()
        if receipt.verify is None:
            return _blocked(ErrorKind.ENVIRONMENT_MISSING, receipt.blocked)
        verify = receipt.verify
        base = None
        command_ids = {check.id for check in command_checks}
        environment = next(
            (
                code
                for name, code in receipt.failures
                if name in command_ids and code in ("timeout", "oom", "killed")
            ),
            None,
        )
        if environment is not None:
            return _blocked(ErrorKind.ENVIRONMENT_MISSING, environment)
        failed_commands = {
            name for name, code in receipt.failures if name in command_ids and code == "command_failed"
        }
        if failed_commands:
            base_sha = source.start_sha if task and source is not None else stage_input.base_sha
            base = invoke(base_sha, tuple(c for c in command_checks if c.id in failed_commands))
            if stop():
                raise Cancelled()
            if base.verify is None:
                return _blocked(ErrorKind.ENVIRONMENT_MISSING, base.blocked)
            environment = next(
                (
                    code
                    for name, code in base.failures
                    if name in failed_commands and code in ("timeout", "oom", "killed")
                ),
                None,
            )
            if environment is not None:
                return _blocked(ErrorKind.ENVIRONMENT_MISSING, environment)
            existing = failed_commands & {name for name, code in base.failures if code == "command_failed"}
            if existing:
                commands = tuple(
                    command.model_copy(
                        update={
                            "exit_code": 0,
                            "output_tail": prepend_output_tail(
                                command.output_tail, (f"baseline_failed: exit_code={command.exit_code}",)
                            ),
                        }
                    )
                    if command.cmd in existing
                    else command
                    for command in verify.commands
                )
                remaining = tuple((name, code) for name, code in receipt.failures if name not in existing)
                verify = verify.model_copy(update={"commands": commands, "passed": not remaining})
                receipt = receipt.model_copy(update={"verify": verify, "failures": remaining})
        if receipt.failures and verify.passed:
            verify = verify.model_copy(update={"passed": False})
        verify = verify.model_copy(update={"suites": _with_failed_ids(verify.suites, receipt.cases)})
        issues: dict[str, list[str]] = {}
        for repro in repros:
            script = next((s for s in selected if s.id == repro.command), None)
            try:
                changed = file_digests(clone, head, (repro.file,))[repro.file] != repro.test_sha256
            except DeliveryRejected:
                changed = True
            cases = next((items for suite, items in receipt.cases if script and suite == script.suite), ())
            passed = any(case.id == repro.test_id and case.status == "passed" for case in cases)
            if changed or not passed:
                line = f"repro_changed: {repro.file}" if changed else f"repro_not_fixed: {repro.test_id}"
                issues.setdefault(repro.command, []).append(line)
        if issues:
            commands = []
            for command in verify.commands:
                lines = issues.get(command.cmd, [])
                if lines:
                    command = command.model_copy(
                        update={"output_tail": prepend_output_tail(command.output_tail, tuple(lines))}
                    )
                commands.append(command)
            verify = verify.model_copy(update={"passed": False, "commands": tuple(commands)})
        if not task and verify.passed:
            try:
                if base is None:
                    base = invoke(stage_input.base_sha, ())
            except (CheckBlocked, ReportRejected):
                base = None
            if stop():
                raise Cancelled()
            if base is not None and base.blocked in INSTALL_REJECTED:
                # Thiếu gói thì không so được số ca; bỏ qua phép so là hạ cửa kiểm.
                return _blocked(ErrorKind.ENVIRONMENT_MISSING, base.blocked)
            if keep_cases:
                if base is None or base.verify is None:
                    return _blocked(ErrorKind.ENVIRONMENT_MISSING, "base_unverified")
                old_counts: dict[tuple[str, str], int] = {}
                new_counts: dict[tuple[str, str], int] = {}
                for suite, cases in base.cases:
                    for case in cases:
                        if case.status == "passed":
                            key = (suite, case.id)
                            old_counts[key] = old_counts.get(key, 0) + 1
                for suite, cases in receipt.cases:
                    for case in cases:
                        if case.status == "passed":
                            key = (suite, case.id)
                            new_counts[key] = new_counts.get(key, 0) + 1
                lost: dict[str, tuple[str, ...]] = {}
                for suite, case_id in sorted(old_counts):
                    count = max(
                        0,
                        old_counts[(suite, case_id)] - new_counts.get((suite, case_id), 0),
                    )
                    if count:
                        lost[suite] = lost.get(suite, ()) + (case_id,) * count
                if lost:
                    commands = tuple(
                        command.model_copy(
                            update={
                                "output_tail": prepend_output_tail(
                                    command.output_tail,
                                    (
                                        f"tests_lost: {len(lost[script.suite])} "
                                        f"{' '.join(lost[script.suite][:10])}",
                                    ),
                                )
                            }
                        )
                        if (script := next((s for s in selected if s.id == command.cmd), None))
                        and script.suite in lost
                        else command
                        for command in verify.commands
                    )
                    verify = verify.model_copy(update={"passed": False, "commands": commands})
            if base is not None and base.verify is not None:
                base_suites = {s.id: s for s in base.verify.suites}
                bad = {suite for suite, _ in base.failures}
                drops = {
                    s.id: (base_suites[s.id].executed, s.executed)
                    for s in verify.suites
                    if s.id in base_suites and s.id not in bad and base_suites[s.id].executed > s.executed
                }
                commands = []
                for command in verify.commands:
                    script = next((s for s in selected if s.id == command.cmd), None)
                    if script is not None and script.suite in drops:
                        old, new = drops[script.suite]
                        command = command.model_copy(
                            update={"output_tail": f"tests_dropped: {old} -> {new}\n" + command.output_tail}
                        )
                    commands.append(command)
                if drops:
                    verify = verify.model_copy(update={"passed": False, "commands": tuple(commands)})
        if stop():
            raise Cancelled()
        if library is not None:
            report = library(source.start_sha if task and source is not None else stage_input.base_sha, head)
            if stop():
                raise Cancelled()
            entries = []
            commands = list(verify.commands)
            passed = verify.passed
            for check in report.checks:
                if check.mode == "blocking" and check.state not in ("passed", "failed", "sample_only"):
                    return _blocked(ErrorKind.ENVIRONMENT_MISSING, f"library_check_{check.state}:{check.id}")
                ordered = sorted(check.findings, key=lambda finding: not finding.new)
                findings = tuple(
                    VerifyLibraryFinding(
                        rule=mask_secrets(f.rule_id.encode()).decode(),
                        path=mask_secrets(f.path.encode()).decode(),
                        line=f.line,
                        new=f.new,
                    )
                    for f in ordered[:50]
                )
                entries.append(
                    VerifyLibraryCheck(
                        id=check.id,
                        mode=check.mode,
                        state=check.state,
                        findings=findings,
                        omitted=check.omitted + max(0, len(ordered) - 50),
                    )
                )
                if check.mode == "blocking" and check.state == "failed":
                    passed = False
                    tail = "\n".join(f"{f.path}:{f.line} {f.rule}" for f in findings)
                    commands.append(
                        VerifyCommand(
                            cmd=f"library:{check.id}",
                            exit_code=1,
                            duration_s=None,
                            output_tail=mask_secrets(tail.encode()).decode(),
                        )
                    )
            verify = verify.model_copy(
                update={"library": tuple(entries), "commands": tuple(commands), "passed": passed}
            )
        if impact_result is not None:
            if impact_finish is not None:
                try:
                    impact_result = impact_finish(impact_result)
                except Exception:
                    impact_result = impact_result.model_copy(
                        update={
                            "state": "not_checked",
                            "code": None,
                            "counts": impact_result.counts.model_copy(
                                update={"not_checked": impact_result.counts.not_checked + 1}
                            ),
                            "reasons": tuple(sorted({*impact_result.reasons, "internal_error"})),
                        }
                    )
            commands = verify.commands
            if impact_result.code == "impact_unresolved":
                tail = "\n".join(
                    f"{p.path}:{p.line} {p.name} {p.reason} {p.action}"
                    for p in impact_result.places
                    if p.state == "broken"
                )
                commands += (
                    VerifyCommand(
                        cmd="impact_unresolved",
                        exit_code=1,
                        duration_s=None,
                        output_tail=mask_secrets(tail.encode()).decode(),
                    ),
                )
            verify = verify.model_copy(
                update={
                    "impact": impact_result,
                    "commands": commands,
                    "passed": verify.passed and impact_result.code is None,
                }
            )
        return CheckOutcome(
            outputs={"verify.json": verify.model_dump_json().encode()},
            head_sha=head if not task else None,
            error_kind=None,
            detail=impact_result.code if impact_result else None,
        )
    except Cancelled:
        raise AdapterStopped() from None
    except (CheckBlocked, ReportRejected) as error:
        return _blocked(ErrorKind.ENVIRONMENT_MISSING, error.code)


def run_security(
    *,
    docker: Docker,
    clone: Path,
    stage_input: StageInput,
    candidate: Candidate,
    tools: ScanTools,
    checks_config: ChecksConfig,
    rules_dir: Path,
    install_id: str,
    owner: str,
    scan=run_scan,
) -> CheckOutcome:
    if stage_input.task_key is not None or candidate.head_sha != stage_input.head_sha:
        return _blocked(ErrorKind.STALE_REVISION, "stale_revision")
    try:
        receipt = scan(
            docker,
            clone,
            tools=tools,
            checks=checks_config,
            rules_dir=rules_dir,
            base_sha=stage_input.base_sha,
            head_sha=candidate.head_sha,
            install_id=install_id,
            owner=owner,
        )
        if receipt.status == "blocked":
            return _blocked(ErrorKind.SECURITY_BLOCKED, receipt.reason)
        findings = to_security(receipt.findings)
        security = Security(
            findings=findings,
            llm_notes="",
            passed=not any(f.status == "open" and f.severity in ("high", "critical") for f in findings),
        )
        content = security.model_dump_json().encode()
        if mask_secrets(content) != content:
            return _blocked(ErrorKind.SECURITY_BLOCKED, "report_sensitive")
        return CheckOutcome(
            outputs={"security.json": content},
            head_sha=candidate.head_sha,
            error_kind=None,
            detail=None,
        )
    except Cancelled:
        raise AdapterStopped() from None
    except (CheckBlocked, ReportRejected) as error:
        return _blocked(ErrorKind.SECURITY_BLOCKED, error.code)
