"""Thu thập bằng chứng chỉ đọc cho phiếu chẩn đoán."""

import json
import os
import re
from collections.abc import Callable
from typing import Any

from pydantic import model_validator
from sqlalchemy import Connection, select

from aegisflow.context.projection import mask_secrets
from aegisflow.contracts.base import Contract
from aegisflow.db import tables as t
from aegisflow.orchestration.claim import Lease
from aegisflow.orchestration.quota_outcome import stored_error
from aegisflow.orchestration.registry import workflow_outputs


class Piece(Contract):
    id: str
    text: str


class Task(Contract):
    key: str
    title: str
    status: str
    dependencies: tuple[str, ...]
    acceptance: tuple[str, ...] = ()
    allowed_files: tuple[str, ...] = ()


class Case(Contract):
    request_key: str
    request_type: str
    objective: str | None
    constraints: tuple[str, ...]
    acceptance: tuple[str, ...]
    stage: str
    task: Task | None
    other_tasks: tuple[Task, ...]
    error_kind: str | None
    exit_code: int | None
    pieces: tuple[Piece, ...]

    @model_validator(mode="before")
    @classmethod
    def clean_values(cls, value: Any) -> Any:
        def clean(item: Any) -> Any:
            if isinstance(item, Piece):
                try:
                    data = json.loads(item.text)
                except (ValueError, TypeError):
                    text = clean_evidence(item.text)
                else:
                    text = json.dumps(clean(data), ensure_ascii=False)
                return {"id": clean_evidence(item.id), "text": text}
            if isinstance(item, Contract):
                item = item.model_dump()
            if isinstance(item, str):
                return clean_evidence(item)
            if isinstance(item, dict):
                return {key: clean(v) for key, v in item.items()}
            if isinstance(item, (list, tuple)):
                return tuple(clean(v) for v in item)
            return item

        if isinstance(value, dict) and isinstance(value.get("pieces"), (list, tuple)):
            value = dict(value)
            value["pieces"] = tuple(Piece.model_validate(piece) for piece in value["pieces"])
        return clean(value)


def clean_evidence(value: str) -> str:
    value = mask_secrets(value.encode()).decode("utf-8", "replace")
    for root in (os.path.expanduser("~"), os.environ.get("YUCREW_DATA_DIR")):
        if root and os.path.isabs(root) and root != "/":
            root = root.rstrip("/")
            value = re.sub(
                r"(?<![\w/])" + re.escape(root) + r"(?=/|[\s\"'<>;,)]|$)(?:/[^\s\"'<>;,)]*)?",
                "[path withheld]",
                value,
            )
    value = re.sub(r"(?<![\w@])/(?:workspace|build)/", "", value)
    value = re.sub(
        r"(?<![\w/])/(?:"
        r"(?:home|Users)/[^/\s\"'<>;,)] +/[^\s\"'<>;,)] +|"
        r"(?:root|tmp)/[^\s\"'<>;,)] +|"
        r"var/(?:lib|log|run|tmp|folders|cache)/[^\s\"'<>;,)] +|"
        r"(?:opt|mnt|srv)/[^/\s\"'<>;,)] +/[^\s\"'<>;,)] +|"
        r"run/(?:user|docker|secrets)/[^\s\"'<>;,)] +)",
        "[path withheld]",
        value,
        flags=re.VERBOSE,
    )
    value = re.sub(r"(?i)\b[A-Z]:\\[^\s\"'<>]+", "[path withheld]", value)
    value = re.sub(r"(?<![\w@/])\b[\w.+-]+@[\w.-]+\.[A-Za-z]{2,}\b", "[email withheld]", value)
    return value


def _piece(id_: str, value: str, budget: int) -> Piece | None:
    raw = value.encode()
    limit = min(4096, budget)
    if limit < 80:
        return None
    if len(raw) > limit:
        # Giữ cuối và vùng quanh lỗi đầu tiên.
        match = re.search(rb"error|failed|failure|exception", raw, re.I)
        center = raw[max(0, match.start() - 300) : match.start() + 700] if match else b""
        start = max(0, match.start() - 300) if match else 0
        tail_start = max(start + len(center), len(raw) - max(0, limit - len(center) - 100))
        tail = raw[tail_start:]
        center = center.decode("utf-8", "ignore").encode()
        tail = tail.decode("utf-8", "ignore").encode()
        omitted = len(raw) - len(center) - len(tail)
        raw = center + f"\n[cut {omitted} bytes]\n".encode() + tail
    return Piece(id=id_, text=raw.decode("utf-8", "ignore"))


def add_code_map(case: Case, extra: Piece | None) -> Case:
    if extra is None:
        return case
    remaining = 24576 - sum(len(piece.text.encode()) for piece in case.pieces)
    text = clean_evidence(extra.text)
    limit = min(4096, max(0, remaining))
    lines = []
    for line in text.splitlines():
        candidate = "\n".join((*lines, line))
        if len(candidate.encode()) > limit:
            break
        lines.append(line)
    text = "\n".join(lines)
    if not text or (extra.id == "code_map" and len(text.encode()) < 80):
        return case
    piece = Piece(id=extra.id, text=text)
    pieces = list(case.pieces)
    index = next((i for i, item in enumerate(pieces) if item.id != "history"), len(pieces))
    pieces.insert(index, piece)
    return case.model_copy(update={"pieces": tuple(pieces)})


def collect(
    conn: Connection,
    project_id: str,
    request_id: str,
    run_id: str,
    *,
    registry: Any,
    read_artifact: Callable[[Any], bytes],
) -> Case | None:
    row = conn.execute(
        select(
            t.request,
            t.stage_run.c.id.label("run_id"),
            t.stage_run.c.stage_id,
            t.stage_run.c.task_id,
            t.stage_run.c.plan_version,
        )
        .join(
            t.stage_run,
            (t.stage_run.c.project_id == t.request.c.project_id)
            & (t.stage_run.c.request_id == t.request.c.id),
        )
        .where(t.request.c.project_id == project_id, t.request.c.id == request_id, t.stage_run.c.id == run_id)
    ).first()
    if row is None or row.stage_id not in registry.stages:
        return None
    attempt = conn.execute(
        select(t.attempt)
        .where(
            t.attempt.c.project_id == project_id,
            t.attempt.c.request_id == request_id,
            t.attempt.c.stage_run_id == run_id,
            t.attempt.c.ended_at.is_not(None),
        )
        .order_by(t.attempt.c.generation.desc())
        .limit(1)
    ).first()
    if attempt is None:
        return None
    plan = (
        conn.execute(
            select(t.plan.c.payload).where(
                t.plan.c.project_id == project_id,
                t.plan.c.request_id == request_id,
                t.plan.c.version == row.plan_version,
            )
        ).scalar_one_or_none()
        or {}
    )
    tasks = conn.execute(
        select(t.task)
        .where(t.task.c.project_id == project_id, t.task.c.request_id == request_id)
        .order_by(t.task.c.key)
    ).all()
    artifacts = conn.execute(
        select(t.artifact)
        .where(t.artifact.c.project_id == project_id, t.artifact.c.request_id == request_id)
        .order_by(t.artifact.c.created_at.desc(), t.artifact.c.id.desc())
    ).all()
    runtime = conn.execute(
        select(t.runtime_attempt.c.exit_code).where(
            t.runtime_attempt.c.project_id == project_id, t.runtime_attempt.c.attempt_id == attempt.id
        )
    ).scalar_one_or_none()
    stored = stored_error(
        conn,
        Lease(
            project_id=project_id,
            request_id=request_id,
            run_id=run_id,
            attempt_id=attempt.id,
            generation=attempt.generation,
            policy_epoch=attempt.policy_epoch,
            expires_at=attempt.ended_at,
        ),
    )
    plan_tasks = {item["key"]: item for item in plan.get("tasks", [])}
    acceptance_row = next((a for a in artifacts if a.kind == "acceptance" and a.content), None)
    criteria = (acceptance_row.content or {}).get("criteria", []) if acceptance_row else []
    criteria_by_id = {c["id"]: c["text"] for c in criteria}
    task_values = []
    for task in tasks:
        spec = plan_tasks.get(task.key, {})
        task_values.append(
            (
                task.id,
                Task(
                    key=task.key,
                    title=task.title,
                    status=task.status,
                    dependencies=tuple(x for x in spec.get("depends_on", [])),
                    acceptance=tuple(
                        criteria_by_id[x] for x in spec.get("criteria", []) if x in criteria_by_id
                    ),
                    allowed_files=tuple(x for x in spec.get("allowed_files", [])),
                ),
            )
        )
    current = next((x for id_, x in task_values if id_ == row.task_id), None)
    candidates: list[tuple[str, str]] = []
    reports = [a for a in artifacts if a.stage_run_id == run_id and a.attempt_id == attempt.id]
    verify = next((a for a in reports if a.kind == "verify" and a.content), None)
    if verify:
        for i, command in enumerate(verify.content.get("commands", [])):
            if command.get("exit_code") != 0:
                candidates.append(
                    (
                        f"check-{i + 1}",
                        json.dumps(
                            {
                                "cmd": command.get("cmd", ""),
                                "exit_code": command.get("exit_code"),
                                "output_tail": command.get("output_tail", ""),
                            },
                            ensure_ascii=False,
                        ),
                    )
                )

    if verify:
        for name, entries in (
            ("suite", verify.content.get("suites", [])),
            ("library", verify.content.get("library", [])),
            ("library-omitted", verify.content.get("library_omitted", [])),
        ):
            for i, entry in enumerate(entries):
                if name == "suite":
                    problem = entry.get("failed", 0) > 0 or entry.get("skipped", 0) > 0
                elif name == "library":
                    problem = (
                        entry.get("state") not in ("passed", "sample_only")
                        or bool(entry.get("findings"))
                        or bool(entry.get("omitted"))
                    )
                else:
                    problem = True
                if problem:
                    candidates.append((f"{name}-{i + 1}", json.dumps(entry, ensure_ascii=False)))
    browser = next((a for a in reports if a.kind == "browser_qa" and a.content), None)
    if browser:
        for i, route in enumerate(browser.content.get("routes", [])):
            for field in ("console_errors", "request_errors", "axe"):
                for j, item in enumerate(route.get(field, [])):
                    candidates.append(
                        (
                            f"browser-{i + 1}-{field.replace('_', '-')}-{j + 1}",
                            json.dumps({"url": route.get("url"), "problem": item}, ensure_ascii=False),
                        )
                    )
        for field in ("visual_diff", "criteria"):
            for i, item in enumerate(browser.content.get(field, [])):
                problem = (
                    not item.get("passed")
                    if field == "visual_diff"
                    else item.get("result") in ("fail", "unverified")
                )
                if problem:
                    candidates.append(
                        (f"browser-{field.replace('_', '-')}-{i + 1}", json.dumps(item, ensure_ascii=False))
                    )
    security = next((a for a in reports if a.kind == "security" and a.content), None)
    if security:
        for i, item in enumerate(security.content.get("findings", [])):
            if item.get("status") == "open" and item.get("severity") in ("high", "critical"):
                candidates.append((f"security-{i + 1}", json.dumps(item, ensure_ascii=False)))

    review = next((a for a in reports if a.kind == "review" and a.content), None)
    if review:
        for i, finding in enumerate(review.content.get("must_fix", [])):
            candidates.append(
                (
                    f"finding-{i + 1}",
                    json.dumps(
                        {key: value for key, value in finding.items()},
                        ensure_ascii=False,
                    ),
                )
            )

    diffs = [
        a
        for a in artifacts
        if a.kind in ("diff", "handoff", "unfinished_diff")
        and (a.task_id == row.task_id if row.task_id is not None else a.task_id is not None)
    ]
    task_ids = [row.task_id] if row.task_id is not None else [task.id for task in tasks]
    for task_index, task_id in enumerate(task_ids):
        for kind in ("handoff", "unfinished_diff", "diff"):
            matches = [a for a in diffs if a.kind == kind and a.task_id == task_id]
            artifact = next(
                (a for a in matches if a.attempt_id == attempt.id and a.stage_run_id == run_id), None
            )
            fallback = artifact is None
            artifact = artifact or next((a for a in matches if a.created_at <= attempt.ended_at), None)
            if artifact:
                try:
                    content = (
                        json.dumps(artifact.content, ensure_ascii=False)
                        if artifact.content is not None
                        else read_artifact(artifact).decode("utf-8", "replace")
                    )
                except Exception:
                    content = "artifact unavailable"
                if fallback:
                    content = "Earlier artifact from same task: " + content
                piece_id = kind if row.task_id is not None else f"task-{task_index + 1}-{kind}"
                candidates.append((piece_id, content))
    failure = conn.scalar(
        select(t.event.c.payload)
        .where(
            t.event.c.project_id == project_id,
            t.event.c.type == "stage.failed",
            t.event.c.payload["attemptId"].astext == attempt.id,
            t.event.c.payload["requestId"].astext == request_id,
        )
        .order_by(t.event.c.stream_seq.desc())
        .limit(1)
    )
    if failure and isinstance(failure.get("cause"), dict):
        cause = failure["cause"]
        items = cause.get("items", [])
        candidates.append(
            (
                "attempt-message",
                json.dumps(
                    {
                        "code": str(cause.get("code", "")),
                        "items": [str(item) for item in items],
                    },
                    ensure_ascii=False,
                ),
            )
        )
    history = conn.execute(
        select(t.attempt.c.error_kind, t.attempt.c.cli, t.attempt.c.id)
        .join(
            t.stage_run,
            (t.stage_run.c.project_id == t.attempt.c.project_id)
            & (t.stage_run.c.id == t.attempt.c.stage_run_id),
        )
        .where(
            t.attempt.c.project_id == project_id,
            t.attempt.c.request_id == request_id,
            t.stage_run.c.stage_id == row.stage_id,
            t.stage_run.c.task_id.is_not_distinct_from(row.task_id),
            t.attempt.c.ended_at.is_not(None),
            t.attempt.c.id != attempt.id,
            t.attempt.c.started_at < attempt.started_at,
        )
        .order_by(t.attempt.c.started_at.desc(), t.attempt.c.id.desc())
        .limit(11)
    ).all()
    decisions = conn.execute(
        select(
            t.manager_decision.c.code,
            t.manager_decision.c.action,
            t.manager_decision.c.cause,
            t.manager_decision.c.attempt_id,
            t.manager_decision.c.after,
        )
        .join(
            t.stage_run,
            (t.stage_run.c.project_id == t.manager_decision.c.project_id)
            & (t.stage_run.c.id == t.manager_decision.c.stage_run_id),
        )
        .where(
            t.manager_decision.c.project_id == project_id,
            t.manager_decision.c.request_id == request_id,
            t.stage_run.c.stage_id == row.stage_id,
            t.stage_run.c.task_id.is_not_distinct_from(row.task_id),
        )
        .order_by(t.manager_decision.c.at.desc(), t.manager_decision.c.id.desc())
        .limit(10)
    ).all()
    digests = {a.attempt_id: a.sha256 for a in reversed(artifacts) if a.kind in ("diff", "unfinished_diff")}
    route_decisions = conn.execute(
        select(t.manager_decision.c.attempt_id, t.manager_decision.c.after)
        .where(
            t.manager_decision.c.project_id == project_id,
            t.manager_decision.c.request_id == request_id,
            t.manager_decision.c.attempt_id.in_([a.id for a in history[:10]]),
            t.manager_decision.c.code == "route_chosen",
        )
        .order_by(t.manager_decision.c.at, t.manager_decision.c.id)
    ).all()
    tiers = {
        d.attempt_id: d.after.get("tier")
        for d in route_decisions
        if isinstance(d.after, dict) and d.after.get("tier") in ("cheap", "strong")
    }
    candidates.insert(
        0,
        (
            "history",
            json.dumps(
                {
                    "attempts": [
                        {
                            "error_kind": a.error_kind,
                            "cli": a.cli,
                            "model_level": tiers.get(a.id),
                            "diff_changed": (digests[a.id] != digests[history[i + 1].id])
                            if i + 1 < len(history) and a.id in digests and history[i + 1].id in digests
                            else None,
                        }
                        for i, a in enumerate(history[:10])
                    ],
                    "decisions": [{"code": d.code, "action": d.action, "cause": d.cause} for d in decisions],
                }
            ),
        ),
    )
    outputs = {output.name for output in workflow_outputs(registry.stages[row.stage_id], row.workflow)}
    if verify is None and "verify" in outputs:
        candidates.append(("verify-note", "verify report missing"))
    if review is None and "review" in outputs:
        candidates.append(("review-note", "review report missing"))

    def priority(item: tuple[str, str]) -> int:
        name = item[0]
        if name == "history":
            return 0
        if name.startswith("check-"):
            return 1
        if name == "attempt-message":
            return 3
        if name.endswith(("diff", "handoff")):
            return 4
        return 2

    candidates.sort(key=priority)
    requirements = next((a for a in artifacts if a.kind == "requirements"), None)
    constraints: tuple[str, ...] = ()
    if requirements is not None:
        try:
            constraints = tuple(
                line[:300]
                for line in read_artifact(requirements).decode("utf-8", "replace").splitlines()
                if line.strip()
            )[:10]
        except Exception:
            pass
    case = Case(
        request_key=row.key,
        request_type=row.workflow,
        objective=(row.description or row.title).encode()[:2048].decode("utf-8", "ignore"),
        constraints=constraints,
        acceptance=tuple(criteria_by_id.values()),
        stage=row.stage_id,
        task=current,
        other_tasks=tuple(
            x.model_copy(update={"acceptance": (), "allowed_files": ()})
            for id_, x in task_values
            if id_ != row.task_id
        )[:40],
        error_kind=stored.value if stored else attempt.error_kind,
        exit_code=runtime,
        pieces=tuple(Piece(id=id_, text=value) for id_, value in candidates),
    )

    pieces = []
    remaining = 24576
    for item in case.pieces:
        piece = _piece(item.id, item.text, remaining)
        if piece is not None:
            pieces.append(piece)
            remaining -= len(piece.text.encode())
    return case.model_copy(update={"pieces": tuple(pieces)})
