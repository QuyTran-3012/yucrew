import hashlib
from datetime import UTC, datetime
from types import SimpleNamespace
from typing import cast

from aegisflow.contracts.entities import ErrorKind
from aegisflow.design.baselines import Baseline, CaptureEnvironment
from aegisflow.design.browser import Visit
from aegisflow.design.browser_image import BrowserImage
from aegisflow.design.errors import DesignRejected
from aegisflow.design.pixels import PixelDiff
from aegisflow.design.qa_stage import run_browser_qa
from aegisflow.design.ui_config import UiConfig

KEYS = ("/|success|400x300|en-US|light|fixture",)


def harness(
    *,
    keys=KEYS,
    screenshots=(b"actual",),
    install=lambda *a, **k: object(),
    expected=None,
    mode="design",
    workflow="feature",
    compare_result=None,
    read_expected=None,
    visit_fn=None,
    compare_raises=False,
    call_log=None,
):
    expected = {key: b"expected" for key in keys} if expected is None else expected
    calls = call_log if call_log is not None else []
    image = BrowserImage(id="sha256:" + "a" * 64, browser_version="Chrome test")
    environment = CaptureEnvironment(
        image_id=image.id,
        browser_version=image.browser_version,
        device_scale_factor=1,
        locale="en-US",
        theme="light",
        timezone="UTC",
        now=datetime(2020, 1, 1, tzinfo=UTC),
        reduced_motion="reduce",
    )
    baseline = SimpleNamespace(
        digest="b" * 64,
        environment=environment,
        images=tuple(
            SimpleNamespace(
                key=key, sha256=hashlib.sha256(expected[key]).hexdigest(), size_bytes=len(expected[key])
            )
            for key in expected
        ),
    )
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
    visits = tuple(
        Visit(key=key, status="ok", http_status=200, final_path="/", screenshot=shot)
        for key, shot in zip(keys, screenshots, strict=True)
    )
    visit_calls = []

    def snapshot(*args, **kwargs):
        calls.append("snapshot:" + args[2])
        return SimpleNamespace(volume="snapshot"), SimpleNamespace(cleanup=lambda: calls.append("temp-clean"))

    def visit(*args, **kwargs):
        calls.append("visit:" + args[3][0])
        visit_calls.append(args[3][0])
        return visits if visit_fn is None else visit_fn(len(visit_calls))

    def compare(_docker, _image, pairs):
        calls.append(("compare", pairs))
        if compare_raises:
            raise RuntimeError("comparison failed")
        return compare_result or {key: PixelDiff(400, 300, 0, 120000, None, None) for key in pairs}

    result = run_browser_qa(
        docker=object(),
        clone="repo",
        base_sha="base",
        candidate_sha="head",
        plan=object(),
        pack=object(),
        prototype=SimpleNamespace(mode=mode),
        workflow=workflow,
        config=config,
        tools=object(),
        install=install,
        baseline=cast(Baseline, baseline),
        read_expected=read_expected or (lambda key: expected[key]),
        grant=object(),
        stop=lambda: False,
        prepare=lambda *a, **k: SimpleNamespace(keys=keys),
        snapshot=snapshot,
        remove_snapshot=lambda _: calls.append("remove"),
        image=lambda *a: image,
        visit=visit,
        compare=compare,
        packer=lambda values: calls.append(("pack", values)) or b"archive",
        app_image=lambda _: "node-image",
    )
    return result, calls


def test_missing_expected_key_becomes_unverified_without_pixel_comparison():
    result, calls = harness(expected={})
    assert result.outcome.error_kind == ErrorKind.ENVIRONMENT_MISSING
    assert result.outcome.detail == "baseline_missing_key"
    assert not any(isinstance(call, tuple) and call[0] == "compare" for call in calls)


def test_refactor_requires_zero_pixels():
    result, calls = harness(workflow="refactor")
    pairs = next(call[1] for call in calls if isinstance(call, tuple) and call[0] == "compare")
    assert pairs[KEYS[0]] == (b"expected", b"actual")
    assert result.qa is not None and result.qa.passed
    assert result.outcome.head_sha == "head" and result.outcome.error_kind is None


def test_static_html_returns_unverified_without_starting_app():
    result, calls = harness(mode="static_html")
    assert result.outcome.error_kind == ErrorKind.ENVIRONMENT_MISSING
    assert result.outcome.detail == "static_html_only"
    assert "visit:" + KEYS[0] not in calls


def test_unreadable_expected_image_is_environment_missing():
    def broken(_key):
        raise ValueError("baseline corrupt")

    result, calls = harness(read_expected=broken)
    assert result.outcome.error_kind == ErrorKind.ENVIRONMENT_MISSING
    assert result.outcome.detail == "baseline_corrupt"
    assert not any(call.startswith("snapshot:") for call in calls)


def test_one_percent_passes_for_feature_but_one_pixel_fails_refactor():
    result = {KEYS[0]: PixelDiff(400, 300, 1200, 120000, None, None)}
    feature, _ = harness(compare_result=result)
    refactor, _ = harness(
        compare_result={KEYS[0]: PixelDiff(400, 300, 1, 120000, None, None)}, workflow="refactor"
    )
    assert feature.qa is not None and feature.qa.passed
    assert refactor.qa is not None and not refactor.qa.passed


def test_changed_environment_skips_comparison(monkeypatch):
    from aegisflow.design import qa_stage

    original = qa_stage.capture_environment
    monkeypatch.setattr(
        qa_stage,
        "capture_environment",
        lambda image, config: original(image, config).model_copy(update={"browser_version": "different"}),
    )
    result, calls = harness()
    assert result.qa is not None and not result.qa.passed
    assert any(item.note == "environment_differs" for item in result.qa.criteria)
    assert not any(isinstance(call, tuple) and call[0] == "compare" for call in calls)


def test_compare_exception_still_removes_snapshot():
    import pytest

    calls = []
    with pytest.raises(RuntimeError):
        harness(compare_raises=True, call_log=calls)
    assert "remove" in calls and "temp-clean" in calls


def test_one_failed_key_fails_without_averaging():
    keys = (KEYS[0], KEYS[0] + "-second")
    diff = {
        keys[0]: PixelDiff(400, 300, 0, 120000, None, None),
        keys[1]: PixelDiff(400, 300, 1201, 120000, None, None),
    }
    result, _ = harness(keys=keys, screenshots=(b"first", b"second"), compare_result=diff)
    assert result.qa is not None and not result.qa.passed
    assert [item.passed for item in result.qa.visual_diff] == [True, False]


def test_candidate_only_app_failure_is_a_failed_qa():
    def candidate_fails(index):
        if index == 1:
            raise DesignRejected("app_exited", "boot log")
        return (Visit(key=KEYS[0], status="ok", http_status=200, final_path="/", screenshot=b"base"),)

    result, _ = harness(visit_fn=candidate_fails)
    assert result.qa is not None and not result.qa.passed
    assert result.qa.criteria == (result.qa.criteria[0],)
    assert result.qa.criteria[0].id == "app"
    assert result.qa.criteria[0].result == "fail"
    assert result.qa.criteria[0].note == "app_exited\nboot log"
    assert result.outcome.head_sha == "head" and result.outcome.error_kind is None


def test_base_app_broken_the_same_way_is_environment_missing():
    def both_fail(_index):
        raise DesignRejected("app_not_ready")

    result, _ = harness(visit_fn=both_fail)
    assert result.outcome.error_kind == ErrorKind.ENVIRONMENT_MISSING
    assert result.outcome.detail == "base_app_broken"


def test_base_without_its_packages_says_nothing_about_the_candidate():
    from aegisflow.runtime.dependencies import DependenciesRejected

    installs = []

    def install(*_args, **_kwargs):
        installs.append(1)
        if len(installs) == 2:
            raise DependenciesRejected("dependencies_disabled")

    def fails(_index):
        raise DesignRejected("app_exited")

    result, _ = harness(visit_fn=fails, install=install)
    assert result.qa is None
    assert result.outcome.error_kind == ErrorKind.ENVIRONMENT_MISSING
    assert result.outcome.detail == "dependencies_disabled"


def test_any_other_refusal_of_the_page_keeps_its_code():
    def refused(_index):
        raise DesignRejected("capture_unstable")

    result, _ = harness(visit_fn=refused)
    assert result.qa is not None and not result.qa.passed
    assert [item.note for item in result.qa.criteria] == ["capture_unstable"]


def test_plan_without_screens_is_not_a_pass():
    result, calls = harness(keys=(), screenshots=())
    assert result.qa is None and result.outcome.detail == "ui_not_planned"
    assert calls == []


def test_stop_is_checked_between_steps():
    import pytest

    from aegisflow.execution.adapter import AdapterStopped

    checks = iter((False, True))
    calls = []
    with pytest.raises(AdapterStopped):
        run_browser_qa(
            docker=object(),
            clone="repo",
            base_sha="base",
            candidate_sha="head",
            plan=object(),
            pack=object(),
            prototype=None,
            workflow="feature",
            config=object(),
            tools=object(),
            install=lambda *a, **k: None,
            baseline=cast(Baseline, SimpleNamespace(images=(), digest="b" * 64, environment=object())),
            read_expected=lambda _: b"x",
            grant=object(),
            stop=lambda: next(checks),
            prepare=lambda *a, **k: SimpleNamespace(keys=KEYS),
            snapshot=lambda *a, **k: calls.append("snapshot"),
        )
    assert calls == []
