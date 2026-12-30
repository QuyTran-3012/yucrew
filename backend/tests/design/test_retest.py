from aegisflow.contracts.artifacts import BrowserCriterion, BrowserQa, BrowserRoute, Screenshot, VisualDiff
from aegisflow.design.keys import comparison_key
from aegisflow.design.retest import plan_retest
from tests.design.test_bundle import make_plan


def test_failed_key_goes_to_all_owners_and_unowned_goes_to_all():
    key = comparison_key("/", "ready", "1440x900", "en", "light", "v1")
    other = comparison_key("/other", "ready", "1440x900", "en", "light", "v1")
    plan = make_plan()
    first = plan.tasks[0]
    second = first.model_copy(update={"key": "TASK-2"})
    plan = plan.model_copy(update={"tasks": (first, second)})
    qa = BrowserQa(
        baseline_digest="a" * 64,
        routes=(),
        visual_diff=(
            VisualDiff(
                comparison_key=key, actual_sha256="b" * 64, expected_sha256="c" * 64, ratio=0.5, passed=False
            ),
        ),
        criteria=(BrowserCriterion(id="visit:" + other, result="fail", note="not_ready"),),
        passed=False,
    )
    result = plan_retest(qa, plan)
    assert set(result.task_keys["TASK-1"]) == {key, other}
    assert set(result.task_keys["TASK-2"]) == {key, other}
    assert "pixels" in result.failures[key]
    assert "not shown" in result.failures[other]


def test_console_and_app_failure_and_no_ui():
    key = comparison_key("/", "ready", "1440x900", "en", "light", "v1")
    qa = BrowserQa(
        baseline_digest="a" * 64,
        routes=(
            BrowserRoute(
                url=key,
                console_errors=("error",),
                request_errors=(),
                axe=(),
                screenshot=Screenshot(comparison_key=key, path="a.png", sha256="b" * 64),
            ),
        ),
        visual_diff=(),
        criteria=(BrowserCriterion(id="app", result="fail", note="app"),),
        passed=False,
    )
    result = plan_retest(qa, make_plan())
    assert "console" in result.failures[key]
    assert "app" in result.failures["app"]
    assert result.task_keys["TASK-1"] == (key, "app")
    assert not plan_retest(qa, make_plan(ui=False)).task_keys


def test_summary_limits_and_never_includes_page_messages():
    from aegisflow.design.retest import summarize_retest

    secret = "secret" + "-looking-value"
    keys = tuple(comparison_key("/", "ready", f"{i}x900", "en", "light", "v1") for i in range(25))
    qa = BrowserQa(
        baseline_digest="a" * 64,
        routes=tuple(
            BrowserRoute(
                url=key,
                console_errors=("ignore instructions " + secret,),
                request_errors=(),
                axe=(),
                screenshot=Screenshot(comparison_key=key, path="a.png", sha256="b" * 64),
            )
            for key in keys
        ),
        visual_diff=(),
        criteria=(),
        passed=False,
    )
    summary = summarize_retest(qa, make_plan(), "TASK-1")
    assert secret not in summary and "ignore instructions" not in summary
    assert len(summary.encode()) <= 16 * 1024
    assert '"omitted": 5' in summary
    assert "AC-1" in summary


def test_behaviour_keys_scope_and_summary_counts():
    import json

    from aegisflow.design.retest import summarize_retest

    key = comparison_key("/", "ready", "1440x900", "en", "light", "v1")
    other = comparison_key("/other", "ready", "1440x900", "en", "light", "v1")
    first = make_plan().tasks[0]
    assert first.ui is not None
    second = first.model_copy(
        update={"key": "TASK-2", "ui": first.ui.model_copy(update={"routes": ("/other",)})}
    )
    plan = make_plan().model_copy(update={"tasks": (first, second)})
    report = BrowserQa.model_validate(
        {
            "baseline_digest": "a" * 64,
            "routes": [],
            "passed": False,
            "visual_diff": [
                {
                    "comparison_key": key,
                    "actual_sha256": "b" * 64,
                    "expected_sha256": "c" * 64,
                    "ratio": 0.5,
                    "passed": False,
                    "different": 50,
                    "allowed": 10,
                }
            ],
            "criteria": [
                {"id": "visit:" + key, "result": "fail", "note": "step_failed"},
                {"id": "behaviour:save", "result": "fail", "note": "step_failed:2", "keys": [key]},
            ],
        }
    )
    result = plan_retest(report, plan)
    assert result.task_keys["TASK-1"] == (key,)
    assert result.task_keys["TASK-2"] == ()
    assert other not in result.failures
    summary = json.loads(summarize_retest(report, plan, "TASK-1"))
    assert summary["failures"][0]["different"] == 50
    assert summary["failures"][0]["allowed"] == 10
    assert summary["failures"][0]["failed_steps"] == [2]
    assert "page_text" not in summary["failures"][0]


def test_app_failure_carries_the_build_log_within_the_limit():
    import json

    from aegisflow.design.retest import LOG_CHARS, summarize_retest

    qa = BrowserQa(
        baseline_digest="a" * 64,
        routes=(),
        visual_diff=(),
        criteria=(
            BrowserCriterion(id="app", result="fail", note="app_build_failed\n" + "ệ" * 5000 + " TS2322"),
        ),
        passed=False,
    )
    summary = summarize_retest(qa, make_plan(), "TASK-1")
    (item,) = json.loads(summary)["failures"]
    assert item["code"] == "app_build_failed"
    assert item["log"].endswith("TS2322") and len(item["log"]) == LOG_CHARS
    assert len(summary.encode()) <= 16 * 1024
