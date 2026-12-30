"""Chuyển dữ liệu trình duyệt thành bằng chứng."""

import hashlib
import json
import unicodedata
from collections.abc import Mapping, Sequence

from aegisflow.context.projection import mask_secrets
from aegisflow.contracts.artifacts import (
    AxeFinding,
    BrowserCriterion,
    BrowserQa,
    BrowserRoute,
    DesignCheck,
    HardcodedValue,
    Screenshot,
    VisualDiff,
)
from aegisflow.design.baselines import Baseline, CaptureEnvironment, comparable
from aegisflow.design.browser import Visit
from aegisflow.design.errors import DesignRejected
from aegisflow.design.keys import parse_key
from aegisflow.design.pixels import PixelDiff, within
from aegisflow.design.prototype import _limited
from aegisflow.design.ui_config import UiConfig, UiStep


def clean_text(value: object) -> str:
    text = mask_secrets(str(value).encode("utf-8", errors="replace")).decode("utf-8", errors="replace")
    return "".join(c for c in text if unicodedata.category(c) != "Cc")[:500]


def _shot(visit: Visit) -> Screenshot:
    assert visit.screenshot is not None
    digest = hashlib.sha256(visit.screenshot).hexdigest()
    return Screenshot(comparison_key=visit.key, path=f"{digest}.png", sha256=digest)


def _axe(visit: Visit, config: UiConfig) -> tuple[AxeFinding, ...]:
    excluded = {e.rule for e in config.axe_exceptions}
    result = []
    for item in visit.axe[:50]:
        rule = clean_text(item.get("rule", "")).strip()
        if not rule or rule in excluded:
            continue
        impact = item.get("impact")
        if impact not in ("minor", "moderate", "serious", "critical"):
            impact = "serious"
        result.append(
            AxeFinding(rule=rule, impact=impact, target=clean_text(item.get("target", "")) or "[empty]")
        )
    return tuple(result)


def visit_problem(visit: Visit) -> str | None:
    if visit.http_status is None:
        return "not_ready"
    if not 200 <= visit.http_status < 400:
        return "http_status"
    if visit.final_path != parse_key(visit.key).route:
        return "redirected"
    if visit.unstable or visit.status == "capture_unstable":
        return "unstable"
    if visit.status == "step_failed" or any(step.get("ok") is False for step in visit.steps):
        return "step_failed"
    if visit.status != "ok":
        return "not_ready"
    if visit.screenshot is None:
        return "no_screenshot"
    return None


def _requests(visit: Visit) -> list[str]:
    return [
        clean_text(json.dumps(item, ensure_ascii=True, sort_keys=True)) or "[empty]"
        for item in visit.request_errors
    ]


def design_check(
    visits: Sequence[Visit], keys: Sequence[str], *, hardcoded: tuple[HardcodedValue, ...], config: UiConfig
) -> DesignCheck:
    if len(keys) > 64 or len(visits) > 64:
        raise DesignRejected("ui_matrix_too_large")
    by_key = {v.key: v for v in visits}
    if len(by_key) != len(visits) or len(set(keys)) != len(keys) or set(by_key) - set(keys):
        raise DesignRejected("browser_result_invalid")
    errors: list[str] = []
    for key in keys:
        visit = by_key.get(key)
        problem = visit_problem(visit) if visit else "not_ready"
        if problem:
            errors.append(clean_text(f"{problem}: {key}"))
    for visit in visits:
        errors.extend(clean_text(x) or "[empty]" for x in visit.console_errors)
        errors.extend(_requests(visit))
    axe = tuple(f for visit in visits for f in _axe(visit, config))[:50]
    shots = tuple(_shot(v) for v in visits if v.screenshot is not None)
    return DesignCheck(
        hardcoded_values=hardcoded[:50],
        axe=axe,
        console_errors=_limited(errors),
        screenshots=shots,
        passed=bool(shots) and not (hardcoded or axe or errors),
    )


def _criterion_id(value: str) -> str:
    digest = hashlib.sha256(value.encode()).hexdigest()[:16]
    shortened = len(value) > 500
    value = clean_text(value).strip() or "unknown"
    if shortened:
        value = value[:483] + ":" + digest
    return value


def behaviour_steps(config: UiConfig, keys: Sequence[str]) -> dict[str, tuple[UiStep, ...]]:
    joined: dict[tuple[str, str], tuple[UiStep, ...]] = {}
    for behaviour in config.behaviours.values():
        pair = (behaviour.route, behaviour.state)
        joined[pair] = (*joined.get(pair, ()), *behaviour.steps)
    result = {}
    for key in keys:
        parsed = parse_key(key)
        result[key] = joined.get((parsed.route, parsed.state), ())
    return result


def browser_qa(
    visits: Sequence[Visit],
    keys: Sequence[str],
    *,
    baseline: Baseline,
    environment: CaptureEnvironment,
    diffs: Mapping[str, PixelDiff],
    config: UiConfig,
    exact: bool,
) -> BrowserQa:
    if len(keys) > 64 or len(visits) > 64:
        raise DesignRejected("ui_matrix_too_large")
    by_key = {v.key: v for v in visits}
    base = {image.key: image for image in baseline.images}
    if (
        len(by_key) != len(visits)
        or len(set(keys)) != len(keys)
        or set(by_key) - set(keys)
        or set(diffs) - set(by_key)
        or any(k not in base or by_key[k].screenshot is None for k in diffs)
    ):
        raise DesignRejected("browser_result_invalid")
    same_env = comparable(baseline, environment)
    if same_env and set(diffs) != {k for k, v in by_key.items() if v.screenshot is not None and k in base}:
        raise DesignRejected("browser_result_invalid")
    criteria: list[BrowserCriterion] = []
    routes: list[BrowserRoute] = []
    visuals: list[VisualDiff] = []
    for key in keys:
        v = by_key.get(key)
        problem = visit_problem(v) if v else "not_ready"
        criteria.append(
            BrowserCriterion(
                id=_criterion_id("visit:" + key), result="fail" if problem else "pass", note=problem or "ok"
            )
        )
        if key not in base:
            criteria.append(
                BrowserCriterion(
                    id=_criterion_id("baseline:" + key), result="unverified", note="baseline_missing_key"
                )
            )
        if v and v.screenshot is not None:
            routes.append(
                BrowserRoute(
                    url=key,
                    console_errors=_limited([clean_text(x) or "[empty]" for x in v.console_errors]),
                    request_errors=_limited(_requests(v)),
                    axe=_axe(v, config),
                    screenshot=_shot(v),
                )
            )
            if same_env and key in diffs:
                diff = diffs[key]
                ratio = (
                    1.0
                    if diff.reason == "size_mismatch"
                    else (diff.different / diff.total if diff.total else 1.0)
                )
                visuals.append(
                    VisualDiff(
                        comparison_key=key,
                        actual_sha256=_shot(v).sha256,
                        expected_sha256=base[key].sha256,
                        ratio=ratio,
                        passed=within(diff, 0 if exact else config.threshold_ppm),
                        different=None if diff.reason == "size_mismatch" else diff.different,
                        allowed=None
                        if diff.reason == "size_mismatch"
                        else (diff.total * (0 if exact else config.threshold_ppm) // 1_000_000),
                    )
                )
    if not same_env:
        criteria.append(BrowserCriterion(id="environment", result="unverified", note="environment_differs"))
    offsets: dict[tuple[str, str], int] = {}
    for name, behaviour in config.behaviours.items():
        pair = (behaviour.route, behaviour.state)
        preceding = offsets.get(pair, 0)
        offsets[pair] = preceding + len(behaviour.steps)
        matching = [
            k for k in keys if (parse_key(k).route, parse_key(k).state) == (behaviour.route, behaviour.state)
        ]
        if not matching:
            continue
        outcomes = []
        failed_keys = []
        failed_steps = []
        for key in matching:
            visit = by_key.get(key)
            steps = visit.steps[preceding : preceding + len(behaviour.steps)] if visit else ()
            failed = [i for i, step in enumerate(steps, 1) if step.get("ok") is False]
            if failed:
                failed_keys.append(key)
                failed_steps.extend(failed)
            outcomes.append(
                "fail"
                if any(s.get("ok") is False for s in steps)
                else "pass"
                if len(steps) == len(behaviour.steps) and all(s.get("ok") is True for s in steps)
                else "unverified"
            )
        result = "fail" if "fail" in outcomes else "unverified" if "unverified" in outcomes else "pass"
        criteria.append(
            BrowserCriterion(
                id=_criterion_id("behaviour:" + name),
                result=result,
                note=f"step_failed:{min(failed_steps)}" if failed_steps else result,
                keys=tuple(failed_keys),
            )
        )
    for exc in config.axe_exceptions:
        if any(item.get("rule") == exc.rule for v in visits for item in v.axe):
            criteria.append(
                BrowserCriterion(
                    id=_criterion_id("axe:" + exc.rule), result="skip", note=clean_text(exc.reason)
                )
            )
    passed = (
        bool(routes)
        and all(not (r.console_errors or r.request_errors or r.axe) for r in routes)
        and all(v.passed for v in visuals)
        and all(c.result not in ("fail", "unverified") for c in criteria)
    )
    return BrowserQa(
        baseline_digest=baseline.digest,
        routes=tuple(routes),
        visual_diff=tuple(visuals),
        criteria=tuple(criteria),
        passed=passed,
    )


def qa_unverified(qa: BrowserQa) -> bool:
    return (
        not any(r.console_errors or r.request_errors or r.axe for r in qa.routes)
        and all(v.passed for v in qa.visual_diff)
        and not any(c.result == "fail" for c in qa.criteria)
        and any(c.result == "unverified" for c in qa.criteria)
    )
