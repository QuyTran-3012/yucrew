"""QA trên app thật: đúng route, đúng trạng thái, fixture thiếu và lỗi console."""

import shutil

import pytest

from aegisflow.contracts.entities import ErrorKind
from tests.design.qa_app_support import ROUTES, STATES, Lab, config, plan, state

pytestmark = pytest.mark.skipif(shutil.which("docker") is None, reason="Docker CLI unavailable")


@pytest.fixture(scope="module")
def lab(tmp_path_factory):
    instance = Lab(tmp_path_factory.mktemp("qa-routes"))
    try:
        yield instance
    finally:
        instance.close()


def _failed(qa):
    return [state(diff.comparison_key) for diff in qa.visual_diff if not diff.passed]


def test_only_real_route_changed_fails_exact_route_and_state(lab):
    cfg = config(*STATES)
    keys = lab.keys(cfg)
    baseline = lab.baseline(lab.app(), cfg, keys)
    result = lab.qa(lab.app(red=["/settings empty"]), cfg, baseline)

    assert result.qa is not None and not result.qa.passed
    assert len(result.qa.visual_diff) == len(ROUTES) * len(STATES)
    assert _failed(result.qa) == [("/settings", "empty")]
    # Trang preview không đổi và mọi ô khác vẫn đạt.
    assert [d.ratio for d in result.qa.visual_diff if state(d.comparison_key)[0] == "/preview"] == [0, 0]
    assert {c.result for c in result.qa.criteria} == {"pass"}


def test_provided_design_compared_at_same_route_and_state(lab):
    cfg = config(*STATES)
    keys = lab.keys(cfg)
    design = lab.baseline(lab.app(red=["/ success"]), cfg, keys, source="provided")
    result = lab.qa(lab.app(), cfg, design)

    assert result.qa is not None and not result.qa.passed
    assert result.qa.baseline_digest == design.digest
    assert _failed(result.qa) == [("/", "success")]
    assert [d.comparison_key for d in result.qa.visual_diff] == list(keys)


def test_state_without_fixture_is_blocked(lab):
    full = config(*STATES)
    baseline = lab.baseline(lab.app(), full, lab.keys(full))
    result = lab.qa(lab.app(), config("success"), baseline)

    assert result.qa is None and result.outcome.head_sha is None
    assert result.outcome.error_kind == ErrorKind.ENVIRONMENT_MISSING
    assert result.outcome.detail == "ui_state_unknown"


def test_state_without_baseline_fixture_is_unverified(lab):
    cfg = config(*STATES)
    baseline = lab.baseline(lab.app(), cfg, lab.keys(cfg, plan(states=("success",))))
    result = lab.qa(lab.app(), cfg, baseline)

    assert result.qa is not None and not result.qa.passed
    assert result.outcome.head_sha is None
    assert result.outcome.error_kind == ErrorKind.ENVIRONMENT_MISSING
    unverified = [c for c in result.qa.criteria if c.result == "unverified"]
    assert [c.note for c in unverified] == ["baseline_missing_key"] * len(ROUTES)


def test_console_error_on_real_route_fails_qa(lab):
    cfg = config(*STATES)
    baseline = lab.baseline(lab.app(), cfg, lab.keys(cfg))
    result = lab.qa(lab.app(error=["/settings success"]), cfg, baseline)

    assert result.qa is not None and not result.qa.passed
    errors = {state(r.url): r.console_errors for r in result.qa.routes if r.console_errors}
    assert errors == {("/settings", "success"): ("broken widget",)}
    # Ảnh không đổi: chỉ lỗi console làm QA đỏ.
    assert all(d.passed for d in result.qa.visual_diff)
    assert {c.result for c in result.qa.criteria} == {"pass"}
