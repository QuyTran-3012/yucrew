"""Xác định phạm vi sửa từ báo cáo QA."""

import json
from collections import Counter

from aegisflow.contracts.artifacts import Acceptance, BrowserQa, Plan
from aegisflow.contracts.base import Contract
from aegisflow.design.keys import parse_key
from aegisflow.design.verdict import clean_text

# Chữ có dấu thành \\uXXXX trong JSON (gấp 6), nên mức này vẫn lọt giới hạn 16 KiB.
LOG_CHARS = 2000


class RetestPlan(Contract):
    failures: dict[str, tuple[str, ...]]
    task_keys: dict[str, tuple[str, ...]]


def plan_retest(report: BrowserQa, plan: Plan) -> RetestPlan:
    failures: dict[str, list[str]] = {}

    def add(key: str, reason: str) -> None:
        reasons = failures.setdefault(key, [])
        if reason not in reasons:
            reasons.append(reason)

    for diff in report.visual_diff:
        if not diff.passed:
            add(diff.comparison_key, "pixels")
    for route in report.routes:
        for reason, findings in (
            ("console", route.console_errors),
            ("request", route.request_errors),
            ("axe", route.axe),
        ):
            if findings:
                add(route.screenshot.comparison_key, reason)
    for criterion in report.criteria:
        if criterion.result != "fail":
            continue
        if criterion.id.startswith("visit:"):
            add(criterion.id[6:], "behaviour" if criterion.note == "step_failed" else "not shown")
        elif criterion.id == "app":
            add("app", "app")
        elif criterion.id.startswith("behaviour:"):
            for key in criterion.keys or (criterion.id,):
                add(key, "behaviour")
    ui_tasks = tuple(task for task in plan.tasks if task.ui is not None)
    owned: dict[str, list[str]] = {task.key: [] for task in ui_tasks}
    for key in failures:
        try:
            parts = parse_key(key)
        except ValueError:
            parts = None
        owners = [
            task
            for task in ui_tasks
            if parts is not None
            and task.ui is not None
            and parts.route in task.ui.routes
            and parts.state in task.ui.states
        ]
        for task in owners or ui_tasks:
            owned[task.key].append(key)
    return RetestPlan(
        failures={key: tuple(value) for key, value in failures.items()},
        task_keys={key: tuple(value) for key, value in owned.items()},
    )


def summarize_retest(
    report: BrowserQa, plan: Plan, task_key: str, acceptance: Acceptance | None = None
) -> str:
    """Chỉ đưa dữ liệu cần sửa vào prompt, không đưa văn bản từ trang."""
    result = plan_retest(report, plan)
    keys = result.task_keys.get(task_key, ())
    task = next((item for item in plan.tasks if item.key == task_key), None)
    routes = {item.screenshot.comparison_key: item for item in report.routes}
    diffs = {item.comparison_key: item for item in report.visual_diff}
    items = []
    for key in keys[:20]:
        item: dict[str, object] = {"key": key, "reasons": result.failures[key]}
        try:
            parts = parse_key(key)
            item.update(
                route=clean_text(parts.route),
                state=clean_text(parts.state),
                viewport=clean_text(parts.viewport),
            )
        except ValueError:
            item["scope"] = "app" if key == "app" else "unmapped"
        if key == "app":
            # Log của lệnh dựng, cùng nguồn với log test mà agent vẫn nhận; không phải chữ trên trang.
            note = next((c.note for c in report.criteria if c.id == "app" and c.result == "fail"), "")
            code, _, log = note.partition("\n")
            item["code"] = clean_text(code)
            if log:
                item["log"] = log[-LOG_CHARS:]
        route = routes.get(key)
        if route:
            item["console_count"] = len(route.console_errors)
            item["request_count"] = len(route.request_errors)
            item["axe_rules"] = dict(Counter(clean_text(finding.rule) for finding in route.axe))
            item["actual_sha256"] = route.screenshot.sha256
        diff = diffs.get(key)
        if diff:
            item.update(
                ratio=diff.ratio,
                actual_sha256=diff.actual_sha256,
                expected_sha256=diff.expected_sha256,
                different=diff.different,
                allowed=diff.allowed,
            )
        item["failed_steps"] = sorted(
            {
                int(c.note.split(":", 1)[1])
                for c in report.criteria
                if c.result == "fail"
                and key in c.keys
                and c.note.startswith("step_failed:")
                and c.note.split(":", 1)[1].isdigit()
            }
        )
        items.append(item)
    texts = {c.id: c.text for c in acceptance.criteria} if acceptance else {}
    criteria = (
        [clean_text(f"{value}: {texts[value]}" if value in texts else value) for value in task.criteria]
        if task and keys
        else []
    )
    while True:
        output = json.dumps(
            {"failures": items, "criteria": criteria, "omitted": len(keys) - len(items)}, ensure_ascii=True
        )
        if len(output.encode()) <= 16 * 1024:
            return output
        if items:
            items.pop()
        elif criteria:
            criteria.pop()
        else:
            return json.dumps({"failures": [], "criteria": [], "omitted": len(keys)})
