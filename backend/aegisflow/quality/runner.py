"""Chạy phép kiểm đã duyệt; chỉ nhận số ca từ báo cáo máy."""

import hashlib
import tempfile
import time
from collections.abc import Callable
from pathlib import Path
from threading import Event, Thread
from uuid import uuid4

from aegisflow.context.projection import mask_secrets
from aegisflow.context.source_tree import SourceTree
from aegisflow.contracts.artifacts import Verify, VerifyCommand, VerifySuite
from aegisflow.contracts.base import Contract, Sha256
from aegisflow.contracts.entities import Scope
from aegisflow.quality.commands import COPY_EXEC, applicable, output_tail
from aegisflow.quality.errors import ReportRejected
from aegisflow.quality.impact import related_scripts
from aegisflow.quality.junit import CaseResult, read_junit
from aegisflow.quality.scripts import CheckScript, CommandCheck
from aegisflow.runtime.checkout import checkout
from aegisflow.runtime.dependencies import Dependencies, DependenciesRejected, dependency_mount
from aegisflow.runtime.docker import Docker, DockerError
from aegisflow.runtime.output import ToolOutput
from aegisflow.runtime.sandbox import Grant, Limits, Sandbox, Snapshot, build_spec, ensure_image
from aegisflow.runtime.tree import import_tree

_ROOT = Path(__file__).resolve().parents[3]
_REPORT_LIMIT = 20 * 1024**2
_INSTALL_S = 600
# Mã khi đã bật cài gói mà cây được kiểm không cài được.
INSTALL_REJECTED = frozenset(
    {"lockfile_missing", "lockfile_unsupported", "dependencies_failed", "dependencies_too_large"}
)
Install = Callable[..., Dependencies | None]


class CheckBlocked(ValueError):
    def __init__(self, code: str):
        self.code = code
        super().__init__(code)


class Cancelled(Exception):
    pass


class SuiteReceipt(Contract):
    verify: Verify | None
    blocked: str | None
    reports: tuple[tuple[str, Sha256, int], ...] = ()
    failures: tuple[tuple[str, str], ...] = ()
    cases: tuple[tuple[str, tuple[CaseResult, ...]], ...] = ()


def checks_image(docker: Docker) -> str:
    """Kiểm cả ảnh nguồn trước khi builder có thể chạy."""
    content = (_ROOT / "deploy/runtime/checks.Dockerfile").read_text()
    bases = [line.split()[1] for line in content.splitlines() if line.startswith("FROM ")]
    bases += [
        line.split("--from=", 1)[1].split()[0]
        for line in content.splitlines()
        if line.startswith("COPY --from=")
    ]
    for base in bases:
        if docker.run("image", "inspect", base, check=False).returncode:
            raise CheckBlocked("image_missing")
    return ensure_image(docker, "checks.Dockerfile")


def classify(
    output: ToolOutput, suite: VerifySuite | None, rejected: str | None, oom: bool, *, exit_only: bool = False
) -> str | None:
    if output.timed_out:
        return "timeout"
    if oom or output.exit_code == 137:
        return "oom"
    if output.exit_code is None or output.exit_code < 0 or output.exit_code in (130, 143):
        return "killed"
    if rejected is not None:
        return rejected
    if exit_only:
        return "command_failed" if output.exit_code else None
    if suite is None:
        return "no_report"
    if (output.exit_code == 0 and suite.failed > 0) or (output.exit_code != 0 and suite.failed == 0):
        return "exit_mismatch"
    if suite.executed == 0:
        return "no_cases"
    return "tests_failed" if suite.failed else None


def _environment(box: Sandbox, script: CheckScript | CommandCheck) -> bool:
    for need in script.needs:
        code = (
            "import importlib.util,sys;sys.exit(importlib.util.find_spec(sys.argv[1]) is None)"
            if need.module is not None
            else "import pathlib,sys;sys.exit(not pathlib.Path('/workspace',sys.argv[1]).is_file())"
        )
        value = need.module if need.module is not None else need.path
        assert value is not None
        if box.run(("python", "-I", "-c", code, value), 10).exit_code != 0:
            return False
    return True


def _oom_killed(docker: Docker, box: Sandbox) -> bool:
    state = docker.run("inspect", "--format", "{{.State.OOMKilled}}", box.container, check=False)
    if state.stdout.strip() == b"true":
        return True
    # OOM có thể giết tiến trình con trong khi PID 1 vẫn sống; mỗi lệnh dùng hộp mới.
    events = docker.run("exec", box.container, "cat", "/sys/fs/cgroup/memory.events", check=False)
    return events.returncode == 0 and any(
        len(parts := line.split()) == 2
        and parts[0] == b"oom_kill"
        and parts[1].isdigit()
        and int(parts[1]) > 0
        for line in events.stdout.splitlines()
    )


def _one(
    docker: Docker, box: Sandbox, script: CheckScript | CommandCheck, stop: Callable[[], bool]
) -> tuple[
    VerifyCommand, VerifySuite | None, tuple[str, str, int] | None, str | None, tuple[CaseResult, ...]
]:
    finished, cancelled = Event(), Event()

    def poll() -> None:
        while not finished.wait(0.05):
            if stop():
                cancelled.set()
                box.close()
                return

    watcher = Thread(target=poll, daemon=True)
    watcher.start()
    try:
        if stop():
            raise Cancelled()
        if not _environment(box, script):
            if isinstance(script, CommandCheck):
                return (
                    VerifyCommand(
                        cmd=script.id,
                        exit_code=0,
                        duration_s=None,
                        output_tail="skipped: tool_not_installed",
                    ),
                    None,
                    None,
                    None,
                    (),
                )
            raise CheckBlocked("environment_missing")
        if isinstance(script, CommandCheck):
            started = time.monotonic()
            output = box.run(
                (
                    "python",
                    "-I",
                    "-c",
                    COPY_EXEC,
                    "copy" if script.id == "build" else "link",
                    *script.argv,
                ),
                script.timeout_s,
                env={
                    "NEXT_TELEMETRY_DISABLED": "1",
                    "CI": "1",
                    "NO_COLOR": "1",
                    "XDG_CACHE_HOME": "/build/cache",
                    "PYTHONDONTWRITEBYTECODE": "1",
                },
            )
            if cancelled.is_set() or stop():
                raise Cancelled()
            oom = _oom_killed(docker, box)
            command = VerifyCommand(
                cmd=script.id,
                exit_code=output.exit_code,
                duration_s=time.monotonic() - started,
                output_tail=output_tail(output.stdout, output.stderr),
            )
            code = classify(output, None, None, oom, exit_only=True)
            return command, None, None, code, ()
        report = "/build/" + uuid4().hex + ".xml"
        probe = box.run(
            ("python", "-I", "-c", "import os,sys;sys.exit(os.path.lexists(sys.argv[1]))", report), 10
        )
        if probe.exit_code != 0:
            raise ReportRejected("no_report")
        argv = tuple(arg.replace("{report}", report) for arg in script.argv)
        started = time.monotonic()
        output = box.run(
            argv, script.timeout_s, env={"PYTHONDONTWRITEBYTECODE": "1", "XDG_CACHE_HOME": "/build/cache"}
        )
        duration = time.monotonic() - started
        if cancelled.is_set() or stop():
            raise Cancelled()
        oom = _oom_killed(docker, box)
        suite = report_meta = None
        cases: tuple[CaseResult, ...] = ()
        rejected = None
        try:
            try:
                raw = box.read_bytes(report, limit=_REPORT_LIMIT)
            except ValueError:
                raise ReportRejected("too_large") from None
            except DockerError:
                raise ReportRejected("no_report") from None
            parsed = read_junit(raw, script.suite)
            # Test ID cũng là dữ liệu không tin cậy.
            if any(mask_secrets(case.id.encode()) != case.id.encode() for case in parsed.cases):
                raise ReportRejected("report_sensitive")
            suite = parsed.to_verify()
            cases = parsed.cases
            report_meta = (script.suite, hashlib.sha256(raw).hexdigest(), len(raw))
        except ReportRejected as error:
            rejected = error.code
        tail = mask_secrets((output.stdout + "\n" + output.stderr).encode()).decode("utf-8", "replace")[
            -2000:
        ]
        command = VerifyCommand(
            cmd=script.id, exit_code=output.exit_code, duration_s=duration, output_tail=tail
        )
        return command, suite, report_meta, classify(output, suite, rejected, oom), cases
    finally:
        finished.set()
        watcher.join()
        if cancelled.is_set() or stop():
            raise Cancelled()


def _needs_packages(script: CheckScript | CommandCheck) -> bool:
    return any(need.path is not None and need.path.startswith("node_modules/") for need in script.needs)


def _uses_node(script: CheckScript | CommandCheck) -> bool:
    return script.argv[0] == "node" or _needs_packages(script)


def _install(docker: Docker, snapshot: Snapshot, install: Install, stop: Callable[[], bool]) -> str | None:
    """Trả mount của volume gói; None khi cây không khai báo gói nào."""
    try:
        dependencies = install(docker, snapshot, deadline_s=_INSTALL_S)
    except DependenciesRejected as error:
        if stop():
            raise Cancelled() from None
        raise CheckBlocked(error.code) from None
    if stop():
        raise Cancelled()
    if dependencies is None:
        return None
    # Docker tự tạo volume rỗng khi tên không tồn tại.
    if dependencies.volume not in docker.owned("volume"):
        raise CheckBlocked("dependencies_failed")
    return dependency_mount(dependencies)


def _missing_code(docker: Docker, snapshot: Snapshot, install: Install, stop: Callable[[], bool]) -> str:
    """Khi đang tắt: hỏi bộ cài xem cây có khai báo gói hay không, để nói đúng nguyên nhân."""
    try:
        _install(docker, snapshot, install, stop)
    except CheckBlocked as error:
        if error.code == "dependencies_disabled":
            return error.code
    return "environment_missing"


def run_checks(
    docker: Docker,
    tree: SourceTree,
    *,
    scripts: tuple[CheckScript, ...],
    grant: Grant,
    scope: Scope,
    snapshot_id: str,
    head_sha: str,
    stop: Callable[[], bool],
    limits: Limits | None = None,
    install: Install | None = None,
    packages_on: bool = False,
    commands: tuple[CommandCheck, ...] = (),
    related_tests: tuple[str, ...] = (),
) -> SuiteReceipt:
    if stop():
        raise Cancelled()
    if head_sha != tree.sha:
        raise CheckBlocked("revision_mismatch")
    if not scripts:
        raise CheckBlocked("no_test_suite")
    if len({s.suite for s in scripts}) != len(scripts):
        raise CheckBlocked("scripts_invalid")
    grant = grant.model_copy(update={"writable": False, "attempt_id": uuid4().hex})
    collected_commands: list[VerifyCommand] = []
    suites: list[VerifySuite] = []
    reports: list[tuple[str, str, int]] = []
    failures: list[tuple[str, str]] = []
    cases: list[tuple[str, tuple[CaseResult, ...]]] = []
    snapshot = None
    try:
        image = checks_image(docker)
        with tempfile.TemporaryDirectory(prefix="aegisflow-checks-") as directory:
            root = Path(directory)
            checkout(tree, root)
            related = related_scripts(scripts, related_tests, root=root)
            selected_commands = applicable(root, commands)
            with_packages = (
                install is not None
                and packages_on
                and any(_uses_node(script) for script in (*scripts, *selected_commands))
                and (root / "package.json").is_file()
            )
            if with_packages:
                # Workspace gắn chỉ đọc nên điểm gắn phải có sẵn trong snapshot.
                try:
                    (root / "node_modules").mkdir(exist_ok=True)
                except FileExistsError:
                    raise CheckBlocked("dependencies_failed") from None
            snapshot = import_tree(docker, root, grant, image=image)
            packages = None
            if install is not None and with_packages:
                try:
                    packages = _install(docker, snapshot, install, stop)
                except CheckBlocked as error:
                    if any(_uses_node(script) for script in scripts) or error.code not in (
                        INSTALL_REJECTED | {"dependencies_disabled"}
                    ):
                        raise
            for script in (*related, *scripts, *selected_commands):
                if stop():
                    raise Cancelled()
                # Mỗi lệnh nhận scratch mới, không dùng lại báo cáo của lệnh trước.
                current = grant.model_copy(update={"attempt_id": uuid4().hex})
                spec = build_spec(
                    current,
                    snapshot,
                    limits or Limits(),
                    image=image,
                    dependencies=packages if _uses_node(script) else None,
                )
                box = Sandbox.start(docker, spec)
                try:
                    try:
                        command, suite, report, code, parsed_cases = _one(docker, box, script, stop)
                    except ReportRejected as error:
                        command = VerifyCommand(cmd=script.id, exit_code=None, duration_s=0, output_tail="")
                        suite, report, code, parsed_cases = None, None, error.code, ()
                    except CheckBlocked as error:
                        if isinstance(script, CheckScript) and script in related:
                            failures.append((script.suite, error.code))
                            continue
                        if (
                            error.code == "environment_missing"
                            and install is not None
                            and not packages_on
                            and _needs_packages(script)
                        ):
                            raise CheckBlocked(_missing_code(docker, snapshot, install, stop)) from None
                        raise
                    collected_commands.append(command)
                    if suite is not None:
                        suites.append(suite)
                    if report is not None:
                        reports.append(report)
                        cases.append((report[0], parsed_cases))
                    if code is not None:
                        failures.append(
                            (script.suite if isinstance(script, CheckScript) else script.id, code)
                        )
                finally:
                    box.close()
        return SuiteReceipt(
            verify=Verify(
                scope=scope,
                snapshot_id=snapshot_id,
                head_sha=head_sha,
                commands=tuple(collected_commands),
                suites=tuple(suites),
                passed=not failures,
            ),
            blocked=None,
            reports=tuple(reports),
            failures=tuple(failures),
            cases=tuple(cases),
        )
    except CheckBlocked as error:
        return SuiteReceipt(
            verify=None,
            blocked=error.code,
            reports=tuple(reports),
            failures=tuple(failures),
            cases=tuple(cases),
        )
    finally:
        if snapshot is not None and snapshot.volume in docker.owned("volume"):
            docker.run("volume", "rm", snapshot.volume)
