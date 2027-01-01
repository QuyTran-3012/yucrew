"""Nạp các hàng và dựng view dùng chung cho console."""

from collections import defaultdict
from typing import Any, Literal

from sqlalchemy import Connection, and_, cast, func, or_, select
from sqlalchemy.dialects.postgresql import JSONB

from aegisflow.api.blobs import BlobStore
from aegisflow.api.decisions import approval_blockers_from_rows, request_flags
from aegisflow.api.outside_stacks import can_import, for_requests
from aegisflow.api.request_views import group, load_requests, rows_of, versioned
from aegisflow.api.runtime_views import real_route
from aegisflow.api.views import ArtifactView, AttemptRoute, AttemptView, GateView, RouteSkipped, TaskView
from aegisflow.context import agent_pins
from aegisflow.contracts.artifacts import TEXT_KINDS, ArtifactEnvelope
from aegisflow.contracts.entities import Attempt, GateKind, StageRun, Task
from aegisflow.contracts.usage import UsageRecord
from aegisflow.db import tables
from aegisflow.db.engine import etag_of
from aegisflow.delivery.merge_state import merge_disabled_reasons
from aegisflow.orchestration.cli_scope import enabled_clis
from aegisflow.orchestration.registry import Budget, Registry
from aegisflow.orchestration.selector import load_facts
from aegisflow.runtime.accounts import PROVIDERS
from aegisflow.settings import Settings


def gate_state(gate: Any, decision: Any) -> Literal["pending", "decided", "closed"]:
    return "decided" if decision else "closed" if gate.closed_at else "pending"


def waiting_gate():
    """`gate_state` == "pending" viết cho truy vấn; hai chỗ phải luôn cùng một luật."""
    g, a = tables.gate, tables.approval
    decided = (
        select(a.c.id).where(a.c.project_id == g.c.project_id, a.c.gate_run_id == g.c.gate_run_id).exists()
    )
    return and_(g.c.closed_at.is_(None), ~decided)


def artifact_view(row: Any, store: BlobStore) -> ArtifactView:
    data = ArtifactEnvelope(
        **{
            name: getattr(row, name)
            for name in (
                "id",
                "kind",
                "schema_version",
                "project_id",
                "request_id",
                "scope",
                "task_id",
                "stage_run_id",
                "attempt_id",
                "base_sha",
                "snapshot_id",
                "sha256",
                "head_sha",
                "created_at",
            )
        }
    )
    if row.kind == "screenshots":
        content = {"kind": "text", "value": "[screenshot archive]"}
    elif row.kind in TEXT_KINDS:
        try:
            with store.open(row.blob_sha256) as handle:
                raw = handle.read(65536 + 1)
            value = raw[:65536].decode("utf-8", errors="replace")
            if len(raw) > 65536:
                value += "\n[truncated at 65536 bytes]"
        except (OSError, ValueError):
            value = "[content unavailable]"
        content = {"kind": "text", "value": value}
    else:
        content = {"kind": row.kind, "value": row.content}
    return ArtifactView(data=data, revision=row.revision, etag=etag_of(row.id, row.revision), content=content)


def _balances(attempt_rows, run_rows, reservations):
    by_attempt = group(reservations, "attempt_id")
    attempts, tasks = {}, defaultdict(list)
    runs = {run.id: run for run in run_rows}
    for attempt in attempt_rows:
        own = by_attempt[attempt.id]
        values = (
            tuple(
                sum(parts)
                if (parts := [max(r.reserved_tokens - r.spent_tokens, 0) for r in own if r.status == status])
                else None
                for status in ("held", "pending")
            )
            if own
            else (attempt.reserved_tokens, attempt.pending_tokens)
        )
        attempts[attempt.id] = values
        task_id = runs[attempt.stage_run_id].task_id
        if task_id is not None:
            tasks[task_id].append(values)
    totals = {
        task_id: tuple(
            sum(parts) if (parts := [v[i] for v in values if v[i] is not None]) else None for i in (0, 1)
        )
        for task_id, values in tasks.items()
    }
    return attempts, totals


_CLI_OF = {provider: cli for cli, provider in PROVIDERS.items()}


def load_request_views(
    conn: Connection,
    registry: Registry,
    store: BlobStore,
    project_id: str,
    chosen: list[Any],
    settings: Settings,
) -> dict[str, Any]:
    registries = agent_pins.registries(conn, chosen, registry)
    requests_view, plan_digests, approval_rows = load_requests(conn, registry, project_id, chosen, registries)
    requests_view = tuple(
        view.model_copy(
            update={
                "outside_stack_choice": row.outside_stack_choice
                if row.outside_stack_choice
                and row.outside_stack_choice.get("digest") == plan_digests.get(row.id)
                else None,
                "can_import_library": can_import(settings),
            }
        )
        for view, row in zip(requests_view, chosen, strict=True)
    )
    request_map = {r.id: r for r in chosen}
    request_ids = set(request_map)

    def rows(table: Any, column: str = "request_id", *, values: set[str] | None = None) -> list[Any]:
        return rows_of(conn, table, project_id, request_ids if values is None else values, column)

    task_rows = rows(tables.task)
    run_rows = rows(tables.stage_run)
    gate_rows = rows(tables.gate)
    attempt_rows = rows(tables.attempt, "stage_run_id", values={s.id for s in run_rows})
    attempt_ids = {a.id for a in attempt_rows}
    effort_by_attempt = {}
    if attempt_ids:
        for decision in conn.execute(
            select(tables.manager_decision.c.attempt_id, tables.manager_decision.c.after).where(
                tables.manager_decision.c.attempt_id.in_(attempt_ids),
                tables.manager_decision.c.code == "route_chosen",
            )
        ):
            effort = decision.after.get("effort") if isinstance(decision.after, dict) else None
            if effort == "low" or effort == "medium" or effort == "high":
                effort_by_attempt[decision.attempt_id] = effort
    switch_refused_by_attempt = {
        event.payload["attemptId"]: event.payload["switchRefused"]
        for event in conn.execute(
            select(tables.event)
            .where(
                tables.event.c.project_id == project_id,
                tables.event.c.type == "stage.failed",
                tables.event.c.payload["switchRefused"].astext.is_not(None),
            )
            .order_by(tables.event.c.stream_seq)
        )
        if event.payload.get("attemptId") in attempt_ids
    }
    decision = tables.manager_decision
    account = tables.runtime_account
    skipped = func.jsonb_array_elements(decision.c.after["skipped"]).table_valued("value").alias("skipped")
    skipped_match = (
        select(1).select_from(skipped).where(cast(skipped.c.value, JSONB)[0].astext == account.c.id).exists()
    )
    route_rows = conn.execute(
        select(decision.c.attempt_id, decision.c.after, account.c.id, account.c.label, account.c.provider)
        .select_from(
            decision.outerjoin(
                account, or_(decision.c.after["account_id"].astext == account.c.id, skipped_match)
            )
        )
        .where(
            decision.c.project_id == project_id,
            decision.c.attempt_id.in_(attempt_ids),
            decision.c.cause == "route",
            decision.c.code == "route_chosen",
        )
    ).all()
    routes: dict[str, Any] = {}
    for row in route_rows:
        item = routes.setdefault(row.attempt_id, {"decision": row.after, "accounts": {}})
        if row.id is not None:
            item["accounts"][row.id] = (row.label, row.provider)

    def route_for(attempt_id: str) -> tuple[str | None, AttemptRoute | None]:
        item = routes.get(attempt_id)
        if item is None:
            return None, None
        data, accounts = item["decision"], item["accounts"]
        label = accounts.get(data.get("account_id"), (None, None))[0]
        entries = []
        for key, code in data.get("skipped", []):
            account_label, provider = accounts.get(key, (None, None))
            cli = _CLI_OF.get(provider)
            if cli is None and key in ("claude", "codex"):
                cli = key
            if cli is not None:
                entries.append(RouteSkipped(cli=cli, accountLabel=account_label, code=code))
        return label, AttemptRoute(reason=data["reason"], skipped=tuple(entries))

    usage_rows = rows(tables.usage_record, "attempt_id", values={a.id for a in attempt_rows})
    usage_by = group(sorted(usage_rows, key=lambda u: u.seq), "attempt_id")
    reservations = rows(tables.reservation, "attempt_id", values={a.id for a in attempt_rows})
    attempt_balances, task_balances = _balances(attempt_rows, run_rows, reservations)
    artifact_rows = rows(tables.artifact)
    systems = {s.id: s.payload for s in rows(tables.system_record)}
    check_rows = rows(tables.pr_check)
    operations = rows(tables.external_operation)
    commented = {row.request_id for row in rows(tables.design_thread) if row.status == "open"}
    delivered = {
        o.request_id
        for o in operations
        if o.kind == "pull_request"
        and o.status == "confirmed"
        and o.head_sha is not None
        and o.head_sha == request_map[o.request_id].head_sha
    }
    disabled = merge_disabled_reasons(conn, settings) if delivered else ()
    actor_ids = {a.actor_id for a in approval_rows}
    actor_rows = conn.execute(select(tables.actor).where(tables.actor.c.id.in_(actor_ids))).all()
    invalid_runs = {r.id for r in run_rows if r.reason == "superseded" or r.status == "failed"}
    latest_by_request: dict[str, dict[str, Any]] = defaultdict(dict)
    for item in sorted(artifact_rows, key=lambda r: (r.created_at, r.revision, r.id)):
        if (
            item.stage_run_id not in invalid_runs
            and item.content is not None
            and (item.kind == "design_check" or item.head_sha == request_map[item.request_id].head_sha)
        ):
            latest_by_request[item.request_id][item.kind] = item
    newest_checks: dict[tuple[str, str], bool] = {}
    for item in sorted(check_rows, key=lambda r: (r.created_at, r.id)):
        if item.head_sha == request_map[item.request_id].head_sha:
            newest_checks[item.request_id, item.code] = item.passed
    checks_by_request: dict[str, set[str]] = defaultdict(set)
    for (request_id, code), passed in newest_checks.items():
        if passed:
            checks_by_request[request_id].add(code)
    approvals = {a.gate_run_id: a for a in approval_rows}
    actors = {a.id: a.kind for a in actor_rows}
    request_position = {request.id: index for index, request in enumerate(chosen)}
    tasks_view = tuple(
        TaskView(
            data=Task(
                task_id=t.id,
                project_id=t.project_id,
                request_id=t.request_id,
                key=t.key,
                status=t.status,
                revision=t.revision,
            ),
            revision=t.revision,
            etag=etag_of(t.id, t.revision),
            title=t.title,
            tokenEstimate={"value": t.token_estimate, "estimated": True},
            retryCount=t.retry_temporary + t.retry_fix + t.retry_scope,
            retryCounts={"temporary": t.retry_temporary, "fix": t.retry_fix, "scope": t.retry_scope},
            retryKind=t.retry_kind,
            reconciled=t.reconciled,
            reservedTokens=task_balances.get(t.id, (t.reserved_tokens, t.pending_tokens))[0],
            pendingTokens=task_balances.get(t.id, (t.reserved_tokens, t.pending_tokens))[1],
        )
        for t in sorted(task_rows, key=lambda x: (request_position[x.request_id], x.key))
    )
    read_at = conn.scalar(select(func.statement_timestamp()))
    assert read_at is not None
    accounts = facts = enabled = None
    if settings.execution != "simulated":
        accounts = conn.execute(select(tables.runtime_account)).all()
        facts = load_facts(conn, read_at)
        enabled = frozenset(enabled_clis(conn))
    outside = for_requests(conn, chosen)
    gates: list[GateView] = []
    for g in sorted(gate_rows, key=lambda x: (request_position[x.request_id], x.opened_at, x.gate_run_id)):
        a = approvals.get(g.gate_run_id)
        state = gate_state(g, a)
        blockers = (
            tuple(g.blockers)
            if state != "pending"
            else approval_blockers_from_rows(
                request_map[g.request_id],
                g,
                latest_by_request[g.request_id],
                plan_digests.get(g.request_id),
                checks_by_request[g.request_id],
                g.request_id in delivered,
                disabled,
                g.request_id in commented,
            )
        )
        values: dict[str, Any] = {
            "projectId": project_id,
            "requestId": g.request_id,
            "gateRunId": g.gate_run_id,
            "gate": GateKind(g.kind),
            "revision": g.revision,
            "targetRevision": g.target_revision,
            "etag": etag_of(g.gate_run_id, g.revision),
            "digest": g.digest,
            "openedAt": g.opened_at,
            "closedAt": g.closed_at,
            "closedReason": g.closed_reason,
            "blockers": blockers,
            "outsideStacks": tuple(item.model_dump(mode="json") for item in outside.get(g.request_id, ()))
            if g.kind == "plan"
            else (),
            "canImportLibrary": can_import(settings),
            "state": state,
        }
        if g.kind == "plan" and g.scope_digest is not None:
            values["enabledClis"] = g.enabled_clis
        if g.kind == "plan":
            gate_registry = registries.get(request_map[g.request_id].agent_version, registry)
            workflow = gate_registry.workflows[request_map[g.request_id].workflow]
            stage_ids = (
                workflow.after_plan + workflow.design.stages + workflow.per_task + workflow.final.stages
            )
            if settings.execution == "simulated":
                clis = [gate_registry.stages[id_].cli for id_ in stage_ids if gate_registry.stages[id_].cli]
                if clis:
                    cli = clis[0]
                    assert cli is not None
                    values["runtime"] = {
                        "cli": cli.default,
                        "available": True,
                        "reason": None,
                    }
            else:
                assert facts is not None and accounts is not None and enabled is not None
                stage_id = next(
                    (
                        id_
                        for step in gate_registry.resolve(
                            request_map[g.request_id].workflow, request_flags(request_map[g.request_id])
                        )
                        if not step.skipped and step.stage_id in stage_ids
                        for id_ in (step.stage_id,)
                        if gate_registry.stages[id_].kind == "llm"
                        and gate_registry.stages[id_].cli is not None
                        and gate_registry.stages[id_].model_tier is not None
                    ),
                    None,
                )
                if stage_id is not None:
                    scope = a.enabled_clis if a and a.decision == "approved" else g.enabled_clis
                    allowed = (
                        enabled
                        if scope is None and not (a and a.decision == "approved")
                        else enabled.intersection(scope or ())
                    )
                    route = real_route(facts, gate_registry, stage_id, settings, accounts, allowed, read_at)
                    values["runtime"] = {
                        "cli": route.cli,
                        "available": route.account is not None,
                        "reason": route.reason,
                    }
        if a:
            values.update(
                decisionId=a.id,
                decision="approve" if a.decision == "approved" else "request_changes",
                actor=actors.get(a.actor_id, a.actor_id),
                decidedAt=a.decided_at,
                comment=a.comment,
                approval={
                    name: getattr(a, name)
                    for name in (
                        "project_id",
                        "request_id",
                        "gate_run_id",
                        "gate",
                        "target_id",
                        "revision",
                        "digest",
                        "decision",
                        "actor_id",
                        "repo",
                        "pr_number",
                        "target_branch",
                        "base_sha",
                        "head_sha",
                        "evidence_digest",
                    )
                },
                active=a.active,
            )
        gates.append(GateView(**values))
    stage_views = tuple(
        versioned(
            s,
            StageRun(
                stage_run_id=s.id,
                project_id=s.project_id,
                request_id=s.request_id,
                stage_id=s.stage_id,
                scope=s.scope,
                task_id=s.task_id,
                revision=s.revision,
                status=s.status,
            ),
            s.id,
        )
        for s in sorted(run_rows, key=lambda x: x.seq)
    )
    attempts: list[AttemptView] = []
    for a in sorted(attempt_rows, key=lambda x: (x.started_at, x.id)):
        usages = tuple(u.payload for u in usage_by[a.id]) or None
        checkpoint = systems.get(a.checkpoint_id)
        data = Attempt(
            attempt_id=a.id,
            stage_run_id=a.stage_run_id,
            generation=a.generation,
            policy_epoch=a.policy_epoch,
            lease_expires_at=a.lease_expires_at,
            cli=a.cli,
            model=a.model,
            effort=effort_by_attempt.get(a.id),
            error_kind=a.error_kind,
        )
        attempts.append(
            AttemptView(
                data=data,
                revision=a.revision,
                etag=etag_of(a.id, a.revision),
                startedAt=a.started_at,
                endedAt=a.ended_at,
                usage=tuple(UsageRecord.model_validate(u) for u in usages) if usages else None,
                budget=Budget.model_validate(a.budget) if a.budget is not None else None,
                inputArtifactIds=tuple(a.input_artifact_ids),
                outputArtifactIds=tuple(a.output_artifact_ids),
                checkpoint=checkpoint,
                commands=tuple(a.commands or ()),
                reservedTokens=attempt_balances[a.id][0],
                pendingTokens=attempt_balances[a.id][1],
                switchRefused=switch_refused_by_attempt.get(a.id),
                accountLabel=route_for(a.id)[0],
                route=route_for(a.id)[1],
            )
        )
    return {
        "requests": requests_view,
        "tasks": tasks_view,
        "gates": tuple(gates),
        "stageRuns": stage_views,
        "attempts": tuple(attempts),
        # Trang lấy bản cuối của mỗi loại, nên thứ tự phải theo thời gian như `latest_by_request`.
        "artifacts": tuple(
            artifact_view(a, store)
            for a in sorted(artifact_rows, key=lambda x: (x.created_at, x.revision, x.id))
        ),
        "run_rows": run_rows,
        "attempt_rows": attempt_rows,
        "usage_by": usage_by,
        "check_rows": check_rows,
    }
