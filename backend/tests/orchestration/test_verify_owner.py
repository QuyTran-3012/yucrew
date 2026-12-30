import pytest
from pydantic import ValidationError

from aegisflow.contracts.artifacts import (
    Plan,
    PlanTask,
    Verify,
    VerifyCommand,
    VerifyLibraryCheck,
    VerifyLibraryFinding,
    VerifySuite,
)
from aegisflow.contracts.entities import Scope


def suite(ids, failed=None):
    return VerifySuite(
        id="unit",
        executed=failed if failed is not None else len(ids),
        passed=0,
        failed=failed if failed is not None else len(ids),
        skipped=0,
        test_ids=ids,
        failed_ids=ids,
    )


def command(code, cmd="check", tail=""):
    return VerifyCommand(cmd=cmd, exit_code=code, duration_s=1, output_tail=tail)


def report(ids, failed=None, scope=Scope.REQUEST, library=()):
    return Verify(
        scope=scope,
        snapshot_id="snapshot",
        head_sha="a" * 40,
        commands=(command(1),) if ids else (),
        suites=(suite(ids, failed),) if ids else (),
        passed=False,
        library=library,
    )


def plan():
    return Plan.model_construct(
        tasks=(
            PlanTask.model_construct(key="TASK-1", allowed_files=("tests/a.py",)),
            PlanTask.model_construct(key="TASK-2", allowed_files=("tests/b.py",)),
        )
    )


@pytest.mark.parametrize(
    ("ids", "failed", "expected"),
    [
        (("tests/a.py::bad",), None, "TASK-1"),
        (("tests/a.py::bad", "tests/b.py > bad"), None, None),
        (("tests/c.py::bad",), None, None),
        (("test_a::bad",), None, None),
        (("tests/a.py::bad",), 51, None),
    ],
)
def test_verify_owner_cases(ids, failed, expected):
    from aegisflow.orchestration.verify_owner import verify_owner

    assert verify_owner(report(ids, failed), plan()) == expected


def test_verify_owner_library_and_task_scope():
    from aegisflow.orchestration.verify_owner import verify_owner

    finding = VerifyLibraryFinding(rule="rule", path="tests/a.py", line=1, new=True)
    check = VerifyLibraryCheck(id="lint", mode="blocking", state="failed", findings=(finding,), omitted=0)
    assert verify_owner(report((), library=(check,)), plan()) == "TASK-1"
    assert verify_owner(report(("tests/a.py::bad",), scope=Scope.TASK), plan()) is None


def test_failed_ids_validation_and_old_report():
    old = VerifySuite(id="unit", executed=1, passed=0, failed=1, skipped=0, test_ids=("a",))
    assert "failed_ids" not in old.model_dump()
    with pytest.raises(ValidationError):
        VerifySuite(id="unit", executed=1, passed=0, failed=1, skipped=0, test_ids=("a",), failed_ids=("b",))
    with pytest.raises(ValidationError):
        VerifySuite(id="unit", executed=1, passed=1, failed=0, skipped=0, test_ids=("a",), failed_ids=("a",))


@pytest.mark.parametrize(
    "extra",
    [
        ("types", 1, None),
        ("slow", None, None),
        ("types", 1, 0),
        ("types", 0, 1),
        ("types", 137, 1),
        ("empty", 0, "none"),
    ],
)
def test_a_failure_without_a_file_has_no_owner(extra):
    from aegisflow.orchestration.verify_owner import verify_owner

    name, code, failed = extra
    base = report(("tests/a.py::bad",))
    suites = base.suites
    if failed is not None:
        count = 0 if failed == "none" else 1
        bad = 0 if failed == "none" else failed
        ids = ("tests/a.py::x",) if count else ()
        suites += (
            VerifySuite(
                id=name,
                executed=count,
                passed=count - bad,
                failed=bad,
                skipped=0,
                test_ids=ids,
                failed_ids=ids if bad else (),
            ),
        )
    more = base.model_copy(update={"commands": (*base.commands, command(code)), "suites": suites})
    assert verify_owner(base, plan()) == "TASK-1"
    assert verify_owner(more, plan()) is None


@pytest.mark.parametrize(
    "line", ["repro_not_fixed: a", "repro_changed: a", "tests_lost: 1 a", "tests_dropped: 2"]
)
def test_a_lost_case_has_no_owner(line):
    from aegisflow.orchestration.verify_owner import verify_owner

    changed = report(("tests/a.py::bad",)).model_copy(update={"commands": (command(1, tail=line),)})
    assert verify_owner(changed, plan()) is None


def test_a_file_of_two_tasks_has_no_owner():
    from aegisflow.orchestration.verify_owner import verify_owner

    shared = Plan.model_construct(
        tasks=tuple(
            PlanTask.model_construct(key=key, allowed_files=("tests/a.py",)) for key in ("TASK-1", "TASK-2")
        )
    )
    assert verify_owner(report(("tests/a.py::bad",)), shared) is None


def test_library_command_does_not_hide_the_owner():
    from aegisflow.orchestration.verify_owner import verify_owner

    finding = VerifyLibraryFinding(rule="rule", path="tests/a.py", line=1, new=True)
    check = VerifyLibraryCheck(id="lint", mode="blocking", state="failed", findings=(finding,), omitted=0)
    base = report(("tests/a.py::bad",), library=(check,))
    both = base.model_copy(update={"commands": (*base.commands, command(1, "library:lint"))})
    assert verify_owner(both, plan()) == "TASK-1"


def test_failed_ids_come_from_the_cases():
    from types import SimpleNamespace

    from aegisflow.execution.checks import _with_failed_ids

    names = tuple(f"a.py::{i}" for i in range(60))
    old = VerifySuite(id="unit", executed=61, passed=1, failed=60, skipped=0, test_ids=("ok", *names))
    cases = tuple(SimpleNamespace(id=name, status="failed") for name in (*names, "unknown"))
    ok = SimpleNamespace(id="ok", status="passed")
    (suite_,) = _with_failed_ids((old,), (("unit", (ok, *cases)),))
    assert suite_.failed_ids == names[:50]


def test_repair_round_accepts_only_certain_request_verify(monkeypatch):
    from datetime import UTC, datetime
    from types import SimpleNamespace
    from unittest.mock import MagicMock

    from aegisflow.orchestration.repair import repair_round

    now = datetime.now(UTC)
    request = SimpleNamespace(project_id="p", id="r", base_sha="a" * 40)
    run = SimpleNamespace(queued_at=now, plan_version=1)
    grant = SimpleNamespace(cause="fix", logical_job="failed")
    failed = SimpleNamespace(id="failed", task_id=None)
    artifact = SimpleNamespace(
        kind="verify", base_sha=request.base_sha, content=report(("tests/a.py::bad",)).model_dump(mode="json")
    )
    conn = MagicMock()
    conn.execute.side_effect = [MagicMock(first=MagicMock(return_value=x)) for x in (grant, failed, artifact)]
    conn.scalar.return_value = {"unused": True}
    monkeypatch.setattr(Plan, "model_validate", lambda _: plan())
    result = repair_round(conn, request, run)
    assert result is not None
    assert result[3] == {"TASK-1"}
    failed.task_id = "task"
    conn.execute.side_effect = [MagicMock(first=MagicMock(return_value=x)) for x in (grant, failed)]
    assert repair_round(conn, request, run) is None
    failed.task_id = None
    artifact.content = report(("test_without_path::bad",)).model_dump(mode="json")
    conn.execute.side_effect = [MagicMock(first=MagicMock(return_value=x)) for x in (grant, failed, artifact)]
    assert repair_round(conn, request, run) is None


@pytest.mark.parametrize(
    "cmd,tail",
    [
        ("typecheck", "tests/a.py(2,3): error TS2322: bad"),
        ("lint", "/build/project/tests/a.py\n  2:3  error  bad  rule\n"),
        ("build", "./tests/a.py:2:3\nType error: bad"),
    ],
)
def test_exit_check_routes_to_file_owner(cmd, tail):
    from aegisflow.orchestration.verify_owner import verify_owner

    value = report(()).model_copy(update={"commands": (command(1, cmd, tail),)})
    assert verify_owner(value, plan()) == "TASK-1"


@pytest.mark.parametrize(
    "tail",
    [
        "tests/a.py(1,2): error TS2322\ntests/b.py(1,2): error TS2322",
        "../tests/a.py(1,2): error TS2322",
        "/other/tests/a.py(1,2): error TS2322",
        "./tests/a.py:1:2\ndiagnostics_omitted",
        "unknown.py(1,2): error TS2322",
        "summary without location",
    ],
)
def test_exit_check_uncertain_paths_have_no_owner(tail):
    from aegisflow.orchestration.verify_owner import verify_owner

    value = report(()).model_copy(update={"commands": (command(1, "typecheck", tail),)})
    assert verify_owner(value, plan()) is None


def test_lint_ignores_warning_only_files_and_finds_error_after_warning():
    from aegisflow.orchestration.verify_owner import verify_owner

    tail = (
        "/build/project/tests/b.py\n  1:1  warning  unused  rule\n\n"
        "/build/project/tests/a.py\n  1:1  warning  unused  rule\n  2:1  error  bad  rule\n"
    )
    value = report(()).model_copy(update={"commands": (command(1, "lint", tail),)})
    assert verify_owner(value, plan()) == "TASK-1"
