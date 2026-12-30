from datetime import UTC, datetime
from types import SimpleNamespace
from typing import Any, cast

import pytest

from aegisflow.contracts.entities import ErrorKind
from aegisflow.design.base_capture import run_base_capture
from aegisflow.design.browser import Visit
from aegisflow.design.errors import DesignRejected
from aegisflow.design.keys import comparison_key, fixture_version
from aegisflow.design.ui_config import UiConfig, UiState, UiTarget
from aegisflow.execution.adapter import AdapterStopped
from aegisflow.runtime.sandbox import Snapshot


def setup():
    config = UiConfig(
        build=("build",),
        start=("start",),
        port=8123,
        ready_path="/ready",
        locale="en-US",
        theme="light",
        timezone="UTC",
        now=datetime(2020, 1, 1, tzinfo=UTC),
        states={"success": UiState(ready=UiTarget(test_id="ready"))},
    )
    keys = tuple(
        comparison_key(
            f"/{path}", "success", (400, 300), "en-US", "light", fixture_version(config.states["success"])
        )
        for path in ("one", "two")
    )
    plan = SimpleNamespace(
        tasks=(SimpleNamespace(key="T1", ui=SimpleNamespace(routes=("/one", "/two"), states=("success",))),)
    )
    pack = SimpleNamespace()
    return config, keys, plan, pack


@pytest.mark.parametrize("case", ["stable", "unstable", "not_ready", "broken", "findings", "stop"])
def test_base_capture_runs_twice_and_cleans_every_snapshot(case):
    config, keys, plan, pack = setup()
    created = []
    visits = []

    def snapshot(*args, **kwargs):
        item = Snapshot(volume=f"v{len(created)}", tree_digest="a" * 64)
        temporary = SimpleNamespace(cleanup=lambda: None)
        created.append((item, temporary))
        return item, temporary

    def remove(item):
        visits.append(("removed", item.volume))

    def visit(_docker, _image, _config, wanted, **kwargs):
        run = len([item for item in visits if item[0] == "visit"])
        visits.append(("visit", run))
        result = []
        for index, key in enumerate(wanted):
            if case == "not_ready" and index == 0:
                result.append(
                    Visit(
                        key=key,
                        status="loading",
                        http_status=200,
                        final_path=f"/{'one' if index == 0 else 'two'}",
                    )
                )
                continue
            body = (
                f"{key}:{'different' if case == 'unstable' and run == 1 and index == 1 else 'same'}".encode()
            )
            result.append(
                Visit(
                    key=key,
                    status="ok",
                    http_status=200,
                    final_path=f"/{'one' if index == 0 else 'two'}",
                    screenshot=body,
                    console_errors=("console",) if case == "findings" else (),
                    axe=({"rule": "x"},) if case == "findings" else (),
                )
            )
        return tuple(result)

    stop_calls = 0

    def stop():
        nonlocal stop_calls
        stop_calls += 1
        return case == "stop" and stop_calls > 3

    if case == "broken":

        def broken_visit(*args, **kwargs):
            visits.append(("visit", 0))
            raise DesignRejected("app_not_ready")

        visit_fn = broken_visit
    else:
        visit_fn = visit
    if case == "stop":

        def stop_after_first_run():
            return len([item for item in visits if item[0] == "visit"]) >= 1

        stop_fn = stop_after_first_run
    else:
        stop_fn = stop

    args = dict(
        docker=object(),
        clone="repo",
        base_sha="a" * 40,
        plan=plan,
        pack=pack,
        config=config,
        tools=object(),
        install=lambda *args, **kwargs: None,
        grant=object(),
        stop=stop_fn,
        image=lambda *args: SimpleNamespace(id="sha256:" + "a" * 64, browser_version="chrome"),
        visit=visit_fn,
        app_image=lambda _docker: "node",
        prepare=lambda *args, **kwargs: SimpleNamespace(keys=keys),
        snapshot=snapshot,
        remove_snapshot=remove,
    )
    if case == "stop":
        with pytest.raises(AdapterStopped):
            cast(Any, run_base_capture)(**args)
        result = SimpleNamespace()
    else:
        result = cast(Any, run_base_capture)(**args)
    assert len([item for item in visits if item[0] == "visit"]) == (
        1 if case in {"broken", "not_ready", "stop"} else 2
    )
    assert [item for item in visits if item[0] == "removed"] == [
        ("removed", f"v{i}") for i in reversed(range(len(created)))
    ]
    if case == "stable":
        assert result.error_kind is None and set(result.images) == set(keys)
    elif case == "unstable":
        assert result.error_kind is not None and result.detail == "capture_unstable:1"
    elif case == "not_ready":
        assert result.error_kind is not None and result.detail == "base_not_ready:1"
    elif case == "broken":
        assert result.error_kind is not None and result.detail == "base_app_broken"
    elif case == "findings":
        assert result.error_kind is None and result.detail == "base_findings:8"


@pytest.mark.parametrize("code", ["browser_timeout", "browser_result_invalid", "app_not_ready"])
def test_capture_preserves_browser_codes_and_classifies_app_failure(code):
    config, keys, plan, pack = setup()

    def fail(*_args, **_kwargs):
        raise DesignRejected(code)

    result = cast(Any, run_base_capture)(
        docker=object(),
        clone="repo",
        base_sha="a" * 40,
        plan=plan,
        pack=pack,
        config=config,
        tools=object(),
        install=lambda *args, **kwargs: None,
        grant=object(),
        stop=lambda: False,
        image=lambda *_args: object(),
        prepare=lambda *args, **kwargs: SimpleNamespace(keys=keys),
        snapshot=lambda *args, **kwargs: (
            Snapshot(volume="v", tree_digest="a" * 64),
            SimpleNamespace(cleanup=lambda: None),
        ),
        remove_snapshot=lambda _item: None,
        app_image=lambda _docker: "node",
        visit=fail,
    )
    assert result.error_kind == ErrorKind.ENVIRONMENT_MISSING
    assert result.detail == ("base_app_broken" if code == "app_not_ready" else code)
