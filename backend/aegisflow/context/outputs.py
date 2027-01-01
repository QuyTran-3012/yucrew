"""Kiểm tra bản nháp và bổ sung dữ kiện do worker giữ."""

import hashlib
import json
from collections.abc import Callable, Mapping
from copy import deepcopy
from dataclasses import dataclass, field
from functools import lru_cache
from typing import Any, Literal

from pydantic import ValidationError

from aegisflow.context.output_schema import BLOBS, OUTPUT_MODELS, WORKER_FIELDS, draft_schema
from aegisflow.contracts.artifacts import (
    ARTIFACT_KINDS,
    Acceptance,
    ArtifactError,
    DesignReview,
    DesignScope,
    MissingSkill,
    Plan,
    Skill,
    SystemDesign,
    digest_of,
    parse_artifact,
    read_artifact_json,
    validate_design_review,
    validate_plan_design,
    validate_system_design,
)

__all__ = [
    "WORKER_FIELDS",
    "OutputFacts",
    "OutputRejected",
    "Problem",
    "check_draft",
    "complete_output",
    "draft_schema",
]


@dataclass(frozen=True, order=True)
class Problem:
    path: str
    code: str


class OutputRejected(ValueError):
    def __init__(self, problems: tuple[Problem, ...]):
        self.problems = tuple(sorted(set(problems)))[:20]
        super().__init__(str(self.problems))


@dataclass(frozen=True)
class OutputFacts:
    design_scope: DesignScope | None = None
    designer: str | None = None
    design_library: Mapping[str, Mapping[str, str]] | None = None
    current_stack: Mapping[str, str] | None = None
    commit_files: tuple[str, ...] | None = None
    previous_design: SystemDesign | None = None
    design: SystemDesign | None = None
    design_digest: str | None = None
    same_cli: bool | None = None
    package_policy: Literal["declared-v1"] | None = None
    base_sha: str | None = None
    workflow: str | None = None
    config_digest: str | None = None
    plan_version: int | None = None
    baseline_digest: str | None = None
    task_key: str | None = None
    snapshot_id: str | None = None
    changed_files: tuple[str, ...] | None = None
    patch: bytes | None = None
    acceptance: Acceptance | None = None
    producers: Mapping[str, str] | None = None
    task_skills: Mapping[str, tuple[Skill, ...]] | None = None
    missing_skills: tuple[MissingSkill, ...] | None = None
    file_sha256: Mapping[str, str] = field(default_factory=dict)


# Câu cố định trong hợp đồng → mã cho model biết phải sửa gì.
_RULES = {
    "duplicate criterion id": "duplicate_id",
    "criterion requires exactly its declared check": "check_mismatch",
    "duplicate task key": "duplicate_id",
    "unknown dependency": "unknown_dependency",
    "dependency cycle": "dependency_cycle",
    "ui required exactly when touches_ui": "ui_mismatch",
    "repro must demonstrate failure before fix": "repro_not_failing",
}


@lru_cache
def _field_names(kind: str) -> frozenset[str]:
    schema = OUTPUT_MODELS[kind].model_json_schema()
    names: set[str] = set()

    def collect(node: Any) -> None:
        if isinstance(node, dict):
            names.update(node.get("properties", {}))
            for child in node.values():
                collect(child)
        elif isinstance(node, list):
            for child in node:
                collect(child)

    collect(schema)
    return frozenset(names)


def _path(parts: tuple[Any, ...], kind: str) -> str:
    names = _field_names(kind)
    value = ""
    for part in parts:
        if isinstance(part, int):
            value += f"[{part}]"
        elif isinstance(part, str) and part in names:
            value += ("." if value else "") + part
        else:
            break
    return value


def _worker_locations(data: Any, path: str) -> list[str]:
    nodes = [(data, "")]
    for part in path.split("."):
        array = part.endswith("[]")
        name = part.removesuffix("[]")
        next_nodes = []
        for obj, prefix in nodes:
            if not isinstance(obj, dict) or name not in obj:
                continue
            current = f"{prefix}.{name}" if prefix else name
            if array:
                if isinstance(obj[name], list):
                    next_nodes.extend((v, f"{current}[{i}]") for i, v in enumerate(obj[name]))
            else:
                next_nodes.append((obj[name], current))
        nodes = next_nodes
    return [path for _, path in nodes]


def _fill(kind: str, data: dict, facts: OutputFacts | None) -> None:
    zero = "0" * 64
    if kind == "system_design":
        if facts is not None and (facts.design_scope is None or facts.designer is None):
            raise ValueError("missing design facts")
        data.update(
            scope="delta" if facts is None else facts.design_scope,
            designer="worker" if facts is None else facts.designer,
        )
    elif kind == "system_design_review":
        if facts is not None and (facts.design_digest is None or facts.same_cli is None):
            raise ValueError("missing design review facts")
        data.update(
            design_digest=zero if facts is None else facts.design_digest,
            same_cli=False if facts is None else facts.same_cli,
        )
    elif kind == "acceptance":
        for index, item in enumerate(data["criteria"] if isinstance(data.get("criteria"), list) else ()):
            if isinstance(item, dict):
                if facts is not None and facts.producers is None:
                    raise ValueError("missing acceptance facts")
                producer = (
                    "worker" if facts is None else (facts.producers or {}).get(str(item.get("how_to_check")))
                )
                if facts is not None and producer is None:
                    path = f"criteria[{index}].how_to_check"
                    raise OutputRejected((Problem(path, "check_not_supported"),))
                item.update(check_revision=1, evidence_source=producer, producer=producer)
    elif kind == "plan":
        if facts is not None and any(
            x is None
            for x in (
                facts.base_sha,
                facts.workflow,
                facts.config_digest,
                facts.plan_version,
                facts.acceptance,
                facts.task_skills,
                facts.missing_skills,
            )
        ):
            raise ValueError("missing plan facts")
        acceptance_digest = zero
        if facts is not None:
            assert facts.acceptance is not None
            acceptance_digest = digest_of(facts.acceptance)
        data.update(
            package_policy=None if facts is None else facts.package_policy,
            version=1 if facts is None else facts.plan_version,
            digest=zero,
            base_sha="0" * 40 if facts is None else facts.base_sha,
            workflow="worker" if facts is None else facts.workflow,
            acceptance_digest=acceptance_digest,
            config_digest=zero if facts is None else facts.config_digest,
            baseline_digest=None if facts is None else facts.baseline_digest,
            missing_skills=[]
            if facts is None
            else [x.model_dump(mode="json") for x in facts.missing_skills or ()],
        )
        if facts is not None and facts.design_digest is not None:
            data["design_digest"] = facts.design_digest
        for task in data.get("tasks", []) if isinstance(data.get("tasks"), list) else []:
            if isinstance(task, dict):
                if facts is not None and task.get("key") not in (facts.task_skills or {}):
                    raise ValueError("missing task skills")
                task["skills"] = (
                    []
                    if facts is None
                    else [x.model_dump(mode="json") for x in (facts.task_skills or {})[task["key"]]]
                )
    elif kind == "repro":
        data["test_sha256"] = zero if facts is None else facts.file_sha256.get(str(data.get("file")), zero)
    elif kind == "tokens":
        data["digest"] = zero
    elif kind == "prototype":
        if facts is not None and (facts.patch is None or facts.snapshot_id is None):
            raise ValueError("missing prototype facts")
        data.update(
            patch_sha256=zero if facts is None else hashlib.sha256(facts.patch or b"").hexdigest(),
            snapshot_id="worker" if facts is None else facts.snapshot_id,
        )
    elif kind == "handoff":
        if facts is not None and (facts.task_key is None or facts.changed_files is None):
            raise ValueError("missing handoff facts")
        data.update(
            task_key="TASK-1" if facts is None else facts.task_key,
            changed_files=[] if facts is None else facts.changed_files,
        )


def check_draft(kind: str, content: str, facts: OutputFacts | None = None) -> object:
    if kind not in WORKER_FIELDS and kind not in BLOBS:
        raise ValueError("unknown output kind")
    raw = None
    try:
        raw = content.encode("utf-8")
    except UnicodeError:
        pass
    if raw is None:
        raise OutputRejected((Problem("", "invalid_utf8"),))
    if kind in BLOBS:
        if len(raw) > 1024 * 1024:
            raise OutputRejected((Problem("", "too_large"),))
        if not content.strip() or "\x00" in content:
            raise OutputRejected((Problem("", "text_blank" if not content.strip() else "invalid_text"),))
        return content
    problems: list[Problem] = []
    data = None
    try:
        data = read_artifact_json(raw)
    except ArtifactError as error:
        problems.append(Problem("", {"artifact_too_large": "too_large"}.get(error.code, error.code)))
    if problems:
        raise OutputRejected(tuple(problems))
    if not isinstance(data, dict):
        raise OutputRejected((Problem("", "object_type"),))
    for path in WORKER_FIELDS[kind]:
        problems.extend(Problem(loc, "worker_field") for loc in _worker_locations(data, path))
    if problems and kind in ("system_design", "system_design_review"):
        raise OutputRejected(tuple(problems))
    candidate = deepcopy(data)
    _fill(kind, candidate, facts if kind in ("system_design", "system_design_review") else None)
    if kind == "plan" and facts is not None and facts.design_digest is not None:
        candidate["design_digest"] = facts.design_digest
    try:
        model = OUTPUT_MODELS[kind].model_validate(candidate)
        if kind == "system_design" and facts is not None:
            assert isinstance(model, SystemDesign)
            _check_design_facts(model, facts)
        if kind == "system_design_review" and facts is not None:
            design = facts.design
            if design is None:
                raise ValueError("missing review design")
            assert isinstance(model, DesignReview)
            _check_design_link(lambda: validate_design_review(model, design))
        if kind == "plan" and facts is not None:
            assert isinstance(model, Plan)
            _check_design_link(lambda: validate_plan_design(model, facts.design))
    except OutputRejected as error:
        problems.extend(error.problems)
    except ValidationError as error:
        items = error.errors(include_url=False, include_context=True, include_input=False)
        parents = {item["loc"][:size] for item in items for size in range(len(item["loc"]))}
        for item in items:
            loc = item["loc"]
            typ = item["type"]
            if typ == "too_short" and loc in parents:
                continue  # phần tử con sai bị loại khỏi danh sách, không phải thiếu phần tử
            if typ == "extra_forbidden":
                loc = loc[:-1]
            code = {
                "extra_forbidden": "unknown_field",
                "missing": "required",
                "literal_error": "enum",
                "value_error": "invalid_value",
            }.get(
                typ, "invalid_type" if typ.endswith("_type") or typ.endswith("_parsing") else "invalid_value"
            )
            code = _RULES.get(item["msg"].removeprefix("Value error, "), code)
            if typ.startswith("design_"):
                code = typ
            entry = item.get("ctx", {}).get("entry") if typ.startswith("design_") else None
            problems.append(Problem(entry if isinstance(entry, str) else _path(loc, kind), code))
    except RecursionError:
        problems.append(Problem("", "invalid_artifact"))
    if problems:
        raise OutputRejected(tuple(problems))
    return data


def complete_output(kind: str, draft: object, facts: OutputFacts) -> bytes:
    if kind in BLOBS:
        if not isinstance(draft, str):
            raise ValueError("invalid draft")
        return draft.encode("utf-8")
    if kind not in WORKER_FIELDS or not isinstance(draft, dict):
        raise ValueError("invalid draft")
    if kind == "plan" and "design_digest" in draft:
        raise OutputRejected((Problem("design_digest", "worker_field"),))
    if kind in ("system_design", "system_design_review", "plan"):
        check_draft(kind, json.dumps(draft, ensure_ascii=False), facts)
    data = deepcopy(draft)
    _fill(kind, data, facts)
    problems = []
    if kind == "plan":
        assert facts.acceptance is not None
        known = {c.id for c in facts.acceptance.criteria}
        covered = set()
        for i, task in enumerate(data["tasks"]):
            for j, criterion in enumerate(task["criteria"]):
                covered.add(criterion)
                if criterion not in known:
                    problems.append(Problem(f"tasks[{i}].criteria[{j}]", "unknown_criterion"))
        if any(c.required and c.id not in covered for c in facts.acceptance.criteria):
            problems.append(Problem("tasks", "criterion_coverage"))
    if kind in ("repro", "prototype"):
        if facts.changed_files is None:
            raise ValueError("missing changed files")
        changed = set(facts.changed_files)
        if kind == "repro" and (data["file"] not in changed or data["file"] not in facts.file_sha256):
            problems.append(Problem("file", "file_not_changed"))
        if kind == "prototype":
            for i, change in enumerate(data["changes"]):
                if change["path"] not in changed:
                    problems.append(Problem(f"changes[{i}].path", "file_not_changed"))
            paths = {change["path"] for change in data["changes"]}
            for i, path in enumerate(data["preview_only_files"]):
                if path not in paths:
                    problems.append(Problem(f"preview_only_files[{i}]", "file_not_changed"))
    if problems:
        raise OutputRejected(tuple(problems))
    if kind in ("plan", "tokens"):
        data = refresh_digest(kind, data)
    return serialize_completed_output(kind, data)


def _check_design_link(check: Callable[[], None]) -> None:
    try:
        check()
    except ArtifactError as error:
        code, _, entry = error.code.partition(":")
        raise OutputRejected((Problem(entry or "design", code),)) from None


def _check_design_facts(design: SystemDesign, facts: OutputFacts) -> None:
    if any(
        value is None
        for value in (facts.design_scope, facts.design_library, facts.current_stack, facts.commit_files)
    ):
        raise ValueError("missing design validation facts")
    assert facts.design_scope is not None and facts.design_library is not None
    assert facts.current_stack is not None and facts.commit_files is not None
    try:
        validate_system_design(
            design,
            scope=facts.design_scope,
            library=facts.design_library,
            current_stack=facts.current_stack,
            commit_files=facts.commit_files,
            previous=facts.previous_design,
        )
    except ArtifactError as error:
        code, _, entry = error.code.partition(":")
        raise OutputRejected((Problem(entry or "design", code),)) from None


def serialize_completed_output(kind: str, data: dict[str, Any]) -> bytes:
    """Xác thực và ghi artifact hoàn chỉnh theo một dạng byte ổn định."""
    raw = json.dumps(data, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
    model = parse_artifact(kind, raw)
    return json.dumps(
        model.model_dump(mode="json"), sort_keys=True, separators=(",", ":"), ensure_ascii=False
    ).encode("utf-8")


def refresh_digest(kind: str, data: dict[str, Any]) -> dict[str, Any]:
    """Xác thực artifact và tính lại digest do worker giữ."""
    if kind not in ("plan", "tokens"):
        raise ValueError("unsupported digest kind")
    result = deepcopy(data)
    model = ARTIFACT_KINDS[kind].model_validate(result)
    result["digest"] = digest_of(model, {"digest"})
    return result
