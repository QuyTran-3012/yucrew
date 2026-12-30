from datetime import UTC, datetime

from aegisflow.design.baselines import Baseline, BaselineImage, CaptureEnvironment
from aegisflow.design.browser import Visit
from aegisflow.design.keys import comparison_key
from aegisflow.design.pixels import PixelDiff
from aegisflow.design.ui_config import UiBehaviour, UiConfig, UiState, UiStep, UiTarget
from aegisflow.design.verdict import browser_qa, clean_text, design_check, qa_unverified


def setup():
    key = comparison_key("/", "ready", "1440x900", "en", "light", "v1")
    now = datetime(2026, 1, 1, tzinfo=UTC)
    config = UiConfig(
        build=("true",),
        start=("true",),
        port=8000,
        ready_path="/",
        locale="en",
        theme="light",
        timezone="UTC",
        now=now,
        states={"ready": UiState(ready=UiTarget(test_id="ready"))},
        behaviours={
            "button": UiBehaviour(
                route="/", state="ready", steps=(UiStep(type="click", target=UiTarget(test_id="button")),)
            )
        },
    )
    env = CaptureEnvironment(
        image_id="sha256:" + "a" * 64,
        browser_version="test",
        device_scale_factor=1,
        locale="en",
        theme="light",
        timezone="UTC",
        now=now,
        reduced_motion="reduce",
    )
    base = Baseline(
        project_id="p",
        id="b",
        request_id="r",
        created_at=now,
        source="base",
        base_sha="a" * 40,
        environment=env,
        images=(BaselineImage(key=key, sha256="b" * 64, size_bytes=1, width=1, height=1),),
    )
    visit = Visit(
        key=key,
        status="ok",
        http_status=200,
        final_path="/",
        screenshot=b"x",
        steps=({"index": 0, "ok": True},),
    )
    return key, config, env, base, visit


def test_exact_one_pixel_and_lost_button():
    key, config, env, base, visit = setup()
    qa = browser_qa(
        (visit,),
        (key,),
        baseline=base,
        environment=env,
        diffs={key: PixelDiff(1440, 900, 1, 1296000, None, None)},
        config=config,
        exact=True,
    )
    assert not qa.passed and not qa.visual_diff[0].passed
    visit = visit.model_copy(update={"steps": ({"index": 0, "ok": False},), "status": "step_failed"})
    qa = browser_qa(
        (visit,),
        (key,),
        baseline=base,
        environment=env,
        diffs={key: PixelDiff(1, 1, 0, 1, None, None)},
        config=config,
        exact=False,
    )
    assert not qa.passed and any(c.id == "behaviour:button" and c.result == "fail" for c in qa.criteria)


def test_redirect_and_environment_unverified():
    key, config, env, base, visit = setup()
    check = design_check(
        (visit.model_copy(update={"final_path": "/login"}),), (key,), hardcoded=(), config=config
    )
    assert not check.passed and any("redirected" in x for x in check.console_errors)
    qa = browser_qa(
        (visit,),
        (key,),
        baseline=base,
        environment=env.model_copy(update={"browser_version": "other"}),
        diffs={},
        config=config,
        exact=False,
    )
    assert qa_unverified(qa) and not qa.visual_diff and not qa.passed


def test_mask_and_limit():
    key, config, _, _, visit = setup()
    secret = "sk-" + "a" * 48
    assert secret not in clean_text(secret)
    masked = design_check(
        (visit.model_copy(update={"console_errors": (secret,)}),), (key,), hardcoded=(), config=config
    )
    assert secret not in masked.console_errors[0]
    check = design_check(
        (visit.model_copy(update={"console_errors": tuple(f"error {i}" for i in range(60))}),),
        (key,),
        hardcoded=(),
        config=config,
    )
    assert len(check.console_errors) == 50 and "11" in check.console_errors[-1]


def test_each_key_over_threshold_fails_even_if_mean_below():
    key, config, env, base, visit = setup()
    other = comparison_key("/other", "ready", "1440x900", "en", "light", "v1")
    other_visit = visit.model_copy(update={"key": other, "final_path": "/other"})
    other_image = base.images[0].model_copy(update={"key": other})
    base = base.model_copy(update={"images": (*base.images, other_image)})
    qa = browser_qa(
        (visit, other_visit),
        (key, other),
        baseline=base,
        environment=env,
        diffs={key: PixelDiff(100, 1, 2, 100, None, None), other: PixelDiff(100, 1, 0, 100, None, None)},
        config=config,
        exact=False,
    )
    assert not qa.passed and not qa.visual_diff[0].passed and qa.visual_diff[1].passed


def test_missing_baseline_key_is_unverified():
    key, config, env, base, visit = setup()
    other = comparison_key("/other", "ready", "1440x900", "en", "light", "v1")
    other_visit = visit.model_copy(update={"key": other, "final_path": "/other"})
    qa = browser_qa(
        (visit, other_visit),
        (key, other),
        baseline=base,
        environment=env,
        diffs={key: PixelDiff(1, 1, 0, 1, None, None)},
        config=config,
        exact=False,
    )
    assert qa_unverified(qa) and any(
        c.id == "baseline:" + other and c.note == "baseline_missing_key" for c in qa.criteria
    )


def test_mismatched_diff_is_rejected():
    import pytest

    from aegisflow.design.errors import DesignRejected

    key, config, env, base, visit = setup()
    with pytest.raises(DesignRejected, match="browser_result_invalid"):
        browser_qa(
            (),
            (key,),
            baseline=base,
            environment=env,
            diffs={key: PixelDiff(1, 1, 0, 1, None, None)},
            config=config,
            exact=False,
        )


def test_matrix_above_limit_rejected():
    import pytest

    from aegisflow.design.errors import DesignRejected

    key, config, env, base, visit = setup()
    keys = tuple(comparison_key(f"/{i}", "ready", "1440x900", "en", "light", "v1") for i in range(65))
    with pytest.raises(DesignRejected, match="ui_matrix_too_large"):
        design_check((), keys, hardcoded=(), config=config)


def test_axe_exception_is_recorded_as_skip():
    from aegisflow.design.ui_config import AxeException

    key, config, env, base, visit = setup()
    config = config.model_copy(
        update={"axe_exceptions": (AxeException(rule="rule", reason="owner exception"),)}
    )
    visit = visit.model_copy(update={"axe": ({"rule": "rule", "impact": "serious", "target": "button"},)})
    qa = browser_qa(
        (visit,),
        (key,),
        baseline=base,
        environment=env,
        diffs={key: PixelDiff(1, 1, 0, 1, None, None)},
        config=config,
        exact=False,
    )
    assert qa.passed and any(
        c.id == "axe:rule" and c.result == "skip" and c.note == "owner exception" for c in qa.criteria
    )


def test_missing_final_path_is_redirected():
    from aegisflow.design.verdict import visit_problem

    _, _, _, _, visit = setup()
    assert visit_problem(visit.model_copy(update={"final_path": None})) == "redirected"


def test_long_comparison_keys_are_preserved():
    key, config, env, base, visit = setup()
    keys = tuple(
        comparison_key("/" + "a" * 510 + suffix, "ready", "1440x900", "en", "light", "v1")
        for suffix in ("x", "y")
    )
    visits = tuple(
        visit.model_copy(update={"key": k, "final_path": "/" + "a" * 510 + s})
        for k, s in zip(keys, ("x", "y"), strict=True)
    )
    base = base.model_copy(
        update={"images": tuple(base.images[0].model_copy(update={"key": k}) for k in keys)}
    )
    diffs = {k: PixelDiff(1, 1, 0, 1, None, None) for k in keys}
    check = design_check(visits, keys, hardcoded=(), config=config)
    qa = browser_qa(visits, keys, baseline=base, environment=env, diffs=diffs, config=config, exact=False)
    assert tuple(s.comparison_key for s in check.screenshots) == keys
    assert tuple(r.url for r in qa.routes) == keys
    assert tuple(v.comparison_key for v in qa.visual_diff) == keys


def test_behaviour_steps_join_and_second_failure():
    from aegisflow.design.verdict import behaviour_steps

    key, config, env, base, visit = setup()
    second = UiBehaviour(
        route="/", state="ready", steps=(UiStep(type="click", target=UiTarget(test_id="other")),)
    )
    config = config.model_copy(update={"behaviours": {**config.behaviours, "second": second}})
    assert behaviour_steps(config, (key,))[key] == (*config.behaviours["button"].steps, *second.steps)
    visit = visit.model_copy(update={"steps": ({"ok": True}, {"ok": False})})
    qa = browser_qa(
        (visit,),
        (key,),
        baseline=base,
        environment=env,
        diffs={key: PixelDiff(1, 1, 0, 1, None, None)},
        config=config,
        exact=False,
    )
    assert [(c.id, c.result) for c in qa.criteria if c.id.startswith("behaviour:")] == [
        ("behaviour:button", "pass"),
        ("behaviour:second", "fail"),
    ]


def test_design_check_rejects_duplicate_and_unknown_visits():
    import pytest

    from aegisflow.design.errors import DesignRejected

    key, config, _, _, visit = setup()
    other = visit.model_copy(
        update={"key": comparison_key("/other", "ready", "1440x900", "en", "light", "v1")}
    )
    for visits, keys in (((visit, visit), (key,)), ((visit,), (key, key)), ((other,), (key,))):
        with pytest.raises(DesignRejected, match="browser_result_invalid"):
            design_check(visits, keys, hardcoded=(), config=config)


def test_browser_qa_records_failed_step_and_pixel_limits():
    key, config, env, base, visit = setup()
    visit = visit.model_copy(update={"steps": ({"index": 0, "ok": False},), "status": "step_failed"})
    report = browser_qa(
        (visit,),
        (key,),
        baseline=base,
        environment=env,
        diffs={key: PixelDiff(100, 1, 2, 100, None, None)},
        config=config,
        exact=False,
    )
    behaviour = next(item for item in report.criteria if item.id == "behaviour:button")
    assert behaviour.keys == (key,) and behaviour.note == "step_failed:1"
    assert report.visual_diff[0].different == 2 and report.visual_diff[0].allowed == 1
    mismatch = browser_qa(
        (visit,),
        (key,),
        baseline=base,
        environment=env,
        diffs={key: PixelDiff(100, 1, 0, 100, None, "size_mismatch")},
        config=config,
        exact=True,
    )
    assert mismatch.visual_diff[0].different is None and mismatch.visual_diff[0].allowed is None
