from datetime import UTC, datetime
from pathlib import Path

import pytest

from aegisflow.design.errors import DesignRejected
from aegisflow.design.ui_config import (
    AxeException,
    NetworkRule,
    UiBehaviour,
    UiState,
    UiStep,
    UiTarget,
    Viewport,
    load_ui,
)


def test_load_example_ui_config_and_digest(tmp_path: Path) -> None:
    config = tmp_path / "config/ui"
    config.mkdir(parents=True)
    config.joinpath("example.yaml").write_text(
        """
build: [npm, run, build]
start: [npm, run, start]
port: 3000
ready_path: /health
locale: en-US
theme: light
timezone: Asia/Ho_Chi_Minh
now: '2026-12-24T10:00:00+07:00'
states:
  ready:
    ready: {label: App}
    query: {page: '1'}
    env: {MODE: ready}
    network: []
behaviours:
  open: {route: /, state: ready, steps: [{type: goto, path: /}]}
"""
    )

    loaded = load_ui(tmp_path, "example")

    assert loaded is not None
    assert loaded.viewports == (Viewport(width=1440, height=900), Viewport(width=1024, height=768))
    assert len(loaded.digest) == 64


def test_load_ui_rejects_non_plain_repository_name(tmp_path: Path) -> None:
    with pytest.raises(DesignRejected) as error:
        load_ui(tmp_path, "../outside")

    assert error.value.code == "ui_config_invalid"


def test_load_ui_missing_is_none(tmp_path: Path) -> None:
    assert load_ui(tmp_path, "missing") is None


def test_repository_example_config_loads() -> None:
    loaded = load_ui(Path(__file__).parents[3], "example")

    assert loaded is not None
    assert loaded.states["ready"].ready.role == "main"


def _target() -> dict[str, str]:
    return {"role": "button", "name": "Save"}


@pytest.mark.parametrize(
    ("payload", "valid"),
    [
        ({"role": "button", "name": "Save"}, True),
        ({"label": "Email"}, True),
        ({"test_id": "save"}, True),
        ({"role": "button"}, False),
        ({"role": "button", "name": "Save", "label": "Save"}, False),
        ({"css": "#save"}, False),
    ],
)
def test_ui_target_has_exactly_one_supported_shape(payload: dict[str, str], valid: bool) -> None:
    if valid:
        UiTarget.model_validate(payload)
    else:
        with pytest.raises(ValueError):
            UiTarget.model_validate(payload)


@pytest.mark.parametrize(
    ("kind", "payload", "valid"),
    [
        ("goto", {"path": "/home"}, True),
        ("expect_path", {"path": "/home"}, True),
        ("click", {"target": _target()}, True),
        ("expect_visible", {"target": _target()}, True),
        ("expect_hidden", {"target": _target()}, True),
        ("fill", {"target": _target(), "value": "x"}, True),
        ("press", {"target": _target(), "value": "Enter"}, True),
        ("expect_text", {"target": _target(), "value": "Saved"}, True),
        ("click", {"path": "/home"}, False),
        ("fill", {"target": _target()}, False),
        ("goto", {"path": "/home", "value": "x"}, False),
        ("click", {"target": _target(), "value": "x"}, False),
    ],
)
def test_ui_step_has_kind_specific_fields(kind: str, payload: dict[str, object], valid: bool) -> None:
    data = {"type": kind, **payload}
    if valid:
        UiStep.model_validate(data)
    else:
        with pytest.raises(ValueError):
            UiStep.model_validate(data)


@pytest.mark.parametrize(
    "payload",
    [
        {"method": "GET", "path": "/data", "json": None, "status": 200},
        {"method": "GET", "path": "/data", "json": [1, None], "status": 200},
        {"method": "GET", "path": "/data", "json": "ok", "status": 200},
        {"method": "GET", "path": "/data", "json": 3, "status": 200},
        {"method": "GET", "path": "/data", "json": {"ok": True}, "status": 200},
    ],
)
def test_network_rule_accepts_every_json_value(payload: dict[str, object]) -> None:
    NetworkRule.model_validate(payload)


@pytest.mark.parametrize("status", [199, 600])
def test_network_rule_rejects_status_outside_http_range(status: int) -> None:
    with pytest.raises(ValueError):
        NetworkRule(method="GET", path="/data", status=status, abort=True)


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("timezone", "Not/AZone"),
        ("now", "2026-12-24T10:00:00"),
        ("ready_path", "health"),
        ("ready_path", "//health"),
    ],
)
def test_ui_config_rejects_invalid_global_values(tmp_path: Path, field: str, value: str) -> None:
    source = {
        "build": ["npm", "run", "build"],
        "start": ["npm", "run", "start"],
        "port": 3000,
        "ready_path": "/health",
        "locale": "en-US",
        "theme": "light",
        "timezone": "UTC",
        "now": "2026-12-24T10:00:00+00:00",
        "states": {"ready": {"ready": {"label": "App"}}},
    }
    source[field] = value
    tmp_path.joinpath("config/ui").mkdir(parents=True)
    tmp_path.joinpath("config/ui/example.yaml").write_text(__import__("yaml").safe_dump(source))
    with pytest.raises(DesignRejected, match="ui_config_invalid"):
        load_ui(tmp_path, "example")


def test_load_ui_rejects_symlink_and_broken_yaml(tmp_path: Path) -> None:
    directory = tmp_path / "config/ui"
    directory.mkdir(parents=True)
    target = tmp_path / "real.yaml"
    target.write_text("states: [")
    directory.joinpath("example.yaml").symlink_to(target)
    with pytest.raises(DesignRejected, match="ui_config_invalid"):
        load_ui(tmp_path, "example")
    directory.joinpath("example.yaml").unlink()
    directory.joinpath("example.yaml").write_text("states: [")
    with pytest.raises(DesignRejected, match="ui_config_invalid"):
        load_ui(tmp_path, "example")


def test_config_digest_ignores_yaml_key_order_but_changes_for_each_field(tmp_path: Path) -> None:
    directory = tmp_path / "config/ui"
    directory.mkdir(parents=True)
    first = (
        "build: [npm, run, build]\nstart: [npm, run, start]\nport: 3000\n"
        "ready_path: /health\nlocale: en-US\ntheme: light\ntimezone: UTC\n"
        "now: '2026-12-24T10:00:00+00:00'\nstates: {ready: {ready: {label: App}}}\n"
    )
    second = (
        "states: {ready: {ready: {label: App}}}\nnow: '2026-12-24T10:00:00+00:00'\n"
        "timezone: UTC\ntheme: light\nlocale: en-US\nready_path: /health\nport: 3000\n"
        "start: [npm, run, start]\nbuild: [npm, run, build]\n"
    )
    directory.joinpath("example.yaml").write_text(first)
    first_config = load_ui(tmp_path, "example")
    directory.joinpath("example.yaml").write_text(second)
    second_config = load_ui(tmp_path, "example")
    assert first_config is not None and second_config is not None
    assert first_config.digest == second_config.digest
    changed = second_config.model_copy(update={"locale": "vi-VN"})
    assert changed.digest != second_config.digest

    changes = {
        "build": ("npm", "run", "other"),
        "start": ("npm", "run", "other"),
        "port": 3001,
        "ready_path": "/ready",
        "locale": "vi-VN",
        "theme": "dark",
        "timezone": "Asia/Ho_Chi_Minh",
        "now": datetime(2026, 12, 25, tzinfo=UTC),
        "viewports": (Viewport(width=800, height=600),),
        "threshold_ppm": 1,
        "axe_exceptions": (AxeException(rule="color", reason="owned"),),
        "states": {"other": UiState(ready=UiTarget(label="Other"))},
        "behaviours": {
            "other": UiBehaviour(route="/other", state="ready", steps=(UiStep(type="goto", path="/other"),))
        },
    }
    for field, value in changes.items():
        assert second_config.model_copy(update={field: value}).digest != second_config.digest


@pytest.mark.parametrize(
    "source_patch",
    [
        {"ready_path": "health"},
        {"behaviours": {"open": {"route": "home", "state": "ready", "steps": [{"goto": "/"}]}}},
        {"behaviours": {"open": {"route": "/", "state": "ready", "steps": [{"goto": "home"}]}}},
        {"behaviours": {"open": {"route": "/", "state": "ready", "steps": [{"expect_path": "home"}]}}},
        {
            "states": {
                "ready": {
                    "ready": {"label": "App"},
                    "network": [{"method": "GET", "path": "data", "abort": True}],
                }
            }
        },
        {"behaviours": {"open": {"route": "/", "state": "missing", "steps": [{"goto": "/"}]}}},
        {"states": {"Ready": {"ready": {"label": "App"}}, "ready": {"ready": {"label": "App"}}}},
        {
            "behaviours": {
                "Open": {"route": "/", "state": "ready", "steps": [{"goto": "/"}]},
                "open": {"route": "/", "state": "ready", "steps": [{"goto": "/"}]},
            }
        },
    ],
)
def test_load_ui_rejects_invalid_paths_references_and_case_collisions(
    tmp_path: Path, source_patch: dict[str, object]
) -> None:
    source: dict[str, object] = {
        "build": ["npm", "run", "build"],
        "start": ["npm", "run", "start"],
        "port": 3000,
        "ready_path": "/health",
        "locale": "en-US",
        "theme": "light",
        "timezone": "UTC",
        "now": "2026-12-24T10:00:00+00:00",
        "states": {"ready": {"ready": {"label": "App"}}},
    }
    source.update(source_patch)
    directory = tmp_path / "config/ui"
    directory.mkdir(parents=True)
    directory.joinpath("example.yaml").write_text(__import__("yaml").safe_dump(source))
    with pytest.raises(DesignRejected, match="ui_config_invalid"):
        load_ui(tmp_path, "example")


@pytest.mark.parametrize(
    "paths",
    [
        ("/absolute",),
        ("../outside",),
        ("a/../b",),
        ("a\\b",),
        ("src/*.html",),
        ("src/a", "src/a"),
        ("",),
        ("src//x",),
        ("./x",),
    ],
)
def test_preview_files_reject_invalid_paths(paths: tuple[str, ...]) -> None:
    from aegisflow.design.ui_config import UiConfig

    with pytest.raises(ValueError):
        UiConfig.model_validate(
            {
                "build": ["build"],
                "start": ["start"],
                "port": 3000,
                "ready_path": "/",
                "locale": "en",
                "theme": "light",
                "timezone": "UTC",
                "now": "2026-12-24T00:00:00Z",
                "states": {},
                "preview_files": paths,
            }
        )
