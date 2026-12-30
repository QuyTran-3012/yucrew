from types import SimpleNamespace
from typing import Any, cast

from aegisflow.api.artifacts import ArtifactScope
from aegisflow.api.blobs import BlobStore
from aegisflow.contracts.artifacts import DesignCheck
from aegisflow.contracts.entities import ErrorKind
from aegisflow.db import tables as t
from aegisflow.design.checks import DesignRun
from aegisflow.execution.checks import CheckOutcome
from aegisflow.orchestration.commit import prepare_outputs
from tests.design.test_baselines import png
from tests.orchestration.design_stage_support import _invoke, _passed_run, _stage_data


def test_design_stage_passes_real_dependency_installer_arguments(monkeypatch, tmp_path):
    from aegisflow.execution import stage_runtime
    from aegisflow.runtime.dependencies import NPM_REGISTRY
    from aegisflow.runtime.network import NetworkPool
    from aegisflow.runtime.sandbox import Limits

    calls = []
    expected = object()

    def install(*args, **kwargs):
        calls.append((args, kwargs))
        return expected

    settings = SimpleNamespace(dependencies="on")
    installer = stage_runtime.dependencies_installer(cast(Any, settings), "request", install)
    docker, snapshot = SimpleNamespace(install_id="install"), object()
    assert installer(docker, snapshot, deadline_s=12) is expected
    assert calls[0][1] == {
        "enabled": True,
        "request_id": "request",
        "registry": NPM_REGISTRY,
        "pool": calls[0][1]["pool"],
        "limits": calls[0][1]["limits"],
        "deadline_s": 12,
    }
    assert calls[0][0] == (docker, snapshot)
    assert isinstance(calls[0][1]["pool"], NetworkPool)
    assert isinstance(calls[0][1]["limits"], Limits)


def test_design_stage_dependency_installer_is_disabled_when_setting_is_off(monkeypatch):
    from aegisflow.execution import stage_runtime

    seen = []
    installer = stage_runtime.dependencies_installer(
        cast(Any, SimpleNamespace(dependencies="off")), "request", lambda *args, **kwargs: seen.append(kwargs)
    )
    installer(object(), object(), deadline_s=5)
    assert seen[0]["enabled"] is False


def test_design_stage_writes_baseline_and_preparable_outputs(
    db, engine, make_project, make_request, bind_repository, tmp_path, monkeypatch
):
    from sqlalchemy import select

    project = make_project("design-stage")
    request = make_request(project)
    bind_repository(project)
    store = BlobStore(tmp_path / "store")
    registry, data, _ = _stage_data(engine, project, request, store)
    output = tmp_path / "output"
    output.mkdir()
    result = _invoke(
        engine,
        store,
        registry,
        data,
        tmp_path,
        output,
        lambda **_: _passed_run(png()),
        monkeypatch=monkeypatch,
    )
    assert result.error_kind is None
    check = DesignCheck.model_validate_json((output / "design_check.json").read_bytes())
    baseline = db.execute(
        select(t.ui_baseline).where(
            t.ui_baseline.c.project_id == project, t.ui_baseline.c.request_id == request
        )
    ).one()
    assert baseline.source == "design" and check.baseline_digest == baseline.digest
    assert {path.name for path in output.iterdir()} == {"design_check.json", "screenshots"}
    stage = registry.stages[data.stage_id]
    prepared = prepare_outputs(
        store,
        ArtifactScope(
            output_dir=output,
            project_id=project,
            request_id=request,
            stage_run_id=data.run_id,
            attempt_id=data.attempt_id,
            task_id=None,
            kind="design_check",
            base_sha=data.base_sha,
            head_sha=None,
            snapshot_id="snapshot",
        ),
        stage,
        "feature",
        output,
    )
    assert {item.ref.kind for item in prepared} == {"design_check", "screenshots"}


def test_design_stage_failed_check_does_not_create_baseline(
    db, engine, make_project, make_request, bind_repository, tmp_path, monkeypatch
):
    from sqlalchemy import func, select

    project = make_project("design-failed")
    request = make_request(project)
    bind_repository(project)
    store = BlobStore(tmp_path / "store")
    registry, data, _ = _stage_data(engine, project, request, store)
    output = tmp_path / "output"
    output.mkdir()
    failed = _passed_run(png())
    failed = failed.__class__(
        outcome=failed.outcome.model_copy(
            update={
                "outputs": {
                    "design_check.json": DesignCheck(
                        hardcoded_values=(), axe=(), console_errors=("failed",), screenshots=(), passed=False
                    )
                    .model_dump_json()
                    .encode(),
                    "screenshots": b"packed",
                }
            }
        ),
        check=DesignCheck(
            hardcoded_values=(), axe=(), console_errors=("failed",), screenshots=(), passed=False
        ),
        images={},
        environment=None,
    )
    result = _invoke(
        engine, store, registry, data, tmp_path, output, lambda **_: failed, monkeypatch=monkeypatch
    )
    assert result.error_kind is None
    check = DesignCheck.model_validate_json((output / "design_check.json").read_bytes())
    assert check.baseline_digest is None
    assert db.scalar(select(func.count()).select_from(t.ui_baseline)) == 0


def test_environment_missing_check_has_empty_digest_and_no_baseline(
    db, engine, make_project, make_request, bind_repository, tmp_path, monkeypatch
):
    from sqlalchemy import func, select

    project = make_project("design-environment")
    request = make_request(project, status="running")
    bind_repository(project)
    store = BlobStore(tmp_path / "store")
    registry, data, _ = _stage_data(engine, project, request, store)
    output = tmp_path / "output"
    output.mkdir()
    check = DesignCheck(hardcoded_values=(), axe=(), console_errors=(), screenshots=(), passed=False)
    failed = DesignRun(
        outcome=CheckOutcome(
            outputs={"design_check.json": check.model_dump_json().encode(), "screenshots": b"packed"},
            head_sha=None,
            error_kind=ErrorKind.ENVIRONMENT_MISSING,
            detail="app_missing",
        ),
        check=None,
        images={},
        environment=None,
    )
    result = _invoke(
        engine,
        store,
        registry,
        data,
        tmp_path,
        output,
        lambda **_: failed,
        monkeypatch=monkeypatch,
    )
    assert result.error_kind == ErrorKind.ENVIRONMENT_MISSING
    assert (
        DesignCheck.model_validate_json((output / "design_check.json").read_bytes()).baseline_digest is None
    )
    assert db.scalar(select(func.count()).select_from(t.ui_baseline)) == 0
