import json
from types import SimpleNamespace
from typing import Any, cast

import pytest

from aegisflow.api.blobs import BlobStore
from aegisflow.contracts.artifacts import Plan, digest_of, parse_artifact
from aegisflow.contracts.entities import ErrorKind
from aegisflow.db import tables as t
from aegisflow.design.baselines import insert_baseline, prepare_baseline
from aegisflow.execution.adapter import AdapterStopped
from aegisflow.execution.base_capture_stage import run_base_capture_stage
from aegisflow.orchestration.outputs import file_name
from tests.design.test_baselines import environment, key, png
from tests.orchestration.design_stage_support import _stage_data


def plan_data():
    return {
        "version": 1,
        "digest": "0" * 64,
        "base_sha": "a" * 40,
        "workflow": "refactor",
        "acceptance_digest": "b" * 64,
        "config_digest": "c" * 64,
        "baseline_digest": None,
        "tasks": [
            {
                "key": "TASK-1",
                "title": "UI",
                "goal": "UI",
                "allowed_files": ["src/**/*.ts"],
                "depends_on": [],
                "tests": [],
                "criteria": ["AC-1"],
                "touches_ui": True,
                "touches_backend": False,
                "risk": "low",
                "ui": {"routes": ["/"], "states": ["success"], "new_components": [], "preview_files": []},
                "skills": [],
            }
        ],
        "required_suites": [],
        "missing_skills": [],
        "suggested_type": None,
    }


class Engine:
    def __init__(self, active=True):
        self.active = active

    def connect(self):
        return self

    def begin(self):
        return self

    def __enter__(self):
        return self

    def __exit__(self, *_args):
        return False

    def execute(self, _query):
        return SimpleNamespace(scalar_one_or_none=lambda: "binding")


def stage_data():
    return SimpleNamespace(
        project_id="project",
        request_id="request",
        attempt_id="attempt",
        generation=1,
        policy_epoch=0,
        run_id="run",
        workflow="refactor",
        stage_id="plan",
        touches_ui=True,
        manager_note=None,
        fresh_environment=False,
        base_sha="a" * 40,
    )


def test_capture_stage_sets_worker_digest_and_leaves_plan_markdown(tmp_path, monkeypatch):
    from aegisflow.execution import base_capture_stage as module

    output = tmp_path / "out"
    output.mkdir()
    plan_path = output / file_name("plan")
    plan_path.write_text(json.dumps(plan_data()))
    (output / file_name("plan_md")).write_text("Plan")
    seen = []
    monkeypatch.setattr(module, "load_ui", lambda *_args: object())
    monkeypatch.setattr(module, "build_pack", lambda *_args: object())
    monkeypatch.setattr(module, "fence", lambda *_args: object())
    monkeypatch.setattr(module, "dependencies_installer", lambda *_args: object())
    monkeypatch.setattr(module, "prepare_baseline", lambda *_args, **kwargs: SimpleNamespace())
    monkeypatch.setattr(module, "insert_baseline", lambda *_args, **kwargs: SimpleNamespace(digest="d" * 64))

    def capture(**kwargs):
        seen.append(kwargs["base_sha"])
        return SimpleNamespace(
            error_kind=None, environment=object(), images={"image-key": b"image"}, detail=None
        )

    result = cast(Any, run_base_capture_stage)(
        Engine(),
        object(),
        SimpleNamespace(browser_tools=lambda: object(), data_dir=tmp_path),
        root=tmp_path,
        docker=SimpleNamespace(install_id="install"),
        stage_input=stage_data(),
        output_dir=output,
        stop=lambda: False,
        clone=tmp_path,
        registry=SimpleNamespace(),
        context_config=SimpleNamespace(digest="e" * 64),
        capture=capture,
    )
    plan = parse_artifact("plan", plan_path.read_bytes())
    assert result is None and seen == ["a" * 40]
    assert isinstance(plan, Plan) and plan.baseline_digest == "d" * 64
    assert plan.digest == digest_of(plan, {"digest"})
    assert (output / file_name("plan_md")).read_text() == "Plan"


def test_lost_lease_removes_uncaptured_plan(tmp_path, monkeypatch):
    from aegisflow.execution import base_capture_stage as module

    output = tmp_path / "out"
    output.mkdir()
    plan_path = output / file_name("plan")
    plan_path.write_text(json.dumps(plan_data()))
    monkeypatch.setattr(module, "load_ui", lambda *_args: object())
    monkeypatch.setattr(module, "build_pack", lambda *_args: object())
    monkeypatch.setattr(module, "fence", lambda *_args: None)
    monkeypatch.setattr(module, "dependencies_installer", lambda *_args: object())
    monkeypatch.setattr(module, "prepare_baseline", lambda *_args, **kwargs: SimpleNamespace())
    monkeypatch.setattr(
        module, "insert_baseline", lambda *_args, **kwargs: (_ for _ in ()).throw(AssertionError())
    )
    result = cast(Any, run_base_capture_stage)(
        Engine(),
        object(),
        SimpleNamespace(browser_tools=lambda: object(), data_dir=tmp_path),
        root=tmp_path,
        docker=SimpleNamespace(install_id="install"),
        stage_input=stage_data(),
        output_dir=output,
        stop=lambda: False,
        clone=tmp_path,
        registry=SimpleNamespace(),
        context_config=SimpleNamespace(digest="e" * 64),
        capture=lambda **_kwargs: SimpleNamespace(error_kind=None, environment=object(), images={"x": b"x"}),
    )
    assert result == ErrorKind.STALE_REVISION and not plan_path.exists()


def test_real_lease_store_and_database_insert_base_baseline(
    db, engine, make_project, make_request, bind_repository, tmp_path, monkeypatch
):
    from sqlalchemy import select

    from aegisflow.execution import base_capture_stage as module

    project = make_project("base-capture-real")
    request = make_request(project)
    bind_repository(project)
    store = BlobStore(tmp_path / "store")
    registry, data, _ = _stage_data(engine, project, request, store)
    data = data.model_copy(update={"workflow": "refactor", "touches_ui": True})
    output = tmp_path / "output-real"
    output.mkdir()
    raw_plan = plan_data()
    from aegisflow.context.outputs import refresh_digest, serialize_completed_output

    (output / file_name("plan")).write_bytes(
        serialize_completed_output("plan", refresh_digest("plan", raw_plan))
    )
    (output / file_name("plan_md")).write_text("Plan")
    config, tools = object(), object()
    monkeypatch.setattr(module, "load_ui", lambda *_args: config)
    monkeypatch.setattr(module, "build_pack", lambda *_args: object())
    monkeypatch.setattr(module, "dependencies_installer", lambda *_args: object())
    monkeypatch.setattr(module, "prepare_baseline", prepare_baseline)
    monkeypatch.setattr(module, "insert_baseline", insert_baseline)
    capture_env = environment()
    image_key = key()

    def capture(**_kwargs):
        return SimpleNamespace(
            error_kind=None, environment=capture_env, images={image_key: png()}, detail=None
        )

    result = cast(Any, run_base_capture_stage)(
        engine,
        store,
        SimpleNamespace(browser_tools=lambda: tools, data_dir=tmp_path),
        root=tmp_path,
        docker=SimpleNamespace(install_id="install"),
        stage_input=data,
        output_dir=output,
        stop=lambda: False,
        clone=tmp_path,
        registry=registry,
        context_config=SimpleNamespace(digest="e" * 64),
        capture=capture,
    )
    with engine.connect() as conn:
        row = conn.execute(
            select(t.ui_baseline).where(
                t.ui_baseline.c.project_id == project, t.ui_baseline.c.request_id == request
            )
        ).one()
    plan = parse_artifact("plan", (output / file_name("plan")).read_bytes())
    assert result is None
    assert row.source == "base"
    assert isinstance(plan, Plan) and plan.baseline_digest == row.digest
    assert (output / file_name("plan_md")).read_text() == "Plan"

    first_bytes = (output / file_name("plan")).read_bytes()
    for version, base in ((2, data.base_sha), (3, "f" * 40)):
        revised = dict(raw_plan, version=version, base_sha=base)
        (output / file_name("plan")).write_bytes(
            serialize_completed_output("plan", refresh_digest("plan", revised))
        )
        updated = data.model_copy(update={"base_sha": base})
        assert (
            cast(Any, run_base_capture_stage)(
                engine,
                store,
                SimpleNamespace(browser_tools=lambda: tools, data_dir=tmp_path),
                root=tmp_path,
                docker=SimpleNamespace(install_id="install"),
                stage_input=updated,
                output_dir=output,
                stop=lambda: False,
                clone=tmp_path,
                registry=registry,
                context_config=SimpleNamespace(digest="e" * 64),
                capture=capture,
            )
            is None
        )
        current = parse_artifact("plan", (output / file_name("plan")).read_bytes())
        assert isinstance(current, Plan)
        assert (current.baseline_digest == row.digest) == (version == 2)
    with engine.connect() as conn:
        rows = conn.execute(select(t.ui_baseline).where(t.ui_baseline.c.request_id == request)).all()
    assert len(rows) == 2
    first_plan = parse_artifact("plan", first_bytes)
    assert isinstance(first_plan, Plan) and first_plan.baseline_digest == row.digest


def test_expired_budget_removes_plan_without_capture(tmp_path):
    output = tmp_path / "expired"
    output.mkdir()
    path = output / file_name("plan")
    path.write_text(json.dumps(plan_data()))

    def forbidden(**_kwargs):
        raise AssertionError("capture called")

    result = cast(Any, run_base_capture_stage)(
        Engine(),
        object(),
        object(),
        root=tmp_path,
        docker=None,
        stage_input=stage_data(),
        output_dir=output,
        stop=lambda: False,
        clone=tmp_path,
        registry=object(),
        context_config=object(),
        deadline_s=0,
        capture=forbidden,
    )
    assert result == ErrorKind.ENVIRONMENT_MISSING
    assert not path.exists()


@pytest.mark.parametrize("case", ["lost_lease", "store_full", "stopped"])
def test_failed_capture_leaves_no_plan_and_no_baseline(
    db, engine, make_project, make_request, bind_repository, tmp_path, monkeypatch, case
):
    from sqlalchemy import select

    from aegisflow.execution import base_capture_stage as module

    project = make_project("base-capture-" + case.replace("_", "-"))
    request = make_request(project)
    bind_repository(project)
    store = BlobStore(tmp_path / "store")
    registry, data, _ = _stage_data(engine, project, request, store)
    data = data.model_copy(update={"workflow": "refactor", "touches_ui": True})
    if case == "lost_lease":
        data = data.model_copy(update={"generation": data.generation + 1})
    path = tmp_path / file_name("plan")
    path.write_text(json.dumps(plan_data()))
    monkeypatch.setattr(module, "load_ui", lambda *_args: object())
    monkeypatch.setattr(module, "build_pack", lambda *_args: object())
    monkeypatch.setattr(module, "dependencies_installer", lambda *_args: object())
    if case == "store_full":

        def full(*_args, **_kwargs):
            raise OSError(28, "No space left on device")

        monkeypatch.setattr(module, "prepare_baseline", full)

    def capture(**_kwargs):
        if case == "stopped":
            raise AdapterStopped()
        return SimpleNamespace(error_kind=None, environment=environment(), images={key(): png()}, detail=None)

    def run():
        return cast(Any, run_base_capture_stage)(
            engine,
            store,
            SimpleNamespace(browser_tools=lambda: object(), data_dir=tmp_path),
            root=tmp_path,
            docker=SimpleNamespace(install_id="install"),
            stage_input=data,
            output_dir=tmp_path,
            stop=lambda: False,
            clone=tmp_path,
            registry=registry,
            context_config=SimpleNamespace(digest="e" * 64),
            capture=capture,
        )

    if case == "stopped":
        with pytest.raises(AdapterStopped):
            run()
    else:
        expected = ErrorKind.STALE_REVISION if case == "lost_lease" else ErrorKind.ENVIRONMENT_MISSING
        assert run() == expected
    assert not path.exists()
    with engine.connect() as conn:
        assert not conn.execute(select(t.ui_baseline).where(t.ui_baseline.c.request_id == request)).all()
