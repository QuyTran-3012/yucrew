from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from aegisflow.contracts.artifacts import Verify, VerifyCommand, VerifySuite
from aegisflow.contracts.entities import ErrorKind, Scope
from aegisflow.execution.checks import run_verify
from aegisflow.execution.task_source import TaskSource
from aegisflow.library.checks import CheckResult, Finding, LibraryReport
from aegisflow.quality.runner import SuiteReceipt
from aegisflow.quality.scripts import CheckScript

BASE, HEAD = "b" * 40, "a" * 40


def args(task=True) -> dict[str, Any]:
    return dict(
        docker=None,
        clone=Path("."),
        stage_input=SimpleNamespace(task_key="T" if task else None, base_sha=BASE, snapshot_id="snap"),
        plan=SimpleNamespace(required_suites=("unit",)),
        scripts=(CheckScript(id="check", argv=("tool", "{report}"), timeout_s=1, needs=(), suite="unit"),),
        source=TaskSource(start_sha=BASE, work_sha=HEAD, seed=None, handoffs={}, seed_dropped=False),
        candidate=SimpleNamespace(head_sha=HEAD),
        grant=None,
        stop=lambda: False,
    )


def receipt():
    return SuiteReceipt(
        verify=Verify(
            scope=Scope.TASK,
            snapshot_id="snap",
            commands=(VerifyCommand(cmd="check", exit_code=0, duration_s=1, output_tail="ok"),),
            suites=(VerifySuite(id="unit", executed=1, passed=1, failed=0, skipped=0, test_ids=()),),
            passed=True,
        ),
        blocked=None,
    )


@pytest.mark.parametrize("mode", ["blocking", "advisory"])
@pytest.mark.parametrize(
    "state",
    ["passed", "failed", "sample_only", "timeout", "oom", "tool_missing", "tool_changed", "report_invalid"],
)
def test_modes_and_states(mode, state):
    report = LibraryReport(checks=(CheckResult(id="lint", mode=mode, state=state),))
    result = run_verify(**args(), checks=lambda *a, **k: receipt(), library=lambda base, head: report)
    if mode == "blocking" and state not in ("passed", "failed", "sample_only"):
        assert result.error_kind == ErrorKind.ENVIRONMENT_MISSING
        assert result.detail == f"library_check_{state}:lint"
    else:
        verify = Verify.model_validate_json(result.outputs["verify.json"])
        assert verify.library[0].state == state
        assert verify.passed == (mode != "blocking" or state != "failed")
        assert len(verify.commands) == (2 if mode == "blocking" and state == "failed" else 1)


def test_findings_order_limit_and_base():
    seen = []
    findings = tuple(Finding(rule_id="r", path=f"src/{i}.py", line=1, new=i > 4) for i in range(60))

    def library(base, head):
        seen.append((base, head))
        return LibraryReport(
            checks=(CheckResult(id="lint", mode="blocking", state="failed", findings=findings, omitted=3),)
        )

    result = run_verify(**args(), checks=lambda *a, **k: receipt(), library=library)
    verify = Verify.model_validate_json(result.outputs["verify.json"])
    assert seen == [(BASE, HEAD)]
    assert len(verify.library[0].findings) == 50
    assert all(f.new for f in verify.library[0].findings)
    assert verify.library[0].omitted == 13
    assert verify.commands[-1].output_tail.startswith("src/5.py:1 r")


def test_failed_suites_and_library_are_both_reported():
    failed = receipt().model_copy(update={"failures": (("unit", "check"),)})
    report = LibraryReport(checks=(CheckResult(id="lint", mode="blocking", state="failed"),))
    result = run_verify(**args(), checks=lambda *a, **k: failed, library=lambda *a: report)
    verify = Verify.model_validate_json(result.outputs["verify.json"])
    assert not verify.passed and verify.commands[-1].cmd == "library:lint"


def test_blocked_suite_and_stop_do_not_call_library():
    from aegisflow.execution.adapter import AdapterStopped

    calls = []
    blocked = SuiteReceipt(verify=None, blocked="missing")
    result = run_verify(
        **args(),
        checks=lambda *a, **k: blocked,
        library=lambda *a: calls.append(a) or LibraryReport(checks=()),
    )
    assert result.error_kind == ErrorKind.ENVIRONMENT_MISSING and not calls
    stopped = args()
    stopped["stop"] = lambda: bool(calls)

    def checks(*a, **k):
        calls.append("stopped")
        return receipt()

    with pytest.raises(AdapterStopped):
        run_verify(**stopped, checks=checks, library=lambda *a: pytest.fail("library called"))


@pytest.mark.parametrize("task", [True, False])
@pytest.mark.parametrize("named", [True, False])
def test_plan_and_base_head(task, named):
    inputs = args(task)
    inputs["plan"] = SimpleNamespace(required_suites=("unit", "library:lint") if named else ("unit",))
    inputs["source"] = inputs["source"].model_copy(update={"start_sha": "c" * 40, "work_sha": HEAD})
    seen = []
    result = run_verify(
        **inputs,
        checks=lambda *a, **k: receipt(),
        library=lambda *a: seen.append(a) or LibraryReport(checks=()),
    )
    assert result.error_kind is None
    assert seen == [(("c" * 40 if task else BASE), HEAD)]


def test_legacy_bytes_and_validation():
    from pydantic import ValidationError

    verify = receipt().verify
    assert verify is not None
    expected = (
        b'{"scope":"task","snapshot_id":"snap","head_sha":null,"commands":'
        b'[{"cmd":"check","exit_code":0,"duration_s":1.0,"output_tail":"ok"}],'
        b'"suites":[{"id":"unit","executed":1,"passed":1,"failed":0,"skipped":0,"test_ids":[]}],'
        b'"passed":true}'
    )
    assert verify.model_dump_json().encode() == expected
    data = verify.model_dump()
    data["library"] = [{"id": "lint", "mode": "blocking", "state": "failed", "findings": [], "omitted": 0}]
    with pytest.raises(ValidationError):
        Verify.model_validate(data)


def test_secret_path_is_masked_in_artifact_and_feedback():
    secret = "sk-" + "a" * 24
    report = LibraryReport(
        checks=(
            CheckResult(
                id="lint",
                mode="blocking",
                state="failed",
                findings=(Finding(rule_id="rule", path="src/" + secret, line=1, new=True),),
            ),
        )
    )
    result = run_verify(**args(), checks=lambda *a, **k: receipt(), library=lambda *a: report)
    payload = result.outputs["verify.json"]
    assert secret.encode() not in payload
    verify = Verify.model_validate_json(payload)
    assert "[line withheld]" in verify.commands[-1].output_tail
    assert verify.commands[-1].duration_s is None


def test_validate_verify_accepts_advisory_and_ignores_library_suite():
    from aegisflow.contracts.artifacts import validate_verify

    report = LibraryReport(checks=(CheckResult(id="lint", mode="advisory", state="failed"),))
    result = run_verify(**args(), checks=lambda *a, **k: receipt(), library=lambda *a: report)
    verify = Verify.model_validate_json(result.outputs["verify.json"])
    validate_verify(verify, ("unit", "library:lint"))
    assert verify.library[0].state == "failed"


def _sealed(mode, state, passed):
    from aegisflow.contracts.artifacts import VerifyLibraryCheck
    from tests.quality.test_seal import sample

    data = sample()
    entry = VerifyLibraryCheck(id="lint", mode=mode, state=state, findings=(), omitted=0)
    verify = data.verify.verify.model_copy(update={"library": (entry,), "passed": passed})
    plan = data.plan.model_copy(update={"required_suites": ("suite", "library:lint")})
    return data.model_copy(update={"plan": plan, "verify": data.verify.model_copy(update={"verify": verify})})


def test_seal_names_the_library_check_that_failed():
    from aegisflow.quality.seal import decide

    refused = decide(_sealed("blocking", "failed", False))
    assert "library:lint" in str(refused.model_dump())
    accepted = decide(_sealed("advisory", "failed", True))
    assert "library:lint" not in str(accepted.model_dump())
    from tests.quality.test_seal import sample

    assert accepted.model_dump().keys() == decide(sample()).model_dump().keys()
    assert accepted == decide(sample())
