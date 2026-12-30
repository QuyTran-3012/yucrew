from datetime import UTC, datetime

import pytest

from aegisflow.api.blobs import BlobStore
from aegisflow.contracts.artifacts import DesignCheck
from aegisflow.contracts.entities import ErrorKind
from aegisflow.db import tables as t
from aegisflow.design.errors import DesignRejected
from tests.design.test_baselines import png
from tests.orchestration.design_stage_support import _invoke, _passed_run, _stage_data


def test_same_patch_reuses_commit_time_and_baseline(
    db, engine, make_project, make_request, bind_repository, tmp_path, monkeypatch
):
    from sqlalchemy import func, select

    project = make_project("design-repeat")
    request = make_request(project, status="running")
    bind_repository(project)
    store = BlobStore(tmp_path / "store")
    registry, data, _ = _stage_data(engine, project, request, store)
    calls = []

    def commit(*args, **kwargs):
        calls.append(kwargs["at"])
        return "c" * 40, None

    digests = []
    for name in ("one", "two"):
        output = tmp_path / name
        output.mkdir()
        _invoke(
            engine,
            store,
            registry,
            data,
            tmp_path,
            output,
            lambda **_: _passed_run(png()),
            monkeypatch=monkeypatch,
            commit=commit,
        )
        digests.append(
            DesignCheck.model_validate_json((output / "design_check.json").read_bytes()).baseline_digest
        )
    assert calls == [datetime(2026, 12, 24, tzinfo=UTC)] * 2
    assert digests[0] == digests[1]
    assert db.scalar(select(func.count()).select_from(t.ui_baseline)) == 1


def test_missing_ui_config_is_environment_missing(
    db, engine, make_project, make_request, bind_repository, tmp_path, monkeypatch
):
    project = make_project("design-no-config")
    request = make_request(project, status="running")
    bind_repository(project)
    store = BlobStore(tmp_path / "store")
    registry, data, _ = _stage_data(engine, project, request, store)
    output = tmp_path / "output"
    output.mkdir()
    calls = []
    result = _invoke(
        engine,
        store,
        registry,
        data,
        tmp_path,
        output,
        lambda **kwargs: calls.append(kwargs),
        monkeypatch=monkeypatch,
        ui=None,
    )
    assert result.error_kind == ErrorKind.ENVIRONMENT_MISSING
    assert calls == []


def test_design_stage_loads_ui_config_for_its_own_binding(
    db, engine, make_project, make_request, bind_repository, tmp_path, monkeypatch
):
    other_project = make_project("design-other-binding")
    bind_repository(other_project)
    project = make_project("design-own-binding")
    request = make_request(project, status="running")
    binding = bind_repository(project)
    store = BlobStore(tmp_path / "store")
    registry, data, _ = _stage_data(engine, project, request, store)
    output = tmp_path / "output"
    output.mkdir()
    loaded = []
    _invoke(
        engine,
        store,
        registry,
        data,
        tmp_path,
        output,
        lambda **_: _passed_run(png()),
        monkeypatch=monkeypatch,
        ui=lambda _root, binding_id: loaded.append(binding_id) or object(),
    )
    assert loaded == [binding]


def test_ui_config_rejection_is_environment_missing(
    db, engine, make_project, make_request, bind_repository, tmp_path, monkeypatch
):
    project = make_project("design-bad-config")
    request = make_request(project, status="running")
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
        lambda **_: None,
        monkeypatch=monkeypatch,
        ui=DesignRejected("ui_config_invalid"),
    )
    assert result.error_kind == ErrorKind.ENVIRONMENT_MISSING


def test_design_rejections_map_to_stage_errors(
    db, engine, make_project, make_request, bind_repository, tmp_path, monkeypatch
):
    project = make_project("design-errors")
    request = make_request(project, status="running")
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
        lambda **_: None,
        monkeypatch=monkeypatch,
        commit=lambda *args, **kwargs: (_ for _ in ()).throw(DesignRejected("patch_conflict")),
    )
    assert result.error_kind == ErrorKind.ARTIFACT_INVALID


@pytest.mark.parametrize("target", ["prepare_baseline", "insert_baseline"])
def test_baseline_rejections_are_artifact_invalid(
    db, engine, make_project, make_request, bind_repository, tmp_path, monkeypatch, target
):
    from aegisflow.execution import design_stage

    project = make_project("design-baseline-error")
    request = make_request(project, status="running")
    bind_repository(project)
    store = BlobStore(tmp_path / "store")
    registry, data, _ = _stage_data(engine, project, request, store)
    output = tmp_path / "output"
    output.mkdir()
    monkeypatch.setattr(
        design_stage,
        target,
        lambda *args, **kwargs: (_ for _ in ()).throw(DesignRejected("baseline_invalid")),
    )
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
    assert result.error_kind == ErrorKind.ARTIFACT_INVALID
    assert list(output.iterdir()) == []
