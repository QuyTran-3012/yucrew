from types import SimpleNamespace
from typing import cast

import pytest
from sqlalchemy import Engine

from aegisflow.api.blobs import BlobStore
from aegisflow.contracts.artifacts import Repro, Verify, VerifyCommand
from aegisflow.contracts.entities import ErrorKind, Scope
from aegisflow.delivery.git import run_git
from aegisflow.execution.adapter import AdapterStopped, StageInput
from aegisflow.execution.repro_stage import confirm_repro
from aegisflow.quality.junit import CaseResult
from aegisflow.quality.runner import Cancelled, CheckBlocked, SuiteReceipt
from aegisflow.quality.scripts import CheckScript
from aegisflow.runtime.sandbox import Grant


def _case(tmp_path, mode="accepted"):
    """Kho bare, patch và repro của một ca tái hiện."""
    repo = tmp_path / "repo"
    repo.mkdir()
    run_git(repo, "init", "--bare")
    tree = run_git(repo, "mktree", input=b"").decode().strip()
    # Tạo commit gốc độc lập với cấu hình người dùng.
    # commit_tree cần một parent, nên tạo gốc qua fixture của Git.
    import os
    import subprocess

    env = {
        **os.environ,
        "GIT_CONFIG_NOSYSTEM": "1",
        "GIT_CONFIG_GLOBAL": "/dev/null",
        "GIT_AUTHOR_NAME": "Test",
        "GIT_AUTHOR_EMAIL": "test@localhost",
        "GIT_COMMITTER_NAME": "Test",
        "GIT_COMMITTER_EMAIL": "test@localhost",
    }
    base = (
        subprocess.run(
            ["git", "-c", "core.hooksPath=/dev/null", "-C", str(repo), "commit-tree", tree],
            input=b"base",
            stdout=subprocess.PIPE,
            check=True,
            timeout=10,
            env=env,
        )
        .stdout.decode()
        .strip()
    )
    output = tmp_path / "out"
    output.mkdir()
    (output / "patch").write_bytes(
        b"diff --git a/tests/test_bug.py b/tests/test_bug.py\nnew file mode 100644\n"
        b"--- /dev/null\n+++ b/tests/test_bug.py\n@@ -0,0 +1 @@\n+assert False\n"
    )
    if mode == "product":
        (output / "patch").write_bytes(
            b"diff --git a/src/bug.py b/src/bug.py\nnew file mode 100644\n"
            b"--- /dev/null\n+++ b/src/bug.py\n@@ -0,0 +1 @@\n+assert False\n"
        )
    repro = Repro(
        test_id="case",
        file="tests/other.py" if mode == "missing" else "tests/test_bug.py",
        test_sha256="a" * 64,
        command="check",
        exit_code=2,
        failure_signature="claimed",
        output_tail="claimed",
        failed_before_fix=True,
    )
    (output / "repro.json").write_text(repro.model_dump_json())
    data = SimpleNamespace(base_sha=base, request_id="req", task_key="TASK-1", snapshot_id="snap")
    script = CheckScript(id="check", suite="unit", argv=("test", "{report}"), timeout_s=1.0, needs=())
    grant = Grant(
        install_id="test", attempt_id="attempt", request_id="req", generation=1, policy_epoch=0, writable=True
    )
    return repo, data, output, script, grant


@pytest.mark.parametrize(
    ("mode", "expected"),
    [
        ("accepted", None),
        ("environment", ErrorKind.ENVIRONMENT_MISSING),
        ("timeout", ErrorKind.TIMEOUT),
        ("syntax", ErrorKind.TEST_FAIL),
        ("passed", ErrorKind.TEST_FAIL),
        ("not_run", ErrorKind.TEST_FAIL),
        ("other_failed", ErrorKind.TEST_FAIL),
        ("missing", ErrorKind.ARTIFACT_INVALID),
        ("product", ErrorKind.SCOPE_VIOLATION),
        ("blocked", ErrorKind.TEST_FAIL),
        ("stopped", AdapterStopped),
    ],
)
def test_repro_confirmation_checks_receipt_and_patch(tmp_path, mode, expected):
    repo, data, output, script, grant = _case(tmp_path, mode)

    def checks(docker, source, **kwargs):
        assert kwargs["grant"].writable is False
        verify = Verify(
            scope=Scope.TASK,
            snapshot_id="snap",
            head_sha=source.sha,
            commands=(VerifyCommand(cmd="check", exit_code=1, duration_s=1.0, output_tail="measured"),),
            suites=(),
            passed=False,
        )
        if mode == "stopped":
            raise Cancelled()
        if mode == "blocked":
            raise CheckBlocked("revision_mismatch")
        if mode == "environment":
            return SuiteReceipt(verify=None, blocked="environment_missing")
        case = CaseResult(
            id="other" if mode == "not_run" else "case",
            status="passed" if mode == "passed" else "failed",
            duration=None,
            message=None,
            assertion=mode != "syntax",
        )
        cases = (case,)
        if mode == "other_failed":
            cases += (case.model_copy(update={"id": "other"}),)
        return SuiteReceipt(
            verify=verify,
            blocked=None,
            failures=(("unit", "timeout" if mode == "timeout" else "tests_failed"),),
            cases=(("unit", cases),),
        )

    def invoke():
        return confirm_repro(
            docker=None,
            clone=repo,
            stage_input=data,
            plan=SimpleNamespace(required_suites=("unit",)),
            scripts=(script,),
            grant=grant,
            output_dir=output,
            stop=lambda: False,
            checks=checks,
        )

    if mode == "stopped":
        with pytest.raises(AdapterStopped):
            invoke()
        assert not (output / "patch").exists()
        assert not (output / "repro.json").exists()
        return
    actual = invoke()
    assert actual == expected
    if expected is not None:
        assert not (output / "patch").exists()
        assert not (output / "repro.json").exists()
        return
    result = Repro.model_validate_json((output / "repro.json").read_bytes())
    import hashlib

    assert result.test_sha256 == hashlib.sha256(b"assert False\n").hexdigest()
    assert (result.exit_code, result.output_tail, result.failure_signature) == (1, "measured", "assertion")
    assert run_git(repo, "rev-parse", "refs/aegisflow/req/TASK-1/repro").strip()


def test_standalone_starts_at_base_without_dependency_handoff(tmp_path, monkeypatch):
    from aegisflow.execution.task_source import load_task_source

    def ceiling(engine, project, request):
        assert (project, request) == ("project", "req")
        return None

    monkeypatch.setattr("aegisflow.execution.task_source.load_ceiling", ceiling)
    task = SimpleNamespace(key="TASK-2", depends_on=("TASK-1",))
    data = SimpleNamespace(
        project_id="project", task_key="TASK-2", request_id="req", run_id="run", base_sha="a" * 40
    )
    snapshot = (SimpleNamespace(tasks=(task,)), {}, [], None)
    source = load_task_source(
        cast(Engine, None),
        cast(BlobStore, None),
        clone=tmp_path,
        stage_input=cast(StageInput, data),
        snapshot=snapshot,
        standalone=True,
    )
    assert source is not None
    assert source.start_sha == data.base_sha
    assert source.work_sha == data.base_sha
    assert not source.handoffs


def test_unknown_command_refuses_and_removes_outputs(tmp_path):
    output = tmp_path
    patch = output / "patch"
    repro_file = output / "repro.json"
    patch.write_bytes(b"patch")
    repro_file.write_text(
        Repro(
            test_id="case",
            file="tests/test_bug.py",
            test_sha256="a" * 64,
            command="unknown",
            exit_code=1,
            failure_signature="claim",
            output_tail="claim",
            failed_before_fix=True,
        ).model_dump_json()
    )
    result = confirm_repro(
        docker=None,
        clone=tmp_path,
        stage_input=None,
        plan=SimpleNamespace(required_suites=("unit",)),
        scripts=(),
        grant=None,
        output_dir=output,
        stop=lambda: False,
    )
    assert result == ErrorKind.ARTIFACT_INVALID
    assert not patch.exists() and not repro_file.exists()


def test_stop_removes_outputs(tmp_path):
    from aegisflow.execution.adapter import AdapterStopped

    (tmp_path / "patch").write_bytes(b"patch")
    (tmp_path / "repro.json").write_text("{}")
    with pytest.raises(AdapterStopped):
        confirm_repro(
            docker=None,
            clone=tmp_path,
            stage_input=None,
            plan=None,
            scripts=(),
            grant=None,
            output_dir=tmp_path,
            stop=lambda: True,
        )
    assert not (tmp_path / "patch").exists()
    assert not (tmp_path / "repro.json").exists()


@pytest.mark.parametrize("change", ["edit", "delete", "rename", "mode", "unrelated", "absent"])
def test_locked_repro_patch(tmp_path, change):
    import hashlib

    from aegisflow.delivery.git import apply_patch
    from aegisflow.quality.repro import repro_patch_unchanged

    repo = tmp_path / "repo"
    repo.mkdir()
    run_git(repo, "init", "--bare")
    empty = run_git(repo, "mktree", input=b"").decode().strip()
    add = (
        b"diff --git a/test_bug.py b/test_bug.py\n"
        b"new file mode 100644\n"
        b"--- /dev/null\n"
        b"+++ b/test_bug.py\n"
        b"@@ -0,0 +1 @@\n"
        b"+test\n"
    )
    start = empty if change == "absent" else apply_patch(repo, empty, add)
    patches = {
        "edit": (
            b"diff --git a/test_bug.py b/test_bug.py\n"
            b"--- a/test_bug.py\n"
            b"+++ b/test_bug.py\n"
            b"@@ -1 +1 @@\n"
            b"-test\n"
            b"+changed\n"
        ),
        "delete": (
            b"diff --git a/test_bug.py b/test_bug.py\n"
            b"deleted file mode 100644\n"
            b"--- a/test_bug.py\n"
            b"+++ /dev/null\n"
            b"@@ -1 +0,0 @@\n"
            b"-test\n"
        ),
        "mode": b"diff --git a/test_bug.py b/test_bug.py\nold mode 100644\nnew mode 100755\n",
        "rename": (
            b"diff --git a/test_bug.py b/test_other.py\n"
            b"similarity index 100%\n"
            b"rename from test_bug.py\n"
            b"rename to test_other.py\n"
        ),
        "unrelated": (
            b"diff --git a/other.py b/other.py\n"
            b"new file mode 100644\n"
            b"--- /dev/null\n"
            b"+++ b/other.py\n"
            b"@@ -0,0 +1 @@\n"
            b"+ok\n"
        ),
        "absent": (
            b"diff --git a/other.py b/other.py\n"
            b"new file mode 100644\n"
            b"--- /dev/null\n"
            b"+++ b/other.py\n"
            b"@@ -0,0 +1 @@\n"
            b"+ok\n"
        ),
    }
    repro = Repro(
        test_id="case",
        file="test_bug.py",
        test_sha256=hashlib.sha256(b"test\n").hexdigest(),
        command="check",
        exit_code=1,
        failure_signature="assertion",
        output_tail="",
        failed_before_fix=True,
    )
    assert repro_patch_unchanged(repo, start, patches[change], repro) == (change == "unrelated")


def test_locked_repro_allows_seed_added_since_start(tmp_path):
    import hashlib

    from aegisflow.delivery.git import apply_patch
    from aegisflow.quality.repro import repro_patch_unchanged

    repo = tmp_path / "repo"
    repo.mkdir()
    run_git(repo, "init", "--bare")
    start = run_git(repo, "mktree", input=b"").decode().strip()
    seed = (
        b"diff --git a/test_bug.py b/test_bug.py\nnew file mode 100644\n"
        b"--- /dev/null\n+++ b/test_bug.py\n@@ -0,0 +1 @@\n+test\n"
    )
    work = apply_patch(repo, start, seed)
    extra = (
        b"diff --git a/other.py b/other.py\nnew file mode 100644\n"
        b"--- /dev/null\n+++ b/other.py\n@@ -0,0 +1 @@\n+ok\n"
    )
    repro = Repro(
        test_id="case",
        file="test_bug.py",
        test_sha256=hashlib.sha256(b"test\n").hexdigest(),
        command="check",
        exit_code=1,
        failure_signature="assertion",
        output_tail="",
        failed_before_fix=True,
    )
    assert repro_patch_unchanged(repo, start, seed + extra, repro, work_sha=work)


@pytest.mark.parametrize(
    "blocked,reported",
    [
        ("dependencies_disabled", ["dependencies_disabled"]),
        ("lockfile_missing", ["lockfile_missing"]),
        ("dependencies_failed", ["dependencies_failed"]),
        ("dependencies_too_large", ["dependencies_too_large"]),
        ("lockfile_unsupported", ["lockfile_unsupported"]),
        ("environment_missing", []),
        ("image_missing", []),
    ],
)
def test_repro_checks_get_the_installer_and_name_a_package_problem(tmp_path, blocked, reported):
    repo, data, output, script, grant = _case(tmp_path)
    install, seen, codes = object(), {}, []

    def checks(docker, source, **kwargs):
        seen.update(kwargs)
        return SuiteReceipt(verify=None, blocked=blocked)

    result = confirm_repro(
        docker=None,
        clone=repo,
        stage_input=data,
        plan=SimpleNamespace(required_suites=("unit",)),
        scripts=(script,),
        grant=grant,
        output_dir=output,
        stop=lambda: False,
        checks=checks,
        install=install,
        packages_on=True,
        on_blocked=codes.append,
    )
    assert result == ErrorKind.ENVIRONMENT_MISSING
    assert seen["install"] is install and seen["packages_on"] is True
    assert codes == reported
    assert not (output / "patch").exists() and not (output / "repro.json").exists()
