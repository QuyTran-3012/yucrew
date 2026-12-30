import json
from pathlib import Path
from shutil import copy
from types import SimpleNamespace
from typing import Any, cast

import pytest

from aegisflow.api.blobs import BlobStore
from aegisflow.contracts.artifacts import Plan, digest_of, parse_artifact
from aegisflow.design.baselines import insert_baseline, prepare_baseline
from aegisflow.orchestration.outputs import file_name
from tests.design.test_baselines import environment, key, png
from tests.orchestration.design_stage_support import _stage_data
from tests.orchestration.test_base_capture_stage import plan_data
from tests.orchestration.test_routed_adapter import PLAN, Harness, case  # noqa: F401


def test_provided_baseline_sets_plan_digest(
    db, engine, make_project, make_request, bind_repository, tmp_path, monkeypatch
):
    from aegisflow.execution import provided_baseline_stage as module

    project = make_project("provided-baseline")
    request = make_request(project)
    bind_repository(project)
    store = BlobStore(tmp_path / "store")
    registry, data, _ = _stage_data(engine, project, request, store)
    data = data.model_copy(update={"workflow": "feature", "touches_ui": True})
    prepared = prepare_baseline(
        store, source="provided", base_sha=data.base_sha, environment=environment(), images={key(): png()}
    )
    with engine.begin() as conn:
        baseline = insert_baseline(conn, prepared, project_id=project, request_id=request)
    output = tmp_path / "out"
    output.mkdir()
    plan_path = output / file_name("plan")
    plan_path.write_text(json.dumps(plan_data()))
    monkeypatch.setattr(module, "load_ui", lambda *_: object())
    monkeypatch.setattr(module, "browser_image", lambda *_: object())
    monkeypatch.setattr(module, "capture_environment", lambda *_: environment())
    monkeypatch.setattr(module, "build_pack", lambda *_: object())
    monkeypatch.setattr(module, "prepare_design", lambda *_args, **_kwargs: SimpleNamespace(keys=(key(),)))
    result = cast(Any, module.run_provided_baseline_stage)(
        engine,
        store,
        SimpleNamespace(browser_tools=lambda: object()),
        root=tmp_path,
        docker=object(),
        stage_input=data,
        output_dir=output,
        clone=tmp_path,
        registry=registry,
        context_config=SimpleNamespace(digest="e" * 64),
    )
    plan = parse_artifact("plan", plan_path.read_bytes())
    assert result is None
    assert isinstance(plan, Plan) and plan.baseline_digest == baseline.digest
    assert plan.digest == digest_of(plan, {"digest"})


def test_provided_refusals_and_newest(
    db, engine, make_project, make_request, bind_repository, tmp_path, monkeypatch
):
    from aegisflow.contracts.entities import ErrorKind
    from aegisflow.execution import provided_baseline_stage as module

    project = make_project("provided-cases")
    request = make_request(project)
    other = make_request(project)
    bind_repository(project)
    store = BlobStore(tmp_path / "store")
    registry, data, _ = _stage_data(engine, project, request, store)
    data = data.model_copy(update={"workflow": "feature", "touches_ui": True})
    output = tmp_path / "out"
    output.mkdir()
    path = output / file_name("plan")
    monkeypatch.setattr(module, "load_ui", lambda *_: object())
    monkeypatch.setattr(module, "browser_image", lambda *_: object())
    monkeypatch.setattr(module, "capture_environment", lambda *_: environment())
    monkeypatch.setattr(module, "build_pack", lambda *_: object())
    monkeypatch.setattr(module, "prepare_design", lambda *_args, **_kwargs: SimpleNamespace(keys=(key(),)))

    def insert(source, owner, image_key=None, env=None):
        prepared = prepare_baseline(
            store,
            source=source,
            base_sha=data.base_sha,
            environment=env or environment(),
            images={image_key or key(): png()},
        )
        with engine.begin() as conn:
            return insert_baseline(conn, prepared, project_id=project, request_id=owner)

    def run():
        path.write_text(json.dumps(plan_data()))
        return cast(Any, module.run_provided_baseline_stage)(
            engine,
            store,
            SimpleNamespace(browser_tools=lambda: object()),
            root=tmp_path,
            docker=object(),
            stage_input=data,
            output_dir=output,
            clone=tmp_path,
            registry=registry,
            context_config=SimpleNamespace(digest="e" * 64),
        )

    insert("provided", other)
    insert("design", request)
    assert run() == ErrorKind.ENVIRONMENT_MISSING and not path.exists()
    insert("provided", request)
    second = insert("provided", request, key("/other"))
    assert run() == ErrorKind.ENVIRONMENT_MISSING and not path.exists()
    monkeypatch.setattr(
        module, "prepare_design", lambda *_args, **_kwargs: SimpleNamespace(keys=(key("/other"),))
    )
    assert run() is None
    newest_plan = parse_artifact("plan", path.read_bytes())
    assert isinstance(newest_plan, Plan) and newest_plan.baseline_digest == second.digest
    monkeypatch.setattr(
        module,
        "capture_environment",
        lambda *_: environment().model_copy(update={"browser_version": "other"}),
    )
    assert run() == ErrorKind.ENVIRONMENT_MISSING and not path.exists()
    monkeypatch.setattr(module, "capture_environment", lambda *_: environment())
    original_fence = module.fence
    monkeypatch.setattr(module, "fence", lambda *_: None)
    assert run() == ErrorKind.STALE_REVISION and not path.exists()
    monkeypatch.setattr(module, "fence", original_fence)
    store._path(second.images[0].sha256).unlink()
    assert run() == ErrorKind.ENVIRONMENT_MISSING and not path.exists()


@pytest.mark.parametrize(
    "workflow,flag,ui,expected",
    [
        ("feature", True, True, True),
        ("feature", False, True, False),
        ("feature", True, False, False),
        ("refactor", True, True, False),
    ],
)
def test_adapter_routes_provided_only_for_flagged_ui(
    engine,
    case,  # noqa: F811
    tmp_path,
    monkeypatch,
    workflow,
    flag,
    ui,
    expected,
):
    from sqlalchemy import update

    from aegisflow.db import tables as t
    from aegisflow.execution import routed_adapter

    item = case("plan")
    item["data"] = item["data"].model_copy(update={"workflow": workflow, "touches_ui": ui})
    with engine.begin() as conn:
        conn.execute(
            update(t.request)
            .where(
                t.request.c.id == item["data"].request_id, t.request.c.project_id == item["data"].project_id
            )
            .values(has_approved_baseline=flag)
        )
    draft = {
        "tasks": [
            {
                **PLAN["tasks"][0],
                "touches_ui": ui,
                "criteria": [],
                "ui": {"routes": ["/"], "states": ["success"], "new_components": [], "preview_files": []}
                if ui
                else None,
            }
        ],
        "required_suites": [],
    }
    (tmp_path / "config").mkdir()
    copy(Path(__file__).resolve().parents[3] / "config/scripts.yaml", tmp_path / "config")
    lab = Harness(engine, item, tmp_path, edit=False, drafts={"plan": draft, "plan_md": "Plan"})
    cast(Any, lab.adapter).system_stages = SimpleNamespace(
        root=tmp_path, docker=SimpleNamespace(install_id="fake"), handles=lambda _outputs: False
    )
    seen = []
    monkeypatch.setattr(
        routed_adapter, "run_provided_baseline_stage", lambda *_args, **_kwargs: seen.append(True)
    )
    monkeypatch.setattr(routed_adapter, "run_base_capture_stage", lambda *_args, **_kwargs: None)
    result = lab.run()
    assert result.error_kind is None
    assert bool(seen) is expected
