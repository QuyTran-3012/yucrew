"""Dựng view của request từ các hàng đã nạp."""

from collections import defaultdict
from datetime import datetime
from typing import Any, Literal, cast

from sqlalchemy import Connection, and_, func, or_, select

from aegisflow.api.decisions import expand_tasks, request_flags
from aegisflow.api.views import (
    DesignReviewStateView,
    PlanRefinementView,
    PlanView,
    QuotaWait,
    RequestView,
    SplitPieceView,
    VersionedView,
)
from aegisflow.context import agent_pins
from aegisflow.contracts.artifacts import SystemDesign, digest_of
from aegisflow.contracts.entities import Request as RequestContract
from aegisflow.db import tables
from aegisflow.db.engine import etag_of
from aegisflow.orchestration.registry import Registry


def _iso(value: datetime | None) -> str | None:
    return value.isoformat(timespec="milliseconds").replace("+00:00", "Z") if value is not None else None


def versioned(row: Any, data: Any, object_id: str | None = None) -> VersionedView:
    raw = data.model_dump() if hasattr(data, "model_dump") else data
    object_id = object_id or raw.get("id") or raw.get("request_id") or raw.get("stage_run_id")
    if object_id is None:
        raise ValueError("missing_view_id")
    return VersionedView(data=data, revision=row.revision, etag=etag_of(object_id, row.revision))


_SKIP_REASONS = {
    "refactor keeps the approved look": "refactor_keeps_look",
    "approved baseline replaces design": "approved_baseline",
    "condition false: request.touches_ui": "condition_false_ui",
    "condition false: request.touches_backend": "condition_false_backend",
    "condition false: request.needs_design": "condition_false_design",
    "condition false: request.needs_system_design": "condition_false_system_design",
    "condition false: request.needs_design_review": "condition_false_design_review",
}


def _skip_reason(reason: str | None) -> str | None:
    if reason is None:
        return None
    try:
        return _SKIP_REASONS[reason]
    except KeyError as error:
        raise ValueError("unknown_skip_reason") from error


def _waiting_for_base(row: Any, registry: Registry, steps: tuple[Any, ...]) -> bool:
    """Nhận diện request đang giữ ở bước kiểm cuối đầu tiên."""
    if row.draft or row.status != "running" or row.current_stage_id is not None:
        return False
    start = len(steps) - len(registry.workflows[row.workflow].final.stages)
    first_final = next((index for index in range(start, len(steps)) if not steps[index].skipped), None)
    return first_final is not None and row.cursor == first_final


def _refinement(row, plans, approved=None, design=None):
    if getattr(row, "derived_from", None) is None:
        return None
    from pydantic import ValidationError

    from aegisflow.manager.plan_approval import Derivation, _replay

    try:
        proof = Derivation.model_validate(row.derived_from)
        root, _ = _replay(plans, row, design if row.payload.get("design_digest") else None)
    except (ValidationError, ValueError, TypeError, KeyError, RecursionError):
        return None
    if approved is not None and approved.plan.version == row.version:
        root = approved.root
    proofs = [proof]
    parent = next(p for p in plans if p.version == proof.root_version)
    while parent.derived_from is not None:
        previous = Derivation.model_validate(parent.derived_from)
        proofs.append(previous)
        parent = next(p for p in plans if p.version == previous.root_version)
    origins = {}
    for part in reversed(proofs):
        for link in part.chain:
            highest = max(int(state.key.removeprefix("TASK-")) for state in link.task_states.tasks)
            for index in range(len(link.pieces)):
                origins[f"TASK-{highest + index + 1}"] = link.task_key
    keys = {task["key"] for task in row.payload["tasks"]}
    return PlanRefinementView(
        approvedVersion=root.version,
        approvedDigest=root.digest,
        approvedPlan=root.payload,
        pieces=tuple(
            SplitPieceView(taskKey=key, splitFrom=source) for key, source in origins.items() if key in keys
        ),
    )


def request_view(
    row: Any,
    registry: Registry,
    plans: list[Any],
    designs: list[Any],
    design_artifacts: list[Any],
    reviews: list[Any],
    carry: list[Any],
    fund: Literal["global_day", "project_day", "request", "task", "stage"] | None,
    quota: QuotaWait | None,
    approved=None,
) -> RequestView:
    plan = plans[-1].payload if plans else None
    task_graph = {item["key"]: item.get("depends_on", ()) for item in (plan or {}).get("tasks", ())}
    steps = expand_tasks(registry, row, task_graph)[0]
    step_views = tuple(
        {
            "stageId": s.stage_id,
            "scope": s.scope,
            "taskKey": s.task_key,
            "skipped": s.skipped,
            "reason": _skip_reason(s.reason),
        }
        for s in steps
    )
    design_by_digest = {}
    for item in design_artifacts:
        if isinstance(item.content, dict):
            try:
                design = SystemDesign.model_validate(item.content)
                design_by_digest[digest_of(design)] = design
            except (ValueError, TypeError):
                continue
    plan_views = tuple(
        PlanView(
            data=p.payload,
            refinement=_refinement(p, plans, approved, design_by_digest.get(p.payload.get("design_digest"))),
            revision=p.version,
            etag=etag_of(f"{row.id}:plan:{p.version}", p.version),
            artifactId=p.artifact_id,
            createdAt=p.created_at,
        )
        for p in plans
    )
    design_views = tuple(
        {
            "revision": d.revision,
            "etag": etag_of(f"{row.id}:design:{d.revision}", d.revision),
            "digest": d.digest,
            "artifactIds": tuple(d.artifact_ids),
            "createdAt": _iso(d.created_at),
            "feedback": d.feedback,
        }
        for d in designs
    )
    carry_views = tuple(versioned(c, dict(c.payload), c.id) for c in carry)
    data = RequestContract(
        request_id=row.id,
        project_id=row.project_id,
        key=row.key,
        status=row.status,
        revision=row.revision,
    )
    review = None
    latest_design_digest = None
    for item in reversed(design_artifacts):
        if isinstance(item.content, dict):
            try:
                latest_design_digest = digest_of(SystemDesign.model_validate(item.content))
            except (ValueError, TypeError):
                continue
            break
    if latest_design_digest is not None:
        review = next(
            (
                item.content
                for item in reversed(reviews)
                if isinstance(item.content, dict)
                and item.content.get("design_digest") == latest_design_digest
            ),
            None,
        )
    intake_facts = row.intake_facts if isinstance(row.intake_facts, dict) else {}
    review_needed = row.workflow in ("feature", "ui-feature", "refactor") and row.design_choice is not None
    review_state = "not_needed"
    if review_needed and row.design_scope is None:
        review_state = "pending"
    elif review_needed and (
        row.design_scope == "full" or (row.design_scope == "delta" and intake_facts.get("large", False))
    ):
        review_state = row.design_review_state or "pending"
    review_findings = tuple(review.get("findings", ())) if isinstance(review, dict) else ()
    review_same_cli = review.get("same_cli") if isinstance(review, dict) else None
    return RequestView(
        data=data,
        revision=row.revision,
        etag=etag_of(row.id, row.revision),
        title=row.title,
        description=row.description,
        workflow=row.workflow,
        flags=request_flags(row),
        createdAt=row.created_at,
        updatedAt=row.updated_at,
        draft=row.draft,
        currentStageId=row.current_stage_id,
        cursor=row.cursor,
        steps=step_views,
        plans=plan_views,
        designFeedback=row.design_feedback,
        designReview=DesignReviewStateView(
            state=review_state,
            sameCli=review_same_cli,
            findings=review_findings,
            leftAfterRepair=review_state == "reviewed"
            and row.design_review_repaired_digest is not None
            and bool(review_findings)
            and any(item.get("level") == "must_fix" for item in review_findings),
        ),
        designs=design_views,
        carryovers=carry_views,
        headSha=row.head_sha,
        baseSha=row.base_sha,
        baseFetchedAt=row.base_fetched_at,
        baseRefreshError=row.base_refresh_error,
        previousStatus=row.previous_status,
        blockedReason=row.blocked_reason if row.status == "blocked" else None,
        waitingForBase=_waiting_for_base(row, registry, steps),
        blockedFund=fund,
        quotaWait=quota,
        merge=row.merge,
    )


def rows_of(
    conn: Connection, table: Any, project_id: str, values: set[str], column: str = "request_id"
) -> list[Any]:
    if not values:
        return []
    return list(
        conn.execute(select(table).where(table.c.project_id == project_id, table.c[column].in_(values)))
    )


def group(rows: list[Any], column: str) -> dict[str, list[Any]]:
    result: dict[str, list[Any]] = defaultdict(list)
    for row in rows:
        result[getattr(row, column)].append(row)
    return result


def quota_wait_rows(registry: Registry):
    # shortcut: bước cuối sau merge lấy từ workflow đang cài. Bản sửa trên web không đổi được workflow (D3);
    # chỉ khi một bản cài mới đổi tên bước cuối thì request cũ đã merge mới mất nhãn chờ quota.
    r, s, step, account = (
        tables.request,
        tables.stage_run,
        tables.logical_step_account,
        tables.runtime_account,
    )
    latest_plan = (
        select(func.max(tables.logical_step_account.c.plan_version))
        .where(
            tables.logical_step_account.c.project_id == s.c.project_id,
            tables.logical_step_account.c.request_id == s.c.request_id,
            tables.logical_step_account.c.step_index == s.c.step_index,
            tables.logical_step_account.c.stage_id == s.c.stage_id,
        )
        .correlate(s)
        .scalar_subquery()
    )
    return (
        select(
            r.c.project_id,
            r.c.id.label("request_id"),
            step.c.pinned_cli,
            step.c.waiting_since,
            s.c.not_before,
            account.c.quota_reset_at,
        )
        .select_from(
            r.join(s, (s.c.project_id == r.c.project_id) & (s.c.request_id == r.c.id))
            .join(
                step,
                (step.c.project_id == s.c.project_id)
                & (step.c.request_id == s.c.request_id)
                & (step.c.step_index == s.c.step_index)
                & (step.c.stage_id == s.c.stage_id)
                & (step.c.plan_version == latest_plan),
            )
            .outerjoin(account, account.c.id == step.c.pinned_account_id)
        )
        .where(
            or_(
                r.c.status.in_(("planning", "running")),
                and_(
                    r.c.status == "merged",
                    or_(
                        *(
                            and_(r.c.workflow == name, s.c.stage_id == workflow.final.stages[-1])
                            for name, workflow in registry.workflows.items()
                        )
                    ),
                ),
            ),
            s.c.status == "queued",
            s.c.reason == "quota",
            s.c.not_before.is_not(None),
        )
    )


def load_requests(
    conn: Connection,
    registry: Registry,
    project_id: str,
    chosen: list[Any],
    registries: dict[str, Registry] | None = None,
) -> tuple[tuple[RequestView, ...], dict[str, str], list[Any]]:
    """View theo thứ tự của `chosen`, digest plan mới nhất và các lượt duyệt."""
    ids = {row.id for row in chosen}
    plans = group(rows_of(conn, tables.plan, project_id, ids), "request_id")
    designs = group(rows_of(conn, tables.design_revision, project_id, ids), "request_id")
    artifact_rows = (
        list(
            conn.execute(
                select(tables.artifact).where(
                    tables.artifact.c.project_id == project_id,
                    tables.artifact.c.request_id.in_(ids),
                    tables.artifact.c.kind.in_(("system_design", "system_design_review")),
                )
            )
        )
        if ids
        else []
    )
    reviews = group([row for row in artifact_rows if row.kind == "system_design_review"], "request_id")
    design_artifacts = group([row for row in artifact_rows if row.kind == "system_design"], "request_id")
    for items in design_artifacts.values():
        items.sort(key=lambda item: (item.created_at, item.revision, item.id))
    for items in reviews.values():
        items.sort(key=lambda item: (item.created_at, item.revision, item.id))
    approvals = rows_of(conn, tables.approval, project_id, ids)
    carried = group(
        rows_of(conn, tables.approval_carryover, project_id, {a.id for a in approvals}, "approval_id"),
        "approval_id",
    )
    by_request = group(approvals, "request_id")
    for items in plans.values():
        items.sort(key=lambda item: item.version)
    blocked_ids = {row.id for row in chosen if row.status == "blocked" and row.blocked_reason == "budget"}
    funds: dict[str, Literal["global_day", "project_day", "request", "task", "stage"] | None] = {}
    if blocked_ids:
        request_id = tables.event.c.payload["requestId"].as_string()
        ranked = (
            select(
                request_id.label("request_id"),
                tables.event.c.payload,
                func.row_number()
                .over(partition_by=request_id, order_by=tables.event.c.stream_seq.desc())
                .label("rank"),
            )
            .where(
                tables.event.c.project_id == project_id,
                tables.event.c.type == "request.blocked",
                request_id.in_(blocked_ids),
            )
            .subquery()
        )
        allowed = {"global_day", "project_day", "request", "task", "stage"}
        for event in conn.execute(select(ranked.c.request_id, ranked.c.payload).where(ranked.c.rank == 1)):
            value = event.payload.get("fund")
            funds[event.request_id] = (
                cast(Literal["global_day", "project_day", "request", "task", "stage"], value)
                if value in allowed
                else None
            )
    quota_rows = quota_wait_rows(registry).subquery()
    quotas = {}
    for item in conn.execute(
        select(quota_rows)
        .where(quota_rows.c.project_id == project_id, quota_rows.c.request_id.in_(ids))
        .order_by(quota_rows.c.not_before)
    ):
        quotas.setdefault(
            item.request_id,
            QuotaWait(
                cli=item.pinned_cli,
                since=item.waiting_since,
                nextTryAt=item.not_before,
                resetAt=item.quota_reset_at,
            ),
        )
    if registries is None:
        registries = agent_pins.registries(conn, chosen, registry)
    from aegisflow.manager.plan_approval import approved_plans

    accepted = approved_plans(
        conn,
        tuple(
            (project_id, key)
            for key, rows in plans.items()
            if any(row.derived_from is not None for row in rows)
        ),
    )
    views = tuple(
        request_view(
            row,
            registries.get(row.agent_version, registry),
            plans[row.id],
            sorted(designs[row.id], key=lambda item: item.revision),
            design_artifacts[row.id],
            reviews[row.id],
            [item for approval in by_request[row.id] for item in carried[approval.id]],
            funds.get(row.id),
            quotas.get(row.id),
            accepted.get((project_id, row.id)),
        )
        for row in chosen
    )
    return views, {key: items[-1].digest for key, items in plans.items() if items}, approvals
