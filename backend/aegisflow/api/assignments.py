"""Phân công công việc của owner, xem trước bằng selector của claim."""

import hashlib
from dataclasses import replace
from datetime import datetime
from typing import Literal, cast

from fastapi import APIRouter, Request, Response
from sqlalchemy import delete, func, insert, select, text
from sqlalchemy.dialects.postgresql import insert as pg_insert

from aegisflow.api.accounts import Owner
from aegisflow.api.budget_policy import _context
from aegisflow.api.commands import (
    Blocked,
    Conflict,
    Recorded,
    Stale,
    _fingerprint,
    check_version,
    lock_key,
    run_command,
)
from aegisflow.api.errors import ApiError
from aegisflow.api.runtime_views import ChoiceAccount, SkippedView, route_choice
from aegisflow.ask_manager import provider
from aegisflow.context import agent_versions
from aegisflow.context.agent_bundle import AgentVersionError
from aegisflow.context.projection import mask_secrets
from aegisflow.contracts.base import Contract, Counter, canonical_json
from aegisflow.db import tables as t
from aegisflow.db.engine import etag_of
from aegisflow.execution import claude_build
from aegisflow.orchestration.cli_scope import enabled_clis
from aegisflow.orchestration.route_rules import Cli, Tier
from aegisflow.orchestration.selector import Assignment, Chosen, Refused, RouteCode, Wait, load_facts

router = APIRouter()
BASE = "/api/v1/assignments"
Scope = Literal["role", "stage", "work"]
Level = Literal["normal", "hard", ""]
Source = Literal["automatic", "role", "stage", "work"]


class AssignmentChoice(Contract):
    accountId: str
    accountLabel: str | None
    cli: Cli | None
    model: str
    effort: Literal["low", "medium", "high"] | None
    code: RouteCode | None


class AssignmentNow(Contract):
    cli: Cli | None
    model: str | None
    effort: Literal["low", "medium", "high"] | None
    account: ChoiceAccount | None
    reason: RouteCode
    nextTryAt: datetime | None
    skipped: tuple[SkippedView, ...]


class AssignmentRow(Contract):
    scope: Scope
    item: str
    role: str
    level: Level
    label: str
    source: Source
    revision: Counter
    etag: str
    choices: tuple[AssignmentChoice, ...]
    now: AssignmentNow


class AutomaticModel(Contract):
    cli: Cli
    tier: Tier
    model: str | None
    source: Literal["default", "owner"]
    revision: Counter
    etag: str
    accounts: int


class AssignmentOption(Contract):
    accountId: str
    label: str
    cli: Cli
    kind: str
    models: tuple[str, ...]


class AssignmentsView(Contract):
    rows: tuple[AssignmentRow, ...]
    automatic: tuple[AutomaticModel, ...]
    options: tuple[AssignmentOption, ...]
    sameModel: bool


class AssignmentInputChoice(Contract):
    accountId: str
    model: str
    effort: Literal["low", "medium", "high"] | None = None


class AssignmentBody(Contract):
    level: str
    revision: Counter
    choices: tuple[AssignmentInputChoice, ...]


class AutomaticModelBody(Contract):
    revision: Counter
    model: str | None


class AssignmentResetRow(Contract):
    scope: str
    item: str
    level: str
    revision: Counter


class AssignmentResetBody(Contract):
    rows: tuple[AssignmentResetRow, ...]


class AssignmentRevision(Contract):
    revision: Counter


class AssignmentRecorded(Contract):
    kind: Literal["recorded"]
    value: AssignmentRevision


class AssignmentResetResult(Contract):
    removed: Counter


class AssignmentResetRecorded(Contract):
    kind: Literal["recorded"]
    value: AssignmentResetResult


def assignment_revision(revisions):
    return sum(value for key, value in revisions.items() if key.startswith("assignment:"))


def resource(scope, item, level):
    return f"assignment:{scope}:{item}:{level}"


def automatic_resource(cli, tier):
    return f"automatic:{cli}:{tier}"


def registry_for(conn, http):
    if http.app.state.agent_bundle is None:
        return http.app.state.registry
    try:
        version = agent_versions.effective(conn, http.app.state.agent_bundle)
        return agent_versions.load(conn, version).registry
    except AgentVersionError:
        raise ApiError(503, "roles_unavailable", "Roles unavailable") from None


def revisions_for(conn):
    revisions = {}
    for row in conn.execute(select(t.assignment)):
        revisions[resource(row.scope, row.item, row.level)] = row.revision
    for row in conn.execute(select(t.automatic_model)):
        revisions[automatic_resource(row.cli, row.tier)] = row.revision
    for key, revision in conn.execute(
        text(
            "SELECT entry.key, max(entry.value::bigint) FROM audit_log "
            "CROSS JOIN LATERAL jsonb_each_text(detail->'revisions') AS entry "
            "WHERE action IN ('assignment.change', 'assignment.automatic', 'assignment.reset') "
            "GROUP BY entry.key"
        )
    ):
        revisions[key] = max(revisions.get(key, 0), revision)
    return revisions


def targets_for(registry, scope, item, level):
    if scope == "work":
        return (), (
            "unknown_item"
            if item not in ("ask", "report", "skill_search", "manager")
            else "unknown_level"
            if level
            else None
        )
    stages = tuple(s for s in registry.stages.values() if s.kind == "llm")
    if scope == "stage":
        stage = registry.stages.get(item)
        targets = (stage,) if stage is not None and stage.kind == "llm" else ()
    elif scope == "role":
        targets = tuple(s for s in stages if s.role == item)
    else:
        targets = ()
    if not targets:
        return (), "unknown_item"
    rule = registry.route_rules.roles[targets[0].role]
    levels = ("normal", "hard") if scope == "role" and rule.tier == "risk" else ("",)
    return targets, None if level in levels else "unknown_level"


def now_view(choice, labels, facts):
    by_id = {a.id: a for a in facts.accounts}
    identity = choice.account_id if isinstance(choice, Chosen | Wait) else None
    selected = labels.get(identity)
    skipped = tuple(
        SkippedView(
            account=ChoiceAccount(id=identifier, label=labels[identifier]) if identifier in labels else None,
            cli=by_id[identifier].cli
            if identifier in by_id
            else cast(Cli, identifier)
            if identifier in ("claude", "codex")
            else None,
            code=code,
        )
        for identifier, code in choice.skipped
    )
    return AssignmentNow(
        cli=choice.cli if not isinstance(choice, Refused) else None,
        model=choice.model if isinstance(choice, Chosen) else None,
        effort=choice.effort if isinstance(choice, Chosen) else None,
        account=ChoiceAccount(id=identity, label=selected)
        if identity is not None and selected is not None
        else None,
        reason=choice.reason,
        nextTryAt=getattr(choice, "next_try_at", None),
        skipped=skipped,
    )


def choice_code(choice: Chosen | Wait | Refused, account_id: str) -> RouteCode | None:
    if isinstance(choice, Chosen):
        return None
    for identifier, code in choice.skipped:
        if identifier == account_id:
            return code
    return choice.reason


@router.get(BASE, response_model=AssignmentsView)
def assignments(http: Request, response: Response, actor: Owner):
    with http.app.state.engine.connect() as conn:
        registry = registry_for(conn, http)
        settings = http.app.state.settings
        now = conn.scalar(select(func.clock_timestamp()))
        facts = load_facts(conn, now)
        allowed = frozenset(cast(tuple[Cli, ...], enabled_clis(conn)))
        labels = dict(
            conn.execute(
                select(t.runtime_account.c.id, t.runtime_account.c.label).where(
                    t.runtime_account.c.status == "active"
                )
            ).all()
        )
        revisions = revisions_for(conn)
        response.headers["ETag"] = etag_of("assignments", assignment_revision(revisions))
        stored = {(a.scope, a.item, a.level): a for a in facts.assignments}
        account_by_id = {a.id: a for a in facts.accounts}
        result = []
        seen = set()
        assert registry.route_rules is not None
        for identifier, stage in registry.stages.items():
            if stage.kind != "llm":
                continue
            rule = registry.route_rules.roles[stage.role]
            specs: list[tuple[Scope, str, Level, str]] = [("stage", identifier, "", stage.label)]
            if stage.role not in seen:
                seen.add(stage.role)
                role_specs: list[tuple[Scope, str, Level, str]] = [
                    ("role", stage.role, level, stage.role)
                    for level in cast(tuple[Level, ...], ("normal", "hard") if rule.tier == "risk" else ("",))
                ]
                specs = role_specs + specs
            for scope, item, level, label in specs:
                risk = "high" if level == "hard" or scope == "stage" and rule.tier == "risk" else "low"
                choice = route_choice(
                    facts,
                    registry,
                    stage,
                    settings,
                    allowed,
                    now,
                    risk,
                    stage_id=item if scope == "stage" else None,
                )
                own = stored.get((scope, item, level))
                inherited_level = ("hard" if risk == "high" else "normal") if rule.tier == "risk" else ""
                effective = own or stored.get(("role", stage.role, inherited_level))
                choices = []
                for choice_index, (account_id, model) in enumerate(effective.choices) if effective else ():
                    assert effective is not None
                    effort = (
                        effective.efforts[choice_index] if choice_index < len(effective.efforts) else None
                    )
                    pair = Assignment(
                        scope="stage",
                        item=identifier,
                        level="",
                        choices=((account_id, model),),
                        efforts=(effort,) if effort is not None else (),
                        revision=effective.revision,
                    )
                    single = route_choice(
                        facts.model_copy(update={"assignments": (pair,)}),
                        registry,
                        stage,
                        settings,
                        allowed,
                        now,
                        risk,
                        stage_id=identifier,
                    )
                    account = account_by_id.get(account_id)
                    choices.append(
                        AssignmentChoice(
                            accountId=account_id,
                            accountLabel=labels.get(account_id),
                            cli=account.cli if account else None,
                            model=model,
                            effort=effort,
                            code=choice_code(single, account_id),
                        )
                    )
                key = resource(scope, item, level)
                revision = own.revision if own else 0
                result.append(
                    AssignmentRow(
                        scope=scope,
                        item=item,
                        role=stage.role,
                        level=level,
                        label=label,
                        source=choice.assignment,
                        revision=revision,
                        etag=etag_of(key, revisions.get(key, 0)),
                        choices=tuple(choices),
                        now=now_view(choice, labels, facts),
                    )
                )
        defaults = {
            cli: {tier: settings.default_model_for(cli, tier) for tier in ("cheap", "strong")}
            for cli in ("claude", "codex")
        }
        waiting = provider.waiting_accounts(conn)
        for item in ("ask", "report", "skill_search", "manager"):
            own = stored.get(("work", item, ""))
            selected = provider.pick(
                conn, defaults=defaults, now=now, work=item, facts=facts, waiting=waiting
            )
            ready = isinstance(selected, provider.Picked)
            single_codes = {}
            for choice_index, (identity, model) in enumerate(own.choices) if own else ():
                assert own is not None
                effort = own.efforts[choice_index] if choice_index < len(own.efforts) else None
                single_facts = facts.model_copy(
                    update={
                        "assignments": (
                            own.model_copy(
                                update={
                                    "choices": ((identity, model),),
                                    "efforts": (effort,) if effort else (),
                                }
                            ),
                        )
                    }
                )
                single = provider.pick(
                    conn, defaults=defaults, now=now, work=item, facts=single_facts, waiting=waiting
                )
                single_codes[identity, model] = (
                    single.code if isinstance(single, provider.Unavailable) else None
                )
            result.append(
                AssignmentRow(
                    scope="work",
                    item=item,
                    role="",
                    level="",
                    label=item,
                    source="work" if own else "automatic",
                    revision=own.revision if own else 0,
                    etag=etag_of(resource("work", item, ""), revisions.get(resource("work", item, ""), 0)),
                    choices=tuple(
                        AssignmentChoice(
                            accountId=identity,
                            accountLabel=labels.get(identity),
                            cli=account_by_id[identity].cli if identity in account_by_id else None,
                            model=model,
                            effort=(own.efforts[index] if index < len(own.efforts) else None),
                            code=single_codes[identity, model],
                        )
                        for index, (identity, model) in enumerate(own.choices)
                    )
                    if own
                    else (),
                    now=AssignmentNow(
                        cli=selected.cli if ready else None,
                        model=selected.model if ready else None,
                        effort=None,
                        account=ChoiceAccount(id=selected.id, label=labels[selected.id]) if ready else None,
                        reason="rule_order" if ready else selected.code,
                        nextTryAt=None if ready else selected.returns_at,
                        skipped=(),
                    ),
                )
            )
        automatic = []
        overrides = {(r.cli, r.tier): r for r in conn.execute(select(t.automatic_model))}
        for cli in ("claude", "codex"):
            for tier in ("cheap", "strong"):
                override = overrides.get((cli, tier))
                model = override.model if override else settings.default_model_for(cli, tier)
                revision = override.revision if override else 0
                automatic.append(
                    AutomaticModel(
                        cli=cli,
                        tier=tier,
                        model=model,
                        source="owner" if override else "default",
                        revision=revision,
                        etag=etag_of(
                            automatic_resource(cli, tier), revisions.get(automatic_resource(cli, tier), 0)
                        ),
                        accounts=sum(
                            a.enabled and a.cli == cli and model in a.allowed_models for a in facts.accounts
                        ),
                    )
                )
        options = tuple(
            AssignmentOption(
                accountId=a.id,
                label=labels[a.id],
                cli=a.cli,
                kind=a.kind or "unknown",
                models=tuple(m for m, status in a.models if status == "available" and m in a.allowed_models),
            )
            for a in facts.accounts
        )
        developers = {
            r.now.model
            for r in result
            if r.scope == "role" and r.role == "developer" and r.now.model is not None
        }
        reviewers = {
            r.now.model
            for r in result
            if r.scope == "role" and r.role == "reviewer" and r.now.model is not None
        }
        return AssignmentsView(
            rows=tuple(result),
            automatic=tuple(automatic),
            options=options,
            sameModel=bool(developers & reviewers),
        )


def command(http, actor, key, body, action, handle):
    ctx = _context(None, http, actor)
    fingerprint = _fingerprint(key, body, ctx.if_match)
    command_key = hashlib.sha256(canonical_json([actor.id, ctx.idempotency_key])).hexdigest()

    def replay(conn):
        detail = conn.scalar(
            select(t.audit_log.c.detail)
            .where(
                t.audit_log.c.actor_id == actor.id,
                t.audit_log.c.action.in_(("assignment.change", "assignment.automatic", "assignment.reset")),
                t.audit_log.c.detail["command_key"].astext == command_key,
            )
            .limit(1)
        )
        if detail is None:
            return None
        return (
            Recorded(detail["response"])
            if detail["fingerprint"] == fingerprint
            else Conflict("idempotency_conflict")
        )

    def execute(conn):
        conn.execute(
            text("SELECT pg_advisory_xact_lock(:lock)"),
            {"lock": lock_key("assignments", "", "assignments", "all")},
        )
        result, revisions = handle(conn, ctx, revisions_for(conn))
        if isinstance(result, Recorded):
            conn.execute(
                insert(t.audit_log).values(
                    actor_id=actor.id,
                    action=action,
                    detail={
                        "command_key": command_key,
                        "fingerprint": fingerprint,
                        "revisions": revisions,
                        "response": result.value,
                    },
                )
            )
        return result

    return run_command(ctx, "assignments", key, body, execute, replay=replay)


def valid_model(model):
    try:
        raw = model.encode("utf-8") if model is not None else b""
    except UnicodeEncodeError:
        return False
    return bool(
        model
        and len(model) <= 200
        and model.isprintable()
        and model.strip() == model
        and mask_secrets(raw) == raw
    )


def version_failure(key, revision, current, generation, if_match):
    failure = check_version(key, generation, if_match=if_match, seen_revision=generation)
    if isinstance(failure, Stale):
        return Stale(current, BASE)
    if failure is not None:
        return replace(failure, reload_url=BASE)
    return Stale(current, BASE) if revision != current else None


def put(conn, table, keys, values):
    statement = pg_insert(table).values(**keys, **values)
    conn.execute(
        statement.on_conflict_do_update(index_elements=tuple(table.primary_key.columns), set_=values)
    )


@router.post(BASE + "/automatic/{cli}/{tier}", response_model=AssignmentRecorded)
def automatic_model(cli: str, tier: str, body: AutomaticModelBody, http: Request, actor: Owner):
    key = automatic_resource(cli, tier)

    def handle(conn, ctx, revisions):
        if cli not in ("claude", "codex") or tier not in ("cheap", "strong"):
            return Blocked(("unknown_item",)), {}
        generation = revisions.get(key, 0)
        revision = (
            conn.scalar(
                select(t.automatic_model.c.revision).where(
                    t.automatic_model.c.cli == cli, t.automatic_model.c.tier == tier
                )
            )
            or 0
        )
        if failure := version_failure(key, body.revision, revision, generation, ctx.if_match):
            return failure, {}
        if body.model is not None:
            facts = load_facts(conn, conn.scalar(select(func.clock_timestamp())))
            if not valid_model(body.model) or not any(
                a.enabled and a.cli == cli and body.model in a.allowed_models for a in facts.accounts
            ):
                return Blocked(("model_not_allowed",)), {}
            put(
                conn,
                t.automatic_model,
                dict(cli=cli, tier=tier),
                dict(
                    model=body.model,
                    revision=generation + 1,
                    changed_by=actor.id,
                    changed_at=func.clock_timestamp(),
                ),
            )
        else:
            conn.execute(
                delete(t.automatic_model).where(
                    t.automatic_model.c.cli == cli, t.automatic_model.c.tier == tier
                )
            )
        return Recorded({"revision": generation + 1 if body.model is not None else 0}), {key: generation + 1}

    return command(http, actor, key, body, "assignment.automatic", handle)


@router.post(BASE + "/reset", response_model=AssignmentResetRecorded)
def reset_assignments(body: AssignmentResetBody, http: Request, actor: Owner):
    def handle(conn, ctx, revisions):
        revision = assignment_revision(revisions)
        if failure := check_version("assignments", revision, if_match=ctx.if_match, seen_revision=revision):
            return failure, {}
        registry = registry_for(conn, http)
        stored = tuple(conn.execute(select(t.assignment)))
        current = {resource(r.scope, r.item, r.level): r.revision for r in stored}
        provided = {}
        for row in body.rows:
            _, error = targets_for(registry, row.scope, row.item, row.level)
            if error:
                return Blocked((error,)), {}
            key = resource(row.scope, row.item, row.level)
            if key in provided:
                return Blocked(("duplicate_choice",)), {}
            if row.revision != current.get(key, 0):
                return Stale(current.get(key, 0), BASE), {}
            provided[key] = row.revision
        if any(
            resource(r.scope, r.item, r.level) not in provided
            for r in stored
            if targets_for(registry, r.scope, r.item, r.level)[1] is None
        ):
            return Conflict("revision_conflict"), {}
        conn.execute(delete(t.assignment))
        changed = {
            resource(r.scope, r.item, r.level): revisions[resource(r.scope, r.item, r.level)] + 1
            for r in stored
        }
        return Recorded({"removed": len(stored)}), changed

    return command(http, actor, "assignments-reset", body, "assignment.reset", handle)


@router.post(BASE + "/{scope}/{item}", response_model=AssignmentRecorded)
def set_assignment(scope: str, item: str, body: AssignmentBody, http: Request, actor: Owner):
    key = resource(scope, item, body.level)

    def handle(conn, ctx, revisions):
        registry = registry_for(conn, http)
        targets, error = targets_for(registry, scope, item, body.level)
        if error:
            return Blocked((error,)), {}
        generation = revisions.get(key, 0)
        revision = (
            conn.scalar(
                select(t.assignment.c.revision).where(
                    t.assignment.c.scope == scope,
                    t.assignment.c.item == item,
                    t.assignment.c.level == body.level,
                )
            )
            or 0
        )
        if failure := version_failure(key, body.revision, revision, generation, ctx.if_match):
            return failure, {}
        if len(body.choices) > 20:
            return Blocked(("too_many_choices",)), {}
        if len({(c.accountId, c.model) for c in body.choices}) != len(body.choices):
            return Blocked(("duplicate_choice",)), {}
        facts = load_facts(conn, conn.scalar(select(func.clock_timestamp())))
        accounts = {a.id: a for a in facts.accounts}
        for choice in body.choices:
            account = accounts.get(choice.accountId)
            if account is None:
                return Blocked(("unknown_account",)), {}
            if (
                not valid_model(choice.model)
                or choice.model not in account.allowed_models
                or dict(account.models).get(choice.model) != "available"
            ):
                return Blocked(("model_not_allowed",)), {}
            if choice.effort is not None and choice.model.startswith("claude-haiku"):
                return Blocked(("effort_not_supported",)), {}
            if any(
                (account.cli, "edit" if stage.write_mode == "isolated_copy" else "read")
                not in claude_build.CERTIFIED
                for stage in targets
            ):
                return Blocked(("cli_not_certified",)), {}
        keys = dict(scope=scope, item=item, level=body.level)
        if body.choices:
            put(
                conn,
                t.assignment,
                keys,
                dict(
                    choices=[
                        dict(account_id=c.accountId, model=c.model)
                        | ({"effort": c.effort} if c.effort is not None else {})
                        for c in body.choices
                    ],
                    revision=generation + 1,
                    changed_by=actor.id,
                    changed_at=func.clock_timestamp(),
                ),
            )
        else:
            conn.execute(
                delete(t.assignment).where(
                    t.assignment.c.scope == scope,
                    t.assignment.c.item == item,
                    t.assignment.c.level == body.level,
                )
            )
        return Recorded({"revision": generation + 1 if body.choices else 0}), {key: generation + 1}

    return command(http, actor, key, body, "assignment.change", handle)
