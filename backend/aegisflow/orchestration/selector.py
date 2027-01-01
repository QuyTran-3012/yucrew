"""Chọn route từ bằng chứng tài khoản, không thực hiện side effect."""

from datetime import datetime, timedelta
from typing import Any, Literal, cast

from pydantic import Field, model_serializer
from sqlalchemy import Connection, func, literal, select, text

from aegisflow.contracts.base import Contract, digest_of
from aegisflow.db import tables as t
from aegisflow.orchestration.route_rules import (
    Cli,
    RouteRules,
    Tier,
    cli_order,
    independence,
    review_order,
    tier_for,
)

RouteCode = Literal[
    "api_key_not_automatic",
    "cli_not_allowed",
    "cli_not_certified",
    "no_account",
    "assignment_without_cli",
    "account_disabled",
    "needs_signin",
    "model_missing",
    "model_not_allowed",
    "model_not_checked",
    "model_off",
    "account_changing",
    "quota",
    "busy",
    "rate_limited",
    "rate_limit",
    "already_tried",
    "approval_scope",
    "needs_approval",
    "route_chosen",
    "probe",
    "earlier_unavailable",
    "rule_order",
    "manager_stronger",
    "manager_other_cli",
    "manager_no_choice",
]


class Account(Contract):
    id: str
    cli: Cli
    position: int
    epoch: int
    kind: str | None = Field(default=None, repr=False)
    enabled: bool = True
    needs_signin: bool = False
    models: tuple[tuple[str, str], ...] = ()
    allowed_models: tuple[str, ...] = ()
    running_count: int = 0
    max_parallel: int = 2
    changing: bool = False
    quota_exhausted_at: datetime | None = None
    next_try_at: datetime | None = None
    rate_limited_until: datetime | None = None
    probe_lease_expires_at: datetime | None = None
    probe_attempt_id: str | None = None


class Assignment(Contract):
    scope: Literal["role", "stage", "work"]
    item: str
    level: Literal["normal", "hard", ""]
    choices: tuple[tuple[str, str], ...]
    efforts: tuple[Literal["low", "medium", "high"] | None, ...] = ()
    revision: int

    @model_serializer(mode="wrap")
    def serialize_legacy_compatible(self, handler):
        value = handler(self)
        if not self.efforts:
            value.pop("efforts", None)
        return value


class AssignmentEvidence(Contract):
    assignment: Literal["automatic", "role", "stage"] = "automatic"
    assignment_version: str | None = None


class Facts(Contract):
    accounts: tuple[Account, ...] = ()
    assignments: tuple[Assignment, ...] = ()
    subscription_clis: tuple[Cli, ...] = ()
    automatic_models: tuple[tuple[str, str, str], ...] = ()
    auto_switch: tuple[tuple[Cli, bool], ...] = (("claude", True), ("codex", True))


class Step(Contract):
    cli: Cli | None = None
    account_id: str | None = None
    tried: tuple[str, ...] = ()
    tried_pairs: tuple[tuple[str, str], ...] = ()


class ManagerWish(Contract):
    action: Literal["stronger_model", "other_cli"]
    cli: str | None
    model: str | None


def stronger_choice(
    facts: Facts, role: str, cli: str, model: str, previous_cli: str | None, previous_model: str | None
) -> bool:
    strong = {(c, m) for c, tier, m in facts.automatic_models if tier == "strong"}
    accounts = {a.id: a for a in facts.accounts}
    strong |= {
        (accounts[identity].cli, m)
        for a in facts.assignments
        if a.scope == "role" and a.item == role and a.level == "hard"
        for identity, m in a.choices
        if identity in accounts
    }
    return (
        cli == previous_cli
        and previous_model is not None
        and (cli, model) in strong
        and (previous_cli, previous_model) not in strong
    )


class Chosen(AssignmentEvidence):
    cli: Cli
    model: str
    effort: Literal["low", "medium", "high"] | None = None
    tier: Tier
    account_id: str
    account_epoch: int
    reason: RouteCode
    rule_version: str
    probe: bool
    independence: Literal["same", "different"] | None = None
    # CLI và tài khoản đứng trước đã bị bỏ qua, kèm mã: bằng chứng cho lý do chọn.
    skipped: tuple[tuple[str, RouteCode], ...] = ()


class Wait(AssignmentEvidence):
    cli: Cli
    account_id: str | None
    reason: Literal["quota", "rate_limit", "busy"]
    next_try_at: datetime | None = None
    skipped: tuple[tuple[str, RouteCode], ...] = ()


class Refused(AssignmentEvidence):
    reason: RouteCode
    skipped: tuple[tuple[str, RouteCode], ...] = ()


def open_account_attempts():
    """Một attempt chỉ tính một lần dù đã mở runtime."""
    return (
        select(t.runtime_attempt.c.account_id, t.runtime_attempt.c.project_id, t.runtime_attempt.c.attempt_id)
        .where(t.runtime_attempt.c.closed_at.is_(None), t.runtime_attempt.c.account_id.is_not(None))
        .union(
            select(t.attempt.c.account_id, t.attempt.c.project_id, t.attempt.c.id.label("attempt_id")).where(
                t.attempt.c.ended_at.is_(None),
                t.attempt.c.holds_write,
                t.attempt.c.account_id.is_not(None),
            ),
            select(t.runtime_account.c.id, literal(None), literal("ask")).where(
                text(
                    "EXISTS (SELECT 1 FROM pg_locks l WHERE l.classid = 70421005 "
                    "AND l.objid::bigint = (hashtext(runtime_account.id)::bigint & 4294967295) "
                    "AND l.objsubid = 2 AND l.granted "
                    "AND l.database = (SELECT oid FROM pg_database WHERE datname = current_database()))"
                )
            ),
        )
    )


def running_account_counts():
    attempts = open_account_attempts().subquery()
    return select(attempts.c.account_id, func.count().label("running_count")).group_by(attempts.c.account_id)


def occupied_accounts():
    """Có ít nhất một lượt: cấm sửa credential, không phải hết chỗ."""
    return select(open_account_attempts().subquery().c.account_id).distinct()


def load_facts(conn: Connection, now: datetime) -> Facts:
    rows = (
        conn.execute(select(t.runtime_account).where(t.runtime_account.c.status == "active")).mappings().all()
    )
    models: dict[str, list[tuple[str, str]]] = {}
    allowed_models: dict[str, list[str]] = {}
    for row in conn.execute(select(t.runtime_account_model)).mappings():
        models.setdefault(row["account_id"], []).append((row["model"], row["status"]))
        if row["allowed"]:
            allowed_models.setdefault(row["account_id"], []).append(row["model"])
    running = dict(conn.execute(running_account_counts()).all())
    changing = set(
        conn.scalars(
            select(t.runtime_account_save_intent.c.target_account_id).where(
                t.runtime_account_save_intent.c.state.in_(("intended", "file_written"))
            )
        )
    )
    switches = dict(
        conn.execute(select(t.runtime_cli_settings.c.cli, t.runtime_cli_settings.c.auto_switch)).all()
    )
    accounts = tuple(
        Account(
            id=r["id"],
            cli="claude" if r["provider"] == "anthropic" else "codex",
            position=r["position"],
            epoch=r["epoch"],
            kind=r["kind"],
            enabled=r["enabled"],
            needs_signin=r["needs_signin_at"] is not None,
            models=tuple(sorted(models.get(r["id"], []))),
            allowed_models=tuple(sorted(allowed_models.get(r["id"], []))),
            running_count=running.get(r["id"], 0),
            max_parallel=r["max_parallel"],
            changing=r["id"] in changing,
            quota_exhausted_at=r["quota_exhausted_at"],
            next_try_at=r["next_try_at"],
            rate_limited_until=r["rate_limited_until"],
            probe_attempt_id=r["probe_attempt_id"],
            probe_lease_expires_at=r["probe_lease_expires_at"],
        )
        for r in rows
        if r["provider"] in ("anthropic", "openai")
    )
    return Facts(
        accounts=accounts,
        subscription_clis=tuple(
            sorted({a.cli for a in accounts if a.enabled and a.kind in ("claude_login", "chatgpt")})
        ),
        assignments=tuple(
            Assignment(
                scope=r.scope,
                item=r.item,
                level=r.level,
                choices=tuple((c["account_id"], c["model"]) for c in r.choices),
                efforts=tuple(c.get("effort") for c in r.choices)
                if any("effort" in c for c in r.choices)
                else (),
                revision=r.revision,
            )
            for r in conn.execute(select(t.assignment))
        ),
        automatic_models=tuple(
            conn.execute(select(t.automatic_model.c.cli, t.automatic_model.c.tier, t.automatic_model.c.model))
        ),
        auto_switch=(("claude", switches.get("claude", True)), ("codex", switches.get("codex", True))),
    )


def settings_model_defaults(settings) -> tuple[tuple[str, str, str], ...]:
    return tuple(
        (cli, tier, model)
        for cli in ("claude", "codex")
        for tier in ("cheap", "strong")
        if (model := settings.default_model_for(cli, tier)) is not None
    )


def effort_for_attempt(
    conn: Connection, project_id: str, attempt_id: str
) -> Literal["low", "medium", "high"] | None:
    """Read the pinned effort from route evidence for an attempt."""
    route = conn.execute(
        select(t.manager_decision.c.after)
        .where(
            t.manager_decision.c.project_id == project_id,
            t.manager_decision.c.attempt_id == attempt_id,
            t.manager_decision.c.code == "route_chosen",
        )
        .order_by(t.manager_decision.c.at.desc(), t.manager_decision.c.id.desc())
        .limit(1)
    ).scalar_one_or_none()
    if not isinstance(route, dict):
        return None
    effort = route.get("effort")
    return cast(Literal["low", "medium", "high"], effort) if effort in ("low", "medium", "high") else None


def model_defaults(policy) -> dict[str, dict[str, str | None]]:
    defaults: dict[str, dict[str, str | None]] = {}
    for cli, tier, model in policy.model_defaults:
        defaults.setdefault(cli, {})[tier] = model
    return defaults


def load_step(conn: Connection, project_id: str, request_id: str, plan_version: int, step_index: int) -> Step:
    table = t.logical_step_account
    condition = (
        table.c.project_id == project_id,
        table.c.request_id == request_id,
        table.c.plan_version == plan_version,
        table.c.step_index == step_index,
    )
    row = conn.execute(select(table).where(*condition)).mappings().one_or_none()
    if row is None:
        return Step()
    tried = t.logical_step_account_tried
    pairs = conn.execute(
        select(tried.c.account_id, tried.c.model)
        .where(
            tried.c.project_id == project_id,
            tried.c.request_id == request_id,
            tried.c.plan_version == plan_version,
            tried.c.step_index == step_index,
            tried.c.round_no == row["round_no"],
        )
        .order_by(tried.c.account_id)
    )
    rows = tuple(pairs)
    return Step(
        cli=row["pinned_cli"],
        account_id=row["pinned_account_id"],
        tried=tuple(r.account_id for r in rows if r.model is None),
        tried_pairs=tuple((r.account_id, r.model) for r in rows if r.model is not None),
    )


def select_route(
    facts: Facts,
    step: Step,
    rules: RouteRules,
    stage: Any,
    risk: Literal["low", "med", "high"] | None,
    repair: bool,
    allowed: frozenset[Cli],
    certified: frozenset[Cli],
    author_cli: Cli | None,
    defaults: dict[str, dict[str, str | None]],
    now: datetime,
    *,
    stage_id: str | None = None,
    wish: ManagerWish | None = None,
) -> Chosen | Wait | Refused:
    tier = tier_for(rules, stage, risk, repair)
    level = ("hard" if tier == "strong" else "normal") if rules.roles[stage.role].tier == "risk" else ""
    stage_id = stage_id or getattr(stage, "id", None)
    row = next(
        (r for r in facts.assignments if r.scope == "stage" and r.item == stage_id and r.level == ""), None
    )
    if row is None:
        row = next(
            (r for r in facts.assignments if r.scope == "role" and r.item == stage.role and r.level == level),
            None,
        )
    assignment_version = digest_of(row) if row is not None else None
    is_design_review = stage_id == "system_design_review"
    if is_design_review and author_cli is not None and (row is None or row.scope == "role"):
        if row is None:
            rules = rules.model_copy(
                update={
                    "roles": {
                        **rules.roles,
                        stage.role: rules.roles[stage.role].model_copy(
                            update={"cli": review_order(rules.roles[stage.role].cli, author_cli)}
                        ),
                    }
                }
            )
        else:
            by_id = {account.id: account.cli for account in facts.accounts}
            choices = tuple(row.choices)
            row = row.model_copy(
                update={
                    "choices": tuple(choice for choice in choices if by_id.get(choice[0]) != author_cli)
                    + tuple(choice for choice in choices if by_id.get(choice[0]) == author_cli)
                }
            )
    result = _walk(facts, step, rules, stage, tier, allowed, certified, author_cli, defaults, now, row, wish)
    if wish is not None:
        if isinstance(result, Refused):
            result = result.model_copy(update={"reason": "manager_no_choice"})
        elif isinstance(result, Chosen):
            result = result.model_copy(
                update={
                    "reason": "manager_stronger" if wish.action == "stronger_model" else "manager_other_cli"
                }
            )
    return result.model_copy(
        update={
            "assignment": row.scope if row is not None else "automatic",
            "assignment_version": assignment_version,
        }
    )


def _walk(
    facts, step, rules, stage, tier, allowed, certified, author_cli, defaults, now, row, wish
) -> Chosen | Wait | Refused:
    automatic = row is None
    subscriptions = set(facts.subscription_clis) | {
        a.cli for a in facts.accounts if a.enabled and a.kind in ("claude_login", "chatgpt")
    }
    outside_scope = False
    by_id = {a.id: a for a in facts.accounts}
    candidates: list[
        tuple[Cli | None, Account | None, str | None, str, Literal["low", "medium", "high"] | None]
    ] = []
    if row is not None:
        for index, (account_id, model) in enumerate(row.choices):
            account = by_id.get(account_id)
            effort = row.efforts[index] if index < len(row.efforts) else None
            candidates.append((account.cli if account else None, account, model, account_id, effort))
        scoped = [cli for cli, account, _, _, _ in candidates if account is not None]
        outside_scope = bool(scoped) and not any(cli in allowed for cli in scoped)
    else:
        automatic_defaults = {(cli, tier): model for cli, tier, model in facts.automatic_models}
        for cli in (
            (step.cli,)
            if step.cli and getattr(stage, "id", None) != "system_design_review"
            else cli_order(rules, stage.role)
        ):
            accounts = sorted((a for a in facts.accounts if a.cli == cli), key=lambda a: (a.position, a.id))
            model = automatic_defaults.get((cli, tier), defaults.get(cli, {}).get(tier))
            candidates.extend((cli, a, model, a.id, None) for a in accounts)
            if not accounts:
                candidates.append((cli, None, model, cli, None))
    if wish is not None:
        candidates = [
            (cli, account, model, identifier, effort)
            for cli, account, model, identifier, effort in candidates
            if row is not None
            and account is not None
            and cli is not None
            and model is not None
            and (
                stronger_choice(facts, stage.role, cli, model, wish.cli, wish.model)
                if wish.action == "stronger_model"
                else wish.cli is not None and cli != wish.cli
            )
        ]
        pinned = next((cli for cli, _, _, identity, _ in candidates if identity == step.account_id), None)
        step = step.model_copy(
            update={"cli": pinned, "account_id": step.account_id if pinned is not None else None}
        )
    if row is not None and step.cli and not any(cli == step.cli for cli, _, _, _, _ in candidates):
        return Refused(reason="assignment_without_cli")
    rejected: list[tuple[str, RouteCode]] = []
    reasons: list[RouteCode] = []
    waits: list[Wait] = []
    busy_cli: Cli | None = None
    is_design_review = getattr(stage, "id", None) == "system_design_review"
    preferred_cli = (
        next((cli for cli in cli_order(rules, stage.role) if cli != author_cli), None)
        if is_design_review and author_cli is not None and (row is None or row.scope == "role")
        else None
    )
    if is_design_review and preferred_cli is not None and step.cli == preferred_cli:
        pinned_accounts = [account for cli, account, _, _, _ in candidates if cli == step.cli and account]
        if all(not account.enabled or account.needs_signin for account in pinned_accounts):
            step = step.model_copy(update={"cli": None, "account_id": None})
    for cli, account, model, identifier, effort in candidates:
        if (
            preferred_cli is not None
            and any(wait.cli == preferred_cli for wait in waits)
            and cli != preferred_cli
        ):
            break
        if step.cli and cli is not None and cli != step.cli:
            continue
        if busy_cli is not None and cli != busy_cli:
            continue
        if (
            step.cli
            and step.account_id
            and not dict(facts.auto_switch).get(cli, True)
            and identifier != step.account_id
        ):
            continue
        early: RouteCode | None = None
        if cli is not None and cli not in allowed:
            early = "cli_not_allowed"
        elif cli is not None and cli not in certified:
            early = "cli_not_certified"
        elif account is None:
            early = "no_account"
        if early:
            rejected_id = cli if automatic and cli is not None and early != "no_account" else identifier
            if automatic and (rejected_id, early) in rejected:
                continue
            rejected.append((rejected_id, early))
            reasons.append(early)
            continue
        assert account is not None and cli is not None
        probe = False
        live_probe = account.probe_attempt_id is not None and (
            account.probe_lease_expires_at is None or account.probe_lease_expires_at > now
        )
        code: RouteCode | None = None
        if automatic and account.kind == "api_key" and cli in subscriptions:
            code = "api_key_not_automatic"
        elif not account.enabled:
            code = "account_disabled"
        elif account.needs_signin:
            code = "needs_signin"
        elif not model:
            code = "model_missing"
        elif dict(account.models).get(model) != "available":
            code = (
                "model_not_allowed"
                if dict(account.models).get(model) == "not_allowed"
                else "model_not_checked"
            )
        elif model not in account.allowed_models:
            code = "model_off"
        elif account.changing:
            code = "account_changing"
        elif account.quota_exhausted_at and live_probe:
            # Lượt đang chạy là lượt thăm dò: vẫn là hết quota, không phải bận.
            code = "quota"
        elif account.running_count >= (1 if account.quota_exhausted_at else account.max_parallel):
            code = "busy"
        elif account.rate_limited_until and account.rate_limited_until > now:
            code = "rate_limited"
        elif account.quota_exhausted_at:
            probe = account.next_try_at is not None and account.next_try_at <= now and not live_probe
            if not probe:
                code = "quota"
        if (
            code is None
            and (account.id in step.tried or (account.id, model) in step.tried_pairs)
            and not probe
        ):
            code = "already_tried"
        if code is None:
            assert model is not None
            return Chosen(
                cli=cli,
                model=model,
                effort=effort,
                tier=tier,
                account_id=account.id,
                account_epoch=account.epoch,
                reason="probe" if probe else "earlier_unavailable" if rejected else "rule_order",
                rule_version=rules.version,
                probe=probe,
                independence=independence(author_cli, cli)
                if stage.role == "reviewer" and author_cli
                else None,
                skipped=tuple(rejected),
            )
        rejected.append((account.id, code))
        reasons.append(code)
        if code in ("busy", "account_changing", "rate_limited"):
            busy_cli = cli
            due = account.rate_limited_until if code == "rate_limited" else now + timedelta(seconds=30)
            if live_probe:
                due = min(
                    now + timedelta(minutes=5),
                    max(account.probe_lease_expires_at or now, now + timedelta(seconds=30)),
                )
            waits.append(
                Wait(
                    cli=cli,
                    account_id=account.id,
                    reason="rate_limit" if code == "rate_limited" else "busy",
                    next_try_at=due,
                )
            )
        elif code in ("quota", "already_tried"):
            due = account.next_try_at
            if live_probe:
                due = min(
                    now + timedelta(minutes=5),
                    max(account.probe_lease_expires_at or now, now + timedelta(seconds=30)),
                )
            if due is None:
                due = now + timedelta(minutes=30)
            elif due <= now:
                due = now + timedelta(seconds=30)
            waits.append(Wait(cli=cli, account_id=account.id, reason="quota", next_try_at=due))

    short = [w for w in waits if w.reason != "quota"]
    pool = short or ([w for w in waits if w.cli == waits[0].cli] if waits else [])
    if pool:
        return min(pool, key=lambda w: (w.next_try_at is None, w.next_try_at or now)).model_copy(
            update={"skipped": tuple(rejected)}
        )
    return Refused(
        reason="approval_scope" if outside_scope else reasons[0] if reasons else "no_account",
        skipped=tuple(rejected),
    )
