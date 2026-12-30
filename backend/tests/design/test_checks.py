import hashlib
import inspect as signatures
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from aegisflow.api.artifacts import ArtifactScope
from aegisflow.api.blobs import BlobStore
from aegisflow.contracts.artifacts import DesignCheck, Screenshot
from aegisflow.contracts.entities import ErrorKind
from aegisflow.design import checks as checks_module
from aegisflow.design.app_server import node_image
from aegisflow.design.browser_image import BrowserImage
from aegisflow.design.checks import run_design_check
from aegisflow.design.errors import DesignRejected
from aegisflow.design.ui_config import UiConfig
from aegisflow.execution.adapter import AdapterStopped
from aegisflow.orchestration.commit import prepare_outputs
from aegisflow.orchestration.registry import load_registry
from aegisflow.runtime.dependencies import install_dependencies


def _check(passed=True, errors=()):
    image = b"sample-png"
    screenshots = (
        (
            Screenshot(
                comparison_key="key",
                path=hashlib.sha256(image).hexdigest() + ".png",
                sha256=hashlib.sha256(image).hexdigest(),
            ),
        )
        if passed
        else ()
    )
    return DesignCheck(
        hardcoded_values=(), axe=(), console_errors=errors, screenshots=screenshots, passed=passed
    )


def _run(**overrides: Any):
    calls = []
    made = []

    def snapshot(_docker, _clone, sha, _grant, *, deadline_s):
        signatures.signature(checks_module._snapshot_commit).bind(
            _docker, Path(_clone), sha, _grant, deadline_s=deadline_s
        )
        calls.append(("snapshot", sha))
        value = SimpleNamespace(volume=f"volume-{sha}", tree_digest="a" * 64)
        folder = f"folder-{sha}"
        made.extend((value.volume, folder))

        def cleanup():
            calls.append(("cleanup_folder", folder))
            made.remove(folder)

        return value, SimpleNamespace(cleanup=cleanup)

    def remove(value):
        signatures.signature(checks_module._remove).bind(object(), value)
        calls.append(("remove", value.volume))
        made.remove(value.volume)

    def prepare(*args, **kwargs):
        signatures.signature(checks_module.prepare_design).bind(*args, **kwargs)
        calls.append(("prepare",))
        return SimpleNamespace(mode="design", keys=("key",), missing=("key",))

    def inspect(*args):
        signatures.signature(checks_module.prototype_problems).bind(*args)
        calls.append(("inspect",))
        return ()

    def install(*args, **kwargs):
        signatures.signature(install_dependencies).bind(
            *args,
            enabled=True,
            request_id="request",
            registry=object(),
            pool=object(),
            limits=object(),
            **kwargs,
        )
        calls.append(("install",))
        return SimpleNamespace(volume="deps")

    def visit(*args, **kwargs):
        signatures.signature(checks_module.default_visit).bind(*args, **kwargs)
        calls.append(("visit", kwargs.get("dependencies")))
        return (SimpleNamespace(key="key", screenshot=b"sample-png"),)

    def verify(*args, **kwargs):
        signatures.signature(checks_module.design_check).bind(*args, **kwargs)
        calls.append(("verdict",))
        return _check()

    def package(images):
        signatures.signature(checks_module.pack_shots).bind(images)
        calls.append(("packer",))
        return b"tar"

    def browser_image(*args):
        signatures.signature(checks_module.browser_image).bind(*args)
        calls.append(("image",))
        return BrowserImage(id="sha256:" + "a" * 64, browser_version="Chrome test")

    def hardcoded(*args):
        signatures.signature(checks_module.hardcoded_values).bind(*args)
        calls.append(("hardcoded",))
        return ()

    config = UiConfig(
        build=("node",),
        start=("node",),
        port=8000,
        ready_path="/ready",
        locale="en-US",
        theme="light",
        timezone="UTC",
        now=datetime(2020, 1, 1, tzinfo=UTC),
        states={},
    )

    params: dict[str, Any] = dict(
        docker=object(),
        clone="repo",
        base_sha="base",
        commit_sha="head",
        patch=b"patch",
        prototype=SimpleNamespace(mode="patch", preview_only_files=(), snapshot_id="tree"),
        plan=object(),
        pack=SimpleNamespace(
            design_system=SimpleNamespace(token_sources=("src/tokens.ts", "src/app/styles.css"))
        ),
        workflow="feature",
        config=config,
        tools=object(),
        install=install,
        grant=object(),
        stop=lambda: False,
        prepare=prepare,
        snapshot=snapshot,
        remove_snapshot=remove,
        visit=visit,
        verdict=verify,
        hardcoded=hardcoded,
        packer=package,
        image=browser_image,
        inspect_prototype=inspect,
        behaviours=lambda *args: (
            signatures.signature(checks_module.behaviour_steps).bind(*args) and {"key": ()}
        ),
        app_image=lambda docker: signatures.signature(node_image).bind(docker) and "app-image",
    )
    params.update(overrides)
    return run_design_check(**params), calls, made


def test_installed_dependencies_reach_visit_and_are_not_removed():
    calls_from_docker = []
    docker = SimpleNamespace(
        owned=lambda kind, **labels: ("deps",) if kind == "volume" else (),
        run=lambda *args, **kwargs: calls_from_docker.append(args),
    )
    result, calls, _ = _run(docker=docker)
    visit = next(call for call in calls if call[0] == "visit")
    assert visit[1] is not None
    assert result.check is not None
    assert not any(args[:2] == ("volume", "rm") for args in calls_from_docker)


def test_prototype_receives_built_commit_tree():
    seen = []
    _run(inspect_prototype=lambda *args: seen.append(args[2]) or ())
    assert seen == ["head"]


def test_base_uses_its_own_dependency_install():
    visits = iter([DesignRejected("app_build_failed"), (SimpleNamespace(key="key", screenshot=b"x"),)])
    installs = []

    def install(*args, **kwargs):
        installs.append(args[1].volume)
        return SimpleNamespace(volume=f"deps-{len(installs)}")

    def visit(*args, **kwargs):
        value = next(visits)
        if isinstance(value, Exception):
            raise value
        return value

    _run(visit=visit, install=install, workflow="refactor")
    assert installs == ["volume-head", "volume-base"]


def test_no_ui_has_its_own_failed_check_code():
    result, _, _ = _run(prepare=lambda *a, **k: SimpleNamespace(mode="none", keys=()))
    assert result.check is not None and result.check.console_errors == ("ui_not_planned",)


def test_capture_environment_is_kept_when_screenshots_exist(monkeypatch):
    environment = object()
    monkeypatch.setattr(checks_module, "capture_environment", lambda *a: environment)
    result, _, _ = _run()
    assert result.environment is environment


def test_outputs_match_real_design_check_registry(tmp_path):
    result, _, _ = _run()
    output = tmp_path / "out"
    output.mkdir()
    for name, content in result.outcome.outputs.items():
        (output / name).write_bytes(content)
    registry = load_registry(Path(__file__).resolve().parents[3])
    stage = registry.stages["design_check"]
    scope = ArtifactScope(
        output_dir=output,
        project_id="project",
        request_id="request",
        stage_run_id="run",
        attempt_id="attempt",
        task_id=None,
        kind="design_check",
        base_sha="a" * 40,
        head_sha="b" * 40,
        snapshot_id="snapshot",
    )
    prepared = prepare_outputs(BlobStore(tmp_path / "blobs"), scope, stage, "feature", output)
    assert {item.ref.kind for item in prepared} == {"design_check", "screenshots"}


def test_static_html_skips_setup():
    result, calls, made = _run(prototype=SimpleNamespace(mode="static_html"))
    assert result.outcome.error_kind == ErrorKind.ENVIRONMENT_MISSING
    assert result.outcome.detail == "static_html_unsupported"
    assert calls == []
    assert made == []


def test_prototype_problems_return_failed_check_without_container():
    result, calls, made = _run(inspect_prototype=lambda *args: ("preview_bad", "preview_missing"))
    assert result.check is not None
    assert result.check.console_errors == ("preview_bad", "preview_missing")
    assert result.check.passed is False
    assert not any(
        call[0] in ("prepare", "snapshot", "install", "image", "visit", "verdict") for call in calls
    )
    assert made == []


def test_prepare_rejection_is_environment_missing_and_no_install():
    def reject(*args, **kwargs):
        raise DesignRejected("ui_config_missing")

    result, calls, made = _run(prepare=reject)
    assert result.outcome.error_kind == ErrorKind.ENVIRONMENT_MISSING
    assert result.outcome.detail == "ui_config_missing"
    assert not any(call[0] in ("install", "visit") for call in calls)
    assert any(call[0] == "inspect" for call in calls)
    assert not any(call[0] in ("snapshot", "image", "verdict") for call in calls)
    assert made == []


def test_install_code_is_environment_missing_and_snapshot_removed():
    def reject(*args, **kwargs):
        raise DesignRejected("dependencies_disabled")

    result, calls, made = _run(install=reject)
    assert result.outcome.error_kind == ErrorKind.ENVIRONMENT_MISSING
    assert result.outcome.detail == "dependencies_disabled"
    assert not any(call[0] == "visit" for call in calls)
    assert not any(call[0] in ("image", "verdict", "hardcoded", "packer") for call in calls)
    assert made == []


def test_normal_path_writes_check_and_shots_and_removes_snapshot():
    result, calls, made = _run()
    assert result.check is not None
    assert result.check.passed
    assert result.outcome.outputs["design_check.json"]
    assert result.outcome.outputs["screenshots"] == b"tar"
    assert result.outcome.head_sha == "head"
    assert result.environment is not None
    assert result.check.baseline_digest is None
    assert any(call[0] == "verdict" for call in calls)
    assert all(
        any(call[0] == name for call in calls)
        for name in ("prepare", "inspect", "install", "image", "visit", "hardcoded", "packer")
    )
    assert not any(call[0] == "remove_dependency" for call in calls)
    assert any(call[0] == "remove" for call in calls)
    assert any(call[0] == "cleanup_folder" for call in calls)
    assert made == []


def test_empty_capture_still_writes_empty_shot_archive():
    result, calls, made = _run(
        visit=lambda *args, **kwargs: (SimpleNamespace(key="key", screenshot=None),),
        verdict=lambda *args, **kwargs: _check(passed=False),
    )
    assert result.check is not None
    assert result.check.baseline_digest is None
    assert result.images == {}
    assert result.outcome.outputs["design_check.json"]
    assert result.outcome.outputs["screenshots"] == b"tar"
    assert made == []


@pytest.mark.parametrize(
    "patch_code,base_code,expected",
    [
        ("app_build_failed", "app_build_failed", "base_app_broken"),
        ("app_not_ready", "other", "app_not_ready"),
        ("app_exited", "other", "app_exited"),
    ],
)
def test_app_errors_use_base_only_for_same_code(patch_code, base_code, expected):
    visits = iter([DesignRejected(patch_code), DesignRejected(base_code)])

    def visit(*args, **kwargs):
        raise next(visits)

    result, calls, made = _run(visit=visit, workflow="refactor")
    if expected == "base_app_broken":
        assert result.outcome.detail == expected
        assert result.outcome.error_kind == ErrorKind.ENVIRONMENT_MISSING
    else:
        assert result.check is not None
        assert result.check.passed is False
    if expected != "base_app_broken":
        assert result.check is not None
        assert result.check.console_errors == (patch_code,)
    assert sum(call[0] == "snapshot" for call in calls) == 2
    assert not any(call[0] in ("verdict", "hardcoded", "packer") for call in calls)
    assert made == []


@pytest.mark.parametrize("code", ["browser_timeout", "browser_result_invalid"])
def test_browser_environment_codes(code):
    def visit(*args, **kwargs):
        raise DesignRejected(code)

    result, calls, made = _run(visit=visit)
    assert result.outcome.error_kind == ErrorKind.ENVIRONMENT_MISSING
    assert result.outcome.detail == code
    assert sum(call[0] == "snapshot" for call in calls) == 1
    assert not any(call[0] in ("verdict", "hardcoded", "packer") for call in calls)
    assert made == []


@pytest.mark.parametrize("code", ["ui_matrix_too_large", "ui_key_invalid"])
def test_ui_codes_are_failed_checks(code):
    def prepare(*args, **kwargs):
        raise DesignRejected(code)

    result, calls, made = _run(prepare=prepare)
    assert result.check is not None
    assert result.check.passed is False
    assert result.check.console_errors == (code,)
    assert made == []


def test_stop_after_snapshot_cleans_it():
    states = iter((False, False, False, False, True))
    resources = []

    def snapshot(_docker, _clone, sha, _grant, *, deadline_s):
        volume = f"volume-{sha}"
        folder = f"folder-{sha}"
        resources.extend((volume, folder))

        def cleanup():
            resources.remove(folder)

        return SimpleNamespace(volume=f"volume-{sha}", tree_digest="a" * 64), SimpleNamespace(cleanup=cleanup)

    def remove(item):
        resources.remove(item.volume)

    with pytest.raises(AdapterStopped):
        _run(stop=lambda: next(states), snapshot=snapshot, remove_snapshot=remove)
    assert resources == []


def test_timeout_before_setup_creates_nothing():
    result, calls, made = _run(deadline_s=0)
    assert result.outcome.error_kind == ErrorKind.ENVIRONMENT_MISSING
    assert result.outcome.detail == "browser_timeout"
    assert not any(call[0] in ("snapshot", "install", "visit") for call in calls)
    assert made == []


def test_deadline_includes_base_app_check(monkeypatch):
    clock = SimpleNamespace(base_started=False)

    def monotonic():
        return 2 if clock.base_started else 0

    def visit(*args, **kwargs):
        clock.base_started = True
        raise DesignRejected("app_build_failed")

    monkeypatch.setattr("aegisflow.design.checks.time.monotonic", monotonic)
    result, calls, made = _run(visit=visit, deadline_s=1)
    assert result.outcome.error_kind == ErrorKind.ENVIRONMENT_MISSING
    assert result.outcome.detail == "browser_timeout"
    assert sum(call[0] == "snapshot" for call in calls) == 1
    assert made == []
