from contextlib import nullcontext
from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast

import pytest

from aegisflow.contracts.entities import ErrorKind
from aegisflow.execution.checks import CheckOutcome
from aegisflow.execution.system_stages import SystemStages
from aegisflow.quality.scripts import load_commands

make_system = cast(Any, SystemStages)


def test_handles_only_deterministic_outputs(tmp_path):
    stages = make_system(
        None, None, SimpleNamespace(github="simulated", dependencies="off"), root=tmp_path, docker=None
    )
    assert stages.handles(frozenset({"verify"}))
    assert stages.handles(frozenset({"security"}))
    assert stages.handles(frozenset({"design_check", "screenshots"}))
    assert not stages.handles(frozenset({"design_check"}))
    assert not stages.handles(frozenset({"screenshots", "design_check", "other"}))
    assert not stages.handles(frozenset({"pr"}))
    assert not stages.handles(frozenset({"verify", "security"}))


def test_missing_scanner_blocks_without_fallback(tmp_path, monkeypatch):
    settings = SimpleNamespace(github="simulated", gitleaks_path=None, semgrep_venv=None)
    stages = make_system(None, None, settings, root=tmp_path, docker=None)
    monkeypatch.setattr("aegisflow.execution.system_stages.load_candidate", lambda *a, **k: object())
    result = stages.run(
        SimpleNamespace(), tmp_path, lambda: False, clone=tmp_path, outputs=frozenset({"security"})
    )
    assert result.error_kind == ErrorKind.SECURITY_BLOCKED
    assert not result.model_called
    assert not list(tmp_path.iterdir())


def decided(row):
    """Máy DB giả: quyết định PR gần nhất là `row`."""
    conn = SimpleNamespace(execute=lambda _: SimpleNamespace(first=lambda: row))
    return SimpleNamespace(connect=lambda: nullcontext(conn))


@pytest.mark.parametrize("impact_check", [True, False])
def test_verify_loads_plan_selected_source_and_trusted_commands(tmp_path, monkeypatch, impact_check):
    from aegisflow.execution import system_stages as module

    plan, source, candidate = object(), SimpleNamespace(work_sha="a" * 40), SimpleNamespace(head_sha="b" * 40)
    snapshot = (plan, (), (), None)
    calls = []
    queued = []
    monkeypatch.setattr(
        module, "queue_task_graph", lambda engine, data, sha, clone: queued.append(sha), raising=False
    )
    monkeypatch.setattr(module, "_snapshot", lambda *a: snapshot)
    monkeypatch.setattr(
        module, "load_task_source", lambda *a, **kw: calls.append(("source", kw["snapshot"])) or source
    )
    monkeypatch.setattr(
        module, "load_candidate", lambda *a, **kw: calls.append(("candidate", kw["snapshot"])) or candidate
    )
    monkeypatch.setattr(module, "load_scripts", lambda root: ())
    commands = load_commands(Path(__file__).resolve().parents[3])
    monkeypatch.setattr(module, "load_commands", lambda root: commands)
    seen = []

    def verify(**kwargs):
        seen.append(kwargs)
        return CheckOutcome(
            outputs={"verify.json": b"report"}, head_sha="c" * 40, error_kind=None, detail=None
        )

    engine = decided(None)
    stages = make_system(
        engine,
        None,
        SimpleNamespace(github="simulated", dependencies="off", impact_check=impact_check),
        root=tmp_path,
        docker=SimpleNamespace(install_id="install"),
        verify=verify,
    )
    for task_key in ("TASK-1", None):
        data = SimpleNamespace(
            task_key=task_key,
            attempt_id="attempt",
            project_id="project",
            request_id="request",
            generation=1,
            policy_epoch=2,
            workflow="small-change",
            manager_note=None,
            fresh_environment=False,
        )
        result = stages.run(data, tmp_path, lambda: False, clone=tmp_path, outputs=frozenset({"verify"}))
        assert result.head_sha == "c" * 40 and not result.model_called
        assert (tmp_path / "verify.json").read_bytes() == b"report"
    assert calls == [("source", snapshot), ("candidate", snapshot)]
    assert queued == [source.work_sha, candidate.head_sha]
    assert seen[0]["plan"] is plan and seen[0]["source"] is source and seen[0]["candidate"] is None
    assert seen[1]["plan"] is plan and seen[1]["source"] is None and seen[1]["candidate"] is candidate
    assert not seen[0]["grant"].writable
    assert seen[0]["command_checks"] == commands
    if impact_check:
        assert callable(seen[0]["impact"]) and callable(seen[0]["impact_finish"])
        assert callable(seen[1]["impact"]) and callable(seen[1]["impact_finish"])
    else:
        assert "impact" not in seen[0] and "impact_finish" not in seen[0]
        assert "impact" not in seen[1] and "impact_finish" not in seen[1]


def test_refactor_verify_keeps_base_cases(tmp_path, monkeypatch):
    from aegisflow.execution import system_stages as module

    monkeypatch.setattr(module, "_snapshot", lambda *a: (object(), (), (), None))
    monkeypatch.setattr(module, "load_candidate", lambda *a, **k: SimpleNamespace(head_sha="a" * 40))
    monkeypatch.setattr(module, "queue_task_graph", lambda *a: None)
    monkeypatch.setattr(module, "load_scripts", lambda root: ())
    monkeypatch.setattr(module, "load_commands", lambda root: ())
    seen = []

    def verify(**kwargs):
        seen.append(kwargs)
        return CheckOutcome(outputs={}, head_sha=None, error_kind=None, detail=None)

    stages = make_system(
        decided(None),
        None,
        SimpleNamespace(github="simulated", dependencies="off"),
        root=tmp_path,
        docker=SimpleNamespace(install_id="install"),
        verify=verify,
    )
    data = SimpleNamespace(
        task_key=None,
        workflow="refactor",
        project_id="project",
        artifacts={},
        attempt_id="attempt",
        request_id="request",
        generation=1,
        policy_epoch=0,
        manager_note=None,
        fresh_environment=False,
    )
    stages.run(data, tmp_path, lambda: False, clone=tmp_path, outputs=frozenset({"verify"}))
    assert seen[0]["keep_cases"] is True


def test_request_verify_stops_when_rejected_head_tree_matches(tmp_path, monkeypatch):
    from aegisflow.execution import system_stages as module

    engine = decided(SimpleNamespace(decision="rejected", head_sha="rejected-head"))
    monkeypatch.setattr(module, "_snapshot", lambda *args: (object(), (), (), None))
    monkeypatch.setattr(
        module, "load_candidate", lambda *args, **kwargs: SimpleNamespace(head_sha="candidate-head")
    )
    monkeypatch.setattr(module, "tree_sha", lambda clone, sha: "same-tree")
    monkeypatch.setattr(module, "load_scripts", lambda root: ())
    monkeypatch.setattr(module, "load_commands", lambda root: ())
    called = []
    stages = make_system(
        engine,
        None,
        SimpleNamespace(github="simulated", dependencies="off"),
        root=tmp_path,
        docker=SimpleNamespace(install_id="install"),
        verify=lambda **kwargs: called.append(True),
    )
    data = SimpleNamespace(
        workflow="small-change",
        task_key=None,
        project_id="project",
        request_id="request",
        attempt_id="attempt",
        generation=1,
        policy_epoch=0,
        manager_note=None,
        fresh_environment=False,
    )
    result = stages.run(data, tmp_path, lambda: False, clone=tmp_path, outputs=frozenset({"verify"}))
    assert result.error_kind == ErrorKind.STALE_REVISION
    assert not called and not list(tmp_path.iterdir())


def test_security_receives_candidate_and_scanner_configuration(tmp_path, monkeypatch):
    from aegisflow.execution import system_stages as module

    candidate, config = object(), object()
    monkeypatch.setattr(module, "load_candidate", lambda *a, **kw: candidate)
    monkeypatch.setattr(module, "load_checks", lambda root: config)
    monkeypatch.setattr(module.shutil, "which", lambda name: "/usr/bin/git")
    scanner = tmp_path / "scanner"
    scanner.touch()
    venv = tmp_path / "venv"
    venv.mkdir()
    settings = SimpleNamespace(github="simulated", gitleaks_path=scanner, semgrep_venv=venv)
    seen = []

    def security(**kwargs):
        seen.append(kwargs)
        return CheckOutcome(
            outputs={"security.json": b"report"}, head_sha="c" * 40, error_kind=None, detail=None
        )

    stages = make_system(
        None, None, settings, root=tmp_path, docker=SimpleNamespace(install_id="install"), security=security
    )
    data = SimpleNamespace(request_id="request", head_sha="c" * 40)
    result = stages.run(data, tmp_path, lambda: False, clone=tmp_path, outputs=frozenset({"security"}))
    assert result.head_sha == data.head_sha and seen[0]["candidate"] is candidate
    assert seen[0]["stage_input"] is data and seen[0]["checks_config"] is config
    assert (tmp_path / "security.json").read_bytes() == b"report"


def test_real_pr_uses_injected_transport_and_github(tmp_path):
    transport, github = object(), object()
    seen = []

    def open_pr(*args, **kwargs):
        seen.append(kwargs)
        return __import__("aegisflow.execution.adapter", fromlist=["StageResult"]).StageResult(
            model_called=False
        )

    settings = SimpleNamespace(github="real", data_dir=tmp_path)
    stages = make_system(
        None,
        None,
        settings,
        root=tmp_path,
        docker=None,
        transport_for=transport,
        github_for=github,
        open_pr=open_pr,
    )
    assert stages.handles(frozenset({"pr"}))
    stages.run(SimpleNamespace(), tmp_path, lambda: False, clone=tmp_path, outputs=frozenset({"pr"}))
    assert seen[0]["transport_for"] is transport and seen[0]["github_for"] is github


def test_delivery_errors_are_invalid_and_stop_propagates(tmp_path, monkeypatch):
    import pytest

    from aegisflow.delivery.candidate import DeliveryRejected
    from aegisflow.delivery.git import GitFailed
    from aegisflow.execution import system_stages as module
    from aegisflow.execution.adapter import AdapterStopped
    from aegisflow.orchestration.commit import LeaseLost

    stages = make_system(
        None, None, SimpleNamespace(github="simulated", dependencies="off"), root=tmp_path, docker=None
    )
    for exception in (
        DeliveryRejected("dependency_invalid"),
        GitFailed("patch_conflict"),
        AdapterStopped(),
        LeaseLost("lease_lost"),
    ):

        def fail(*args, error=exception, **kwargs):
            raise error

        monkeypatch.setattr(module, "load_candidate", fail)
        if isinstance(exception, (AdapterStopped, LeaseLost)):
            with pytest.raises(type(exception)):
                stages.run(
                    SimpleNamespace(),
                    tmp_path,
                    lambda: False,
                    clone=tmp_path,
                    outputs=frozenset({"security"}),
                )
        else:
            result = stages.run(
                SimpleNamespace(), tmp_path, lambda: False, clone=tmp_path, outputs=frozenset({"security"})
            )
            assert result.error_kind == ErrorKind.ARTIFACT_INVALID


def test_security_rejects_candidate_that_differs_from_request_head(tmp_path, monkeypatch):
    from aegisflow.execution import system_stages as module

    monkeypatch.setattr(module, "load_candidate", lambda *args, **kwargs: SimpleNamespace(head_sha="c" * 40))
    monkeypatch.setattr(module, "load_checks", lambda root: object())
    monkeypatch.setattr(module.shutil, "which", lambda name: "/usr/bin/git")
    scanner = tmp_path / "scanner"
    scanner.touch()
    venv = tmp_path / "venv"
    venv.mkdir()
    settings = SimpleNamespace(github="simulated", gitleaks_path=scanner, semgrep_venv=venv)
    stages = make_system(None, None, settings, root=tmp_path, docker=SimpleNamespace(install_id="install"))
    result = stages.run(
        SimpleNamespace(task_key=None, head_sha="b" * 40, request_id="request"),
        tmp_path,
        lambda: False,
        clone=tmp_path,
        outputs=frozenset({"security"}),
    )
    assert result.error_kind == ErrorKind.STALE_REVISION
    assert not (tmp_path / "security.json").exists()


def test_bugfix_task_requires_repro_before_verify(tmp_path, monkeypatch):
    from aegisflow.execution import system_stages as module

    monkeypatch.setattr(module, "_snapshot", lambda *a: (object(), (), (), None))
    stages = make_system(
        None, None, SimpleNamespace(github="simulated", dependencies="off"), root=tmp_path, docker=None
    )
    data = SimpleNamespace(workflow="bugfix", task_key="TASK-1", artifacts={})
    result = stages.run(data, tmp_path, lambda: False, clone=tmp_path, outputs=frozenset({"verify"}))
    assert result.error_kind == ErrorKind.ENVIRONMENT_MISSING


def test_request_verify_loads_each_current_accepted_repro(request, tmp_path, monkeypatch):
    import json

    from sqlalchemy import update

    from aegisflow.contracts.artifacts import Repro
    from aegisflow.db import tables as t
    from aegisflow.execution import system_stages as module

    f = request.getfixturevalue("_source_fixture")

    def repro(case):
        return Repro(
            test_id=case,
            file="test_bug.py",
            test_sha256="a" * 64,
            command="check",
            exit_code=1,
            failure_signature="assertion",
            output_tail="",
            failed_before_fix=True,
        )

    for key, case, reason in (
        ("TASK-1", "first", None),
        ("TASK-2", "second", None),
        ("TASK-2", "obsolete", "superseded"),
    ):
        value = repro(case)
        payload = value.model_dump_json().encode()
        digest = f.add(key, "repro", payload, reason=reason)
        with f.engine.begin() as conn:
            conn.execute(
                update(t.artifact)
                .where(t.artifact.c.blob_sha256 == digest)
                .values(content=json.loads(payload))
            )
    plan = SimpleNamespace(tasks=(SimpleNamespace(key="TASK-1"), SimpleNamespace(key="TASK-2")))
    monkeypatch.setattr(module, "_snapshot", lambda *a: (plan, (), (), None))
    monkeypatch.setattr(module, "load_candidate", lambda *a, **k: SimpleNamespace(head_sha="a" * 40))
    monkeypatch.setattr(module, "queue_task_graph", lambda *a: None)
    monkeypatch.setattr(module, "load_scripts", lambda *a: ())
    monkeypatch.setattr(module, "load_commands", lambda *a: ())
    seen = []

    def verify(**kw):
        seen.extend(kw["repros"])
        return CheckOutcome(outputs={}, head_sha=None, error_kind=None, detail=None)

    stages = make_system(
        f.engine,
        f.store,
        SimpleNamespace(github="simulated", dependencies="off"),
        root=tmp_path,
        docker=SimpleNamespace(install_id="test"),
        verify=verify,
    )
    data = SimpleNamespace(
        workflow="bugfix",
        task_key=None,
        project_id=f.data.project_id,
        request_id=f.data.request_id,
        plan_version=1,
        attempt_id="attempt",
        generation=1,
        policy_epoch=0,
        manager_note=None,
        fresh_environment=False,
    )
    result = stages.run(data, tmp_path, lambda: False, clone=f.repo, outputs=frozenset({"verify"}))
    assert result.error_kind is None
    assert [item.test_id for item in seen] == ["first", "second"]


from tests.orchestration.test_task_source import source_fixture as _source_fixture  # noqa: E402,F401


def test_bugfix_task_passes_repro_to_verify(tmp_path, monkeypatch):
    from aegisflow.contracts.artifacts import Repro
    from aegisflow.execution import system_stages as module

    repro = Repro(
        test_id="case",
        file="test_bug.py",
        test_sha256="a" * 64,
        command="check",
        exit_code=1,
        failure_signature="assertion",
        output_tail="",
        failed_before_fix=True,
    )
    monkeypatch.setattr(module, "_snapshot", lambda *a: (object(), (), (), None))
    monkeypatch.setattr(module, "load_task_source", lambda *a, **kw: SimpleNamespace(work_sha="a" * 40))
    monkeypatch.setattr(module, "load_scripts", lambda *a: ())
    monkeypatch.setattr(module, "load_commands", lambda *a: ())
    seen = []

    def verify(**kw):
        seen.extend(kw["repros"])
        return CheckOutcome(outputs={}, head_sha=None, error_kind=None, detail=None)

    stages = make_system(
        None,
        None,
        SimpleNamespace(github="simulated", dependencies="off"),
        root=tmp_path,
        docker=SimpleNamespace(install_id="test"),
        verify=verify,
    )
    data = SimpleNamespace(
        workflow="bugfix",
        task_key="TASK-1",
        artifacts={"repro": SimpleNamespace(content=repro.model_dump_json().encode())},
        attempt_id="attempt",
        request_id="request",
        generation=1,
        policy_epoch=0,
        manager_note=None,
        fresh_environment=False,
    )
    assert (
        stages.run(data, tmp_path, lambda: False, clone=tmp_path, outputs=frozenset({"verify"})).error_kind
        is None
    )
    assert seen == [repro]


@pytest.mark.parametrize("setting", ["on", "off"])
def test_verify_installs_for_this_attempt_only_when_the_setting_is_on(tmp_path, monkeypatch, setting):
    from aegisflow.execution import stage_runtime
    from aegisflow.execution import system_stages as module

    monkeypatch.setattr(module, "_snapshot", lambda *a: (object(), (), (), None))
    monkeypatch.setattr(module, "load_task_source", lambda *a, **kw: SimpleNamespace(work_sha="a" * 40))
    monkeypatch.setattr(module, "load_scripts", lambda *a: ())
    monkeypatch.setattr(module, "load_commands", lambda *a: ())
    installs = []
    monkeypatch.setattr(
        module,
        "dependencies_installer",
        lambda settings, owner: stage_runtime.dependencies_installer(
            settings, owner, lambda *a, **kw: installs.append(kw)
        ),
    )

    def verify(**kw):
        kw["install"](kw["docker"], object(), deadline_s=5)
        assert kw["packages_on"] is (setting == "on")
        return CheckOutcome(
            outputs={},
            head_sha=None,
            error_kind=ErrorKind.ENVIRONMENT_MISSING,
            detail="dependencies_disabled" if setting == "off" else "suite_unknown:unit",
        )

    stages = make_system(
        None,
        None,
        SimpleNamespace(github="simulated", dependencies=setting),
        root=tmp_path,
        docker=SimpleNamespace(install_id="test"),
        verify=verify,
    )
    data = SimpleNamespace(
        workflow="small-change",
        task_key="TASK-1",
        attempt_id="attempt",
        request_id="request",
        generation=1,
        policy_epoch=0,
        manager_note=None,
        fresh_environment=False,
    )
    result = stages.run(data, tmp_path, lambda: False, clone=tmp_path, outputs=frozenset({"verify"}))
    assert installs[0]["enabled"] is (setting == "on") and installs[0]["request_id"] == "attempt"
    assert result.error_kind == ErrorKind.ENVIRONMENT_MISSING
    assert result.block_reason == ("dependencies_disabled" if setting == "off" else None)


def test_no_suite_reason_is_forwarded_to_request(tmp_path, monkeypatch):
    from aegisflow.execution import system_stages as module

    monkeypatch.setattr(module, "_snapshot", lambda *a: (object(), (), (), None))
    monkeypatch.setattr(module, "load_task_source", lambda *a, **kw: SimpleNamespace(work_sha="a" * 40))
    monkeypatch.setattr(module, "load_scripts", lambda *a: ())
    monkeypatch.setattr(module, "load_commands", lambda *a: ())
    stages = make_system(
        None,
        None,
        SimpleNamespace(github="simulated", dependencies="off"),
        root=tmp_path,
        docker=SimpleNamespace(install_id="test"),
        verify=lambda **kw: CheckOutcome(
            outputs={}, head_sha=None, error_kind=ErrorKind.ENVIRONMENT_MISSING, detail="no_test_suite"
        ),
    )
    data = SimpleNamespace(
        workflow="small-change",
        task_key="TASK-1",
        attempt_id="attempt",
        request_id="request",
        generation=1,
        policy_epoch=0,
        manager_note=None,
        fresh_environment=False,
    )
    result = stages.run(data, tmp_path, lambda: False, clone=tmp_path, outputs=frozenset({"verify"}))
    assert result.error_kind == ErrorKind.ENVIRONMENT_MISSING
    assert result.block_reason == "no_test_suite"


@pytest.mark.parametrize("fresh", [False, True])
def test_manager_environment_reaches_verify_installer(tmp_path, monkeypatch, fresh):
    from aegisflow.execution import stage_runtime
    from aegisflow.execution import system_stages as module

    monkeypatch.setattr(module, "_snapshot", lambda *a: (object(), (), (), None))
    source = SimpleNamespace(work_sha="a" * 40)
    monkeypatch.setattr(module, "load_task_source", lambda *a, **kw: source)
    monkeypatch.setattr(module, "load_scripts", lambda *a: ())
    monkeypatch.setattr(module, "load_commands", lambda *a: ())
    installs = []
    monkeypatch.setattr(
        module,
        "dependencies_installer",
        lambda settings, owner, **kw: stage_runtime.dependencies_installer(
            settings, owner, lambda *a, **values: installs.append(values), **kw
        ),
    )

    def verify(**kw):
        assert kw["source"] is source
        kw["install"](kw["docker"], object(), deadline_s=5)
        return CheckOutcome(outputs={}, head_sha=None, error_kind=None, detail=None)

    stages = make_system(
        None,
        None,
        SimpleNamespace(github="simulated", dependencies="on"),
        root=tmp_path,
        docker=SimpleNamespace(install_id="test"),
        verify=verify,
    )
    data = SimpleNamespace(
        workflow="small-change",
        task_key="TASK-1",
        attempt_id="attempt",
        request_id="request",
        generation=1,
        policy_epoch=0,
        fresh_environment=fresh,
        manager_note=None,
    )
    assert (
        stages.run(data, tmp_path, lambda: False, clone=tmp_path, outputs=frozenset({"verify"})).error_kind
        is None
    )
    assert installs[0].get("fresh", False) is fresh


def test_dependent_graphs_wait_for_passing_verify_report():
    from aegisflow.execution.system_stages import _verify_passed

    failed = b'{"scope":"task","snapshot_id":"snapshot","commands":[],"suites":[],"passed":false}'
    passed = (
        b'{"scope":"task","snapshot_id":"snapshot","commands":[{"cmd":"test","exit_code":0,'
        b'"duration_s":1,"output_tail":""}],"suites":[{"id":"unit","executed":1,"passed":1,'
        b'"failed":0,"skipped":0,"test_ids":["test_ok"]}],"passed":true}'
    )
    assert not _verify_passed(
        CheckOutcome(outputs={"verify.json": failed}, head_sha=None, error_kind=None, detail=None)
    )
    assert _verify_passed(
        CheckOutcome(outputs={"verify.json": passed}, head_sha=None, error_kind=None, detail=None)
    )
    assert not _verify_passed(
        CheckOutcome(outputs={"verify.json": b"invalid"}, head_sha=None, error_kind=None, detail=None)
    )
