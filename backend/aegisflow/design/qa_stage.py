"""Chạy Browser QA một lần trên ứng viên cuối."""

import hashlib
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass

from aegisflow.contracts.artifacts import BrowserCriterion, BrowserQa
from aegisflow.contracts.entities import ErrorKind
from aegisflow.design.app_server import node_image
from aegisflow.design.baselines import Baseline, capture_environment, comparable
from aegisflow.design.browser import visit as default_visit
from aegisflow.design.browser_image import browser_image
from aegisflow.design.bundle import prepare_design
from aegisflow.design.errors import DesignRejected
from aegisflow.design.pixels import compare_pixels
from aegisflow.design.shared_run import run_shared_visit, snapshot_commit
from aegisflow.design.shots import pack_shots
from aegisflow.design.verdict import behaviour_steps, browser_qa, qa_unverified
from aegisflow.execution.adapter import AdapterStopped
from aegisflow.execution.checks import CheckOutcome
from aegisflow.runtime.sandbox import Limits


@dataclass(frozen=True)
class QaRun:
    outcome: CheckOutcome
    qa: BrowserQa | None


def _blocked(code: str) -> QaRun:
    return QaRun(
        CheckOutcome(outputs={}, head_sha=None, error_kind=ErrorKind.ENVIRONMENT_MISSING, detail=code), None
    )


def run_browser_qa(
    *,
    docker,
    clone,
    base_sha,
    candidate_sha,
    plan,
    pack,
    prototype,
    workflow,
    config,
    tools,
    install,
    baseline: Baseline,
    read_expected: Callable[[str], bytes],
    grant,
    stop,
    deadline_s=900,
    image=browser_image,
    visit=default_visit,
    prepare=prepare_design,
    snapshot=snapshot_commit,
    remove_snapshot=None,
    packer=pack_shots,
    compare=compare_pixels,
    qa=browser_qa,
    app_image=node_image,
    behaviours=behaviour_steps,
) -> QaRun:
    end = time.monotonic() + deadline_s

    def remaining() -> float:
        if stop():
            raise AdapterStopped()
        value = end - time.monotonic()
        if value <= 0:
            raise DesignRejected("browser_timeout")
        return value

    def run_visit(item, bundle, browser, installed):
        remaining()
        return visit(
            docker,
            getattr(browser, "id", browser),
            config,
            bundle.keys,
            snapshot=item,
            app_image=app_image(docker),
            dependencies=installed,
            limits=Limits(),
            deadline_s=remaining(),
            steps=behaviours(config, bundle.keys),
            stop=stop,
        )

    try:
        remaining()
        try:
            bundle = prepare(plan, pack, config, workflow=workflow, dropped_tasks=(), provided=frozenset())
        except DesignRejected as exc:
            return _blocked(exc.code)
        if not bundle.keys:
            return _blocked("ui_not_planned")
        if prototype is not None and prototype.mode == "static_html":
            return _make_qa(baseline, bundle.keys, candidate_sha, packer, qa_unverified)
        expected: dict[str, bytes] = {}
        for key in bundle.keys:
            remaining()
            if not any(item.key == key for item in baseline.images):
                continue
            try:
                expected[key] = read_expected(key)
                baseline_image = next(item for item in baseline.images if item.key == key)
                if (
                    not expected[key]
                    or hashlib.sha256(expected[key]).hexdigest() != baseline_image.sha256
                    or len(expected[key]) != baseline_image.size_bytes
                ):
                    raise ValueError
            except Exception:
                return _blocked("baseline_corrupt")
        shared = run_shared_visit(
            docker=docker,
            clone=clone,
            base_sha=base_sha,
            head_sha=candidate_sha,
            grant=grant,
            bundle=bundle,
            install=install,
            image=lambda value: image(value, tools),
            run_visit=run_visit,
            remaining=remaining,
            snapshot=snapshot,
            remove=remove_snapshot,
        )
        if shared.code is not None and shared.environment_missing:
            return _blocked(shared.code)
        if shared.code is not None:
            note = f"{shared.code}\n{shared.detail}" if shared.detail else shared.code
            failed = BrowserQa(
                baseline_digest=baseline.digest,
                routes=(),
                visual_diff=(),
                criteria=(BrowserCriterion(id="app", result="fail", note=note),),
                passed=False,
            )
            return _result(failed, {}, candidate_sha, packer, qa_unverified)
        assert shared.browser is not None and shared.visits is not None
        browser, visits = shared.browser, shared.visits
        remaining()
        environment = capture_environment(browser, config)
        same = comparable(baseline, environment)
        pairs = {
            key: (expected[key], next(v.screenshot for v in visits if v.key == key))
            for key in bundle.keys
            if same and key in expected and any(v.key == key and v.screenshot is not None for v in visits)
        }
        diffs = {}
        if pairs:
            remaining()
            diffs = compare(docker, browser, pairs)
        remaining()
        result = qa(
            visits,
            bundle.keys,
            baseline=baseline,
            environment=environment,
            diffs=diffs,
            config=config,
            exact=workflow == "refactor",
        )
        images = {v.key: v.screenshot for v in visits if v.screenshot is not None}
        return _result(result, images, candidate_sha, packer, qa_unverified)
    except DesignRejected as exc:
        return _blocked(exc.code)


def _make_qa(baseline, keys, head, packer, unverified):
    result = BrowserQa(
        baseline_digest=baseline.digest,
        routes=(),
        visual_diff=(),
        criteria=tuple(
            BrowserCriterion(id="static:" + str(index), result="unverified", note="static_html_only")
            for index, _ in enumerate(keys)
        ),
        passed=False,
    )
    return _result(result, {}, head, packer, unverified)


def _result(result, images: Mapping[str, bytes], head, packer, unverified) -> QaRun:
    outputs = {"browser_qa.json": result.model_dump_json().encode(), "screenshots": packer(images)}
    if unverified(result):
        notes = [item.note for item in result.criteria if item.result == "unverified"]
        return QaRun(
            CheckOutcome(
                outputs=outputs,
                head_sha=None,
                error_kind=ErrorKind.ENVIRONMENT_MISSING,
                detail=notes[0] if notes else "environment_missing",
            ),
            result,
        )
    return QaRun(CheckOutcome(outputs=outputs, head_sha=head, error_kind=None, detail=None), result)
