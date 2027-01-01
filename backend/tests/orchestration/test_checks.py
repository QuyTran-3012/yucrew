from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from aegisflow.contracts.artifacts import Security, Verify, VerifyCommand, VerifySuite
from aegisflow.contracts.entities import ErrorKind, Scope
from aegisflow.execution.adapter import AdapterStopped
from aegisflow.execution.checks import run_security, run_verify
from aegisflow.execution.task_source import TaskSource
from aegisflow.quality.errors import ReportRejected
from aegisflow.quality.runner import Cancelled, CheckBlocked, SuiteReceipt
from aegisflow.quality.scripts import CheckScript
from aegisflow.quality.security import SecurityReceipt


@pytest.mark.parametrize("state", ["broken", "not_checked"])
def test_verify_impact_artifact_and_deadline_keep_full_suites(state):
    from aegisflow.quality.impact import ImpactCounts, ImpactPlace, ImpactResult

    impact = ImpactResult(
        state=state,
        mode="without_map",
        counts=ImpactCounts(broken=1),
        places=(
            ImpactPlace(
                path="outside/use.py",
                line=2,
                name="run",
                state="broken",
                reason="missing_argument",
                action="ask_owner",
            ),
        ),
        code="impact_unresolved" if state == "broken" else None,
        reasons=() if state == "broken" else ("deadline",),
        tests=("tests/test_lib.py",),
    )
    calls = []

    def inspect(before, after):
        assert (before, after) == (BASE, SHA)
        return impact

    def checks(docker, tree, **kwargs):
        calls.append(kwargs)
        return receipt(scope=Scope.TASK)

    result = run_verify(**inputs(task=True), checks=checks, impact=inspect)
    report = Verify.model_validate_json(result.outputs["verify.json"])
    assert report.impact == impact
    assert report.passed == (state == "not_checked")
    assert len(calls) == 1 and calls[0]["scripts"] == (SCRIPT,)
    assert calls[0]["related_tests"] == impact.tests
    if state == "broken":
        assert result.detail == "impact_unresolved"
        assert "outside/use.py:2 run missing_argument ask_owner" in report.commands[-1].output_tail


def test_impact_internal_error_does_not_hide_suite_failure():
    def inspect(before, after):
        raise RuntimeError("untrusted detail")

    result = run_verify(**inputs(task=True), checks=lambda *a, **k: receipt(passed=False), impact=inspect)
    report = Verify.model_validate_json(result.outputs["verify.json"])
    assert not report.passed
    assert report.impact is not None
    assert report.impact.state == "not_checked"
    assert report.impact.reasons == ("internal_error",)
    assert "untrusted detail" not in result.outputs["verify.json"].decode()


def test_unknown_suite_is_blocked():
    args = inputs()
    args["plan"] = SimpleNamespace(required_suites=("missing",))
    args["scripts"] = ()
    result = run_verify(**args)
    assert result.error_kind == ErrorKind.ENVIRONMENT_MISSING
    assert result.detail == "suite_unknown:missing"
    assert not result.outputs


def test_no_test_suite_reaches_verify_outcome():
    args = inputs()
    args["plan"] = SimpleNamespace(required_suites=())
    args["scripts"] = ()
    result = run_verify(**args)
    assert result.error_kind == ErrorKind.ENVIRONMENT_MISSING
    assert result.detail == "no_test_suite"
    assert not result.outputs


SHA = "a" * 40
BASE = "b" * 40
SCRIPT = CheckScript(id="check", argv=("tool", "{report}"), timeout_s=1.0, needs=(), suite="unit")


def inputs(task=False) -> dict[str, Any]:
    stage = SimpleNamespace(
        task_key="TASK-1" if task else None, base_sha=BASE, head_sha=SHA, snapshot_id="snap"
    )
    candidate = SimpleNamespace(head_sha=SHA)
    source = TaskSource(start_sha=BASE, work_sha=SHA, seed=None, handoffs={}, seed_dropped=False)
    return dict(
        docker=None,
        clone=Path("."),
        stage_input=stage,
        plan=SimpleNamespace(required_suites=("unit",)),
        scripts=(SCRIPT,),
        source=source,
        candidate=candidate,
        grant=None,
        stop=lambda: False,
    )


def receipt(count=2, failures=(), passed=True, scope=Scope.REQUEST):
    verify = Verify(
        scope=scope,
        snapshot_id="snap",
        head_sha=SHA,
        commands=(VerifyCommand(cmd="check", exit_code=0, duration_s=1.0, output_tail="ok"),),
        suites=(VerifySuite(id="unit", executed=count, passed=count, failed=0, skipped=0, test_ids=()),),
        passed=passed,
    )
    return SuiteReceipt(verify=verify, blocked=None, failures=failures)


def test_request_compares_base_and_detects_dropped_cases():
    calls = []

    def checks(docker, tree, **kwargs):
        calls.append((tree.sha, kwargs["scope"], kwargs["scripts"]))
        return receipt(3 if tree.sha == BASE else 2)

    result = run_verify(**inputs(), checks=checks)
    verify = Verify.model_validate_json(result.outputs["verify.json"])
    assert result.head_sha == SHA and not verify.passed
    assert verify.commands[0].output_tail.startswith("tests_dropped: 3 -> 2")
    assert [c[0] for c in calls] == [SHA, BASE]
    assert calls[0][1:] == (Scope.REQUEST, (SCRIPT,))


@pytest.mark.parametrize("state", ["missing", "skipped", "failed"])
def test_refactor_keeps_each_passed_base_case(state):
    from aegisflow.quality.junit import CaseResult

    base_case = CaseResult(id="kept", status="passed", assertion=False, duration=0.0, message=None)
    candidate_cases = (
        ()
        if state == "missing"
        else (CaseResult(id="kept", status=state, assertion=False, duration=0.0, message=None),)
    )

    def checks(docker, tree, **kwargs):
        cases = (base_case,) if tree.sha == BASE else candidate_cases
        return receipt().model_copy(update={"cases": (("unit", cases),)})

    result = run_verify(**inputs(), checks=checks, keep_cases=True)
    verify = Verify.model_validate_json(result.outputs["verify.json"])
    assert not verify.passed
    assert verify.commands[0].output_tail.startswith("tests_lost: 1 kept")


def test_refactor_keeps_duplicate_case_counts_and_sorts_ids():
    from aegisflow.quality.junit import CaseResult

    def case(case_id):
        return CaseResult(id=case_id, status="passed", assertion=False, duration=0.0, message=None)

    def checks(docker, tree, **kwargs):
        cases = (case("z"), case("z"), case("a")) if tree.sha == BASE else (case("z"),)
        return receipt().model_copy(update={"cases": (("unit", cases),)})

    result = run_verify(**inputs(), checks=checks, keep_cases=True)
    verify = Verify.model_validate_json(result.outputs["verify.json"])
    assert verify.commands[0].output_tail.startswith("tests_lost: 2 a z")


def test_refactor_base_blocked_is_unverified():
    def checks(docker, tree, **kwargs):
        return SuiteReceipt(verify=None, blocked="image_missing") if tree.sha == BASE else receipt()

    result = run_verify(**inputs(), checks=checks, keep_cases=True)
    assert result.error_kind == ErrorKind.ENVIRONMENT_MISSING
    assert result.detail == "base_unverified"
    assert not result.outputs


def test_refactor_allows_case_that_failed_on_base_to_disappear():
    from aegisflow.quality.junit import CaseResult

    failed = CaseResult(id="old-failure", status="failed", assertion=True, duration=0.0, message=None)

    def checks(docker, tree, **kwargs):
        cases = (failed,) if tree.sha == BASE else ()
        return receipt().model_copy(update={"cases": (("unit", cases),)})

    result = run_verify(**inputs(), checks=checks, keep_cases=True)
    assert Verify.model_validate_json(result.outputs["verify.json"]).passed


def test_refactor_reports_only_first_ten_lost_case_ids():
    from aegisflow.quality.junit import CaseResult

    base_cases = tuple(
        CaseResult(id=f"case-{index:02d}", status="passed", assertion=False, duration=0.0, message=None)
        for index in range(12)
    )

    def checks(docker, tree, **kwargs):
        cases = base_cases if tree.sha == BASE else ()
        return receipt().model_copy(update={"cases": (("unit", cases),)})

    verify = Verify.model_validate_json(
        run_verify(**inputs(), checks=checks, keep_cases=True).outputs["verify.json"]
    )
    assert verify.commands[0].output_tail.startswith(
        "tests_lost: 12 case-00 case-01 case-02 case-03 case-04 case-05 case-06 case-07 case-08 case-09"
    )
    assert "case-10" not in verify.commands[0].output_tail.split("\n", 1)[0]


def test_task_and_failures_do_not_run_base():
    calls = []

    def checks(docker, tree, **kwargs):
        calls.append((tree.sha, kwargs["scope"]))
        return receipt(failures=(("unit", "tests_failed"),), scope=Scope.TASK)

    result = run_verify(**inputs(True), checks=checks)
    assert not Verify.model_validate_json(result.outputs["verify.json"]).passed
    assert result.error_kind is None and calls == [(SHA, Scope.TASK)]


@pytest.mark.parametrize("error", [CheckBlocked("image_missing"), ReportRejected("no_report")])
def test_verify_blocked_and_base_rejected(error):
    def fail(*args, **kwargs):
        raise error

    assert run_verify(**inputs(), checks=fail).error_kind == ErrorKind.ENVIRONMENT_MISSING

    def base_fails(docker, tree, **kwargs):
        if tree.sha == BASE:
            raise error
        return receipt()

    assert Verify.model_validate_json(run_verify(**inputs(), checks=base_fails).outputs["verify.json"]).passed


def test_cancel_between_runs():
    stopped = False

    def checks(*args, **kwargs):
        nonlocal stopped
        stopped = True
        return receipt()

    args = inputs()
    args["stop"] = lambda: stopped
    with pytest.raises(AdapterStopped):
        run_verify(**args, checks=checks)


def test_security_stale_blocked_and_clean():
    args = inputs()
    stage, candidate = args["stage_input"], args["candidate"]
    kwargs: dict[str, Any] = dict(
        docker=None,
        clone=Path("."),
        stage_input=stage,
        candidate=candidate,
        tools=None,
        checks_config=None,
        rules_dir=Path("."),
        install_id="i",
        owner="o",
    )
    calls = []

    def scan(*args, **kw):
        calls.append(kw)
        return SecurityReceipt(
            status="done", reason=None, scanners=(), findings=(), base_sha=BASE, head_sha=SHA
        )

    result = run_security(**kwargs, scan=scan)
    assert Security.model_validate_json(result.outputs["security.json"]).passed
    assert calls[0]["base_sha"] == BASE and calls[0]["head_sha"] == SHA
    stage.head_sha = BASE
    assert run_security(**kwargs, scan=scan).error_kind == ErrorKind.STALE_REVISION
    assert len(calls) == 1
    stage.head_sha = SHA

    def blocked(*args, **kw):
        raise ReportRejected("report_invalid")

    assert run_security(**kwargs, scan=blocked).error_kind == ErrorKind.SECURITY_BLOCKED

    def cancelled(*args, **kw):
        raise Cancelled()

    with pytest.raises(AdapterStopped):
        run_security(**kwargs, scan=cancelled)


def test_security_high_finding_and_blocked_receipt():
    from aegisflow.quality.findings import Finding

    args = inputs()
    kwargs: dict[str, Any] = dict(
        docker=None,
        clone=Path("."),
        stage_input=args["stage_input"],
        candidate=args["candidate"],
        tools=None,
        checks_config=None,
        rules_dir=Path("."),
        install_id="i",
        owner="o",
    )
    finding = Finding(
        tool="scanner",
        rule="rule",
        file="src/file.py",
        line=1,
        severity="high",
        fingerprint="fingerprint",
        commit=None,
    )

    def scan(*args, **kwargs):
        return SecurityReceipt(
            status="done", reason=None, scanners=(), findings=(finding,), base_sha=BASE, head_sha=SHA
        )

    result = run_security(**kwargs, scan=scan)
    security = Security.model_validate_json(result.outputs["security.json"])
    assert not security.passed and security.findings[0].status == "open" and security.llm_notes == ""

    def blocked(*args, **kwargs):
        return SecurityReceipt(
            status="blocked", reason="scanner_missing", scanners=(), findings=(), base_sha=BASE, head_sha=SHA
        )

    result = run_security(**kwargs, scan=blocked)
    assert result.error_kind == ErrorKind.SECURITY_BLOCKED and result.detail == "scanner_missing"
    assert not result.outputs


def test_request_failure_does_not_run_base():
    calls = []

    def checks(docker, tree, **kwargs):
        calls.append(tree.sha)
        return receipt(failures=(("unit", "tests_failed"),))

    result = run_verify(**inputs(), checks=checks)
    assert not Verify.model_validate_json(result.outputs["verify.json"]).passed
    assert calls == [SHA]


def test_blocked_receipt_and_blocked_base():
    blocked = SuiteReceipt(verify=None, blocked="image_missing")

    def checks(docker, tree, **kwargs):
        return blocked

    result = run_verify(**inputs(), checks=checks)
    assert result.error_kind == ErrorKind.ENVIRONMENT_MISSING and result.detail == "image_missing"
    assert not result.outputs

    def base_blocked(docker, tree, **kwargs):
        return blocked if tree.sha == BASE else receipt()

    assert Verify.model_validate_json(
        run_verify(**inputs(), checks=base_blocked).outputs["verify.json"]
    ).passed


def test_security_rejects_sensitive_finding_metadata():
    from aegisflow.quality.findings import Finding

    args = inputs()
    kwargs: dict[str, Any] = dict(
        docker=None,
        clone=Path("."),
        stage_input=args["stage_input"],
        candidate=args["candidate"],
        tools=None,
        checks_config=None,
        rules_dir=Path("."),
        install_id="i",
        owner="o",
    )
    secret = "gh" + "p_" + "A" * 36
    finding = Finding(
        tool="scanner",
        rule=secret,
        file="src/file.py",
        line=1,
        severity="high",
        fingerprint="fingerprint",
        commit=None,
    )

    def scan(*args, **kwargs):
        return SecurityReceipt(
            status="done", reason=None, scanners=(), findings=(finding,), base_sha=BASE, head_sha=SHA
        )

    result = run_security(**kwargs, scan=scan)
    assert result.error_kind == ErrorKind.SECURITY_BLOCKED
    assert not result.outputs and secret not in (result.detail or "")


@pytest.mark.parametrize("task", [True, False])
@pytest.mark.parametrize("state", ["changed", "missing", "skipped", "failed", "passed"])
def test_verify_locks_repro_case(tmp_path, task, state):
    import hashlib

    from aegisflow.contracts.artifacts import Repro
    from aegisflow.delivery.git import run_git
    from aegisflow.quality.junit import CaseResult

    repo = tmp_path / "repo"
    repo.mkdir()
    run_git(repo, "init", "--bare")
    blob = run_git(repo, "hash-object", "-w", "--stdin", input=b"test\n").decode().strip()
    tree = run_git(repo, "mktree", input=f"100644 blob {blob}\ttest_bug.py\n".encode()).decode().strip()
    repro = Repro(
        test_id="case",
        file="test_bug.py",
        test_sha256=hashlib.sha256(b"other" if state == "changed" else b"test\n").hexdigest(),
        command="check",
        exit_code=1,
        failure_signature="assertion",
        output_tail="",
        failed_before_fix=True,
    )
    args = inputs(task)
    args["clone"] = repo
    args["source"] = TaskSource(start_sha=tree, work_sha=tree, seed=None, handoffs={}, seed_dropped=False)
    args["candidate"] = SimpleNamespace(head_sha=tree)
    args["stage_input"].base_sha = tree
    cases = (
        ()
        if state == "missing"
        else (
            CaseResult(
                id="case",
                status=state if state in ("skipped", "failed") else "passed",
                assertion=False,
                duration=0.0,
                message=None,
            ),
        )
    )

    def checks(*a, **kw):
        return receipt(scope=Scope.TASK if task else Scope.REQUEST).model_copy(
            update={"cases": (("unit", cases),)}
        )

    result = run_verify(**args, checks=checks, repros=(repro,))
    verify = Verify.model_validate_json(result.outputs["verify.json"])
    assert verify.passed == (state == "passed")
    if state != "passed":
        assert verify.commands[0].output_tail.startswith(
            "repro_changed: test_bug.py" if state == "changed" else "repro_not_fixed: case"
        )


def test_request_verify_checks_second_repro(tmp_path):
    import hashlib

    from aegisflow.contracts.artifacts import Repro
    from aegisflow.delivery.git import run_git
    from aegisflow.quality.junit import CaseResult

    repo = tmp_path / "repo"
    repo.mkdir()
    run_git(repo, "init", "--bare")
    blob = run_git(repo, "hash-object", "-w", "--stdin", input=b"test\n").decode().strip()
    tree = run_git(repo, "mktree", input=f"100644 blob {blob}\ttest_bug.py\n".encode()).decode().strip()
    first = Repro(
        test_id="first",
        file="test_bug.py",
        test_sha256=hashlib.sha256(b"test\n").hexdigest(),
        command="check",
        exit_code=1,
        failure_signature="assertion",
        output_tail="",
        failed_before_fix=True,
    )
    second = first.model_copy(update={"test_id": "second"})
    args = inputs()
    args["clone"] = repo
    args["candidate"] = SimpleNamespace(head_sha=tree)
    args["stage_input"].base_sha = tree
    case = CaseResult(id="first", status="passed", assertion=False, duration=0.0, message=None)

    def checks(*a, **kw):
        return receipt().model_copy(update={"cases": (("unit", (case,)),)})

    result = run_verify(**args, checks=checks, repros=(first, second))
    verify = Verify.model_validate_json(result.outputs["verify.json"])
    assert not verify.passed
    assert verify.commands[0].output_tail.startswith("repro_not_fixed: second")


@pytest.mark.parametrize("task,old_failure", [(True, True), (False, True), (True, False), (False, False)])
def test_exit_check_compares_same_command_at_start_or_base(task, old_failure):
    from aegisflow.quality.scripts import load_commands

    args = inputs(task)
    if task:
        args["stage_input"].base_sha = "c" * 40
    args["stage_input"].touches_ui = False
    commands = load_commands(Path(__file__).resolve().parents[3])
    calls = []

    def checks(docker, tree, **kwargs):
        calls.append((tree.sha, tuple(c.id for c in kwargs["commands"])))
        failed = tree.sha == SHA or old_failure
        value = receipt(scope=Scope.TASK if task else Scope.REQUEST)
        assert value.verify is not None
        cmd = VerifyCommand(
            cmd="typecheck", exit_code=int(failed), duration_s=1, output_tail="tests/a.ts(1,2): error TS2322"
        )
        return value.model_copy(
            update={
                "verify": value.verify.model_copy(
                    update={"commands": (*value.verify.commands, cmd), "passed": not failed}
                ),
                "failures": (("typecheck", "command_failed"),) if failed else (),
            }
        )

    result = run_verify(**args, checks=checks, command_checks=commands)
    verify = Verify.model_validate_json(result.outputs["verify.json"])
    assert verify.passed == old_failure
    assert calls[0] == (SHA, ("typecheck", "lint") if task else ("typecheck", "lint", "build"))
    assert calls[1] == (BASE, ("typecheck",))
    assert len(calls) == 2
    assert ("baseline_failed" in verify.commands[-1].output_tail) == old_failure
    assert len(verify.suites) == 1


def test_request_ui_leaves_build_to_browser_qa():
    from aegisflow.quality.scripts import load_commands

    args = inputs()
    args["stage_input"].touches_ui = True
    calls = []

    def checks(docker, tree, **kwargs):
        calls.append(tuple(c.id for c in kwargs["commands"]))
        return receipt()

    result = run_verify(
        **args, checks=checks, command_checks=load_commands(Path(__file__).resolve().parents[3])
    )
    assert Verify.model_validate_json(result.outputs["verify.json"]).passed
    assert calls == [("typecheck", "lint"), ()]


@pytest.mark.parametrize("code", ["timeout", "oom", "killed"])
def test_exit_check_environment_failure_cannot_be_grandfathered(code):
    from aegisflow.quality.scripts import load_commands

    args = inputs(True)
    calls = []

    def checks(docker, tree, **kwargs):
        calls.append(tree.sha)
        return receipt(passed=False).model_copy(update={"failures": (("typecheck", code),)})

    result = run_verify(
        **args, checks=checks, command_checks=load_commands(Path(__file__).resolve().parents[3])
    )
    assert result.error_kind == ErrorKind.ENVIRONMENT_MISSING and result.detail == code
    assert calls == [SHA] and not result.outputs


def test_related_tests_are_forwarded_to_head_and_full_baseline_stays_intact():
    calls = []

    def checks(*args, **kwargs):
        calls.append(kwargs.get("related_tests"))
        return receipt()

    result = run_verify(**inputs(), checks=checks, related_tests=("tests/test_run.py",))
    assert Verify.model_validate_json(result.outputs["verify.json"]).passed
    assert calls == [("tests/test_run.py",), None]


@pytest.mark.parametrize("task", [True, False])
def test_impact_compares_the_start_of_the_task_or_the_base_of_the_request(task):
    from aegisflow.quality.impact import ImpactCounts, ImpactResult

    seen = []

    def inspect(before, after):
        seen.append((before, after))
        return ImpactResult(state="ok", mode="map", counts=ImpactCounts())

    args = inputs(task=task)
    # TASK-2 bắt đầu sau TASK-1: thay đổi của TASK-1 không được tính cho nó.
    args["source"] = args["source"].model_copy(update={"start_sha": "c" * 40})
    run_verify(**args, checks=lambda *a, **k: receipt(), impact=inspect)
    assert seen == [("c" * 40 if task else BASE, SHA)]


def test_a_passed_verify_cannot_carry_an_unresolved_impact():
    from aegisflow.quality.impact import ImpactCounts, ImpactResult

    impact = ImpactResult(state="broken", mode="map", counts=ImpactCounts(broken=1), code="impact_unresolved")
    verify = receipt().verify
    assert verify is not None
    value = verify.model_dump() | {"impact": impact}
    with pytest.raises(ValueError, match="contradicts"):
        Verify.model_validate(value)
    assert Verify.model_validate(value | {"passed": False}).impact == impact
