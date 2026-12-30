"""Chọn tài khoản và gửi một lượt hỏi dùng AI."""

import json
import socket
from datetime import UTC, datetime, timedelta
from io import BytesIO
from typing import Literal

from sqlalchemy import Connection, select

from aegisflow.contracts.base import Contract
from aegisflow.contracts.usage import UsageRecord
from aegisflow.db import tables as t
from aegisflow.orchestration.selector import Account, load_facts
from aegisflow.runtime.accounts import AccountError, read_credential
from aegisflow.runtime.provider_egress import Egress, EgressError, Origin


class Unavailable(Contract):
    code: Literal["no_account", "needs_signin", "model_missing", "model_off", "quota", "rate_limited", "busy"]
    returns_at: datetime | None = None


class Picked(Account):
    model: str


def pick(
    conn: Connection,
    tier: Literal["cheap", "strong"] | None = None,
    defaults=None,
    now: datetime | None = None,
    *,
    work="ask",
    facts=None,
    waiting=None,
) -> Picked | Unavailable:
    now = now or datetime.now(UTC)
    tier = tier or ("strong" if work == "manager" else "cheap")
    defaults = defaults or {}
    facts = facts if facts is not None else load_facts(conn, now)
    waiting = waiting if waiting is not None else waiting_accounts(conn)
    automatic = {(cli, tier): model for cli, tier, model in facts.automatic_models}
    stored = next((a for a in facts.assignments if a.scope == "work" and a.item == work), None)
    by_id = {a.id: a for a in facts.accounts}
    if stored is not None:
        pairs = tuple((by_id.get(identity), model) for identity, model in stored.choices)
    else:
        subscriptions = tuple(
            a for a in facts.accounts if a.enabled and a.kind in ("claude_login", "chatgpt")
        )
        accounts = sorted(
            subscriptions or tuple(a for a in facts.accounts if a.kind == "api_key"),
            key=lambda a: (bool(subscriptions) and a.cli != "claude", a.position, a.id),
        )
        pairs = tuple((a, automatic.get((a.cli, tier), defaults.get(a.cli, {}).get(tier))) for a in accounts)
    reasons: list[Unavailable] = []
    for account, model in pairs:
        if account is None:
            continue
        if not account.enabled:
            continue
        if account.changing:
            reasons.append(Unavailable(code="busy"))
            continue
        if account.needs_signin:
            reasons.append(Unavailable(code="needs_signin"))
            continue
        if not model or (model, "available") not in account.models:
            reasons.append(Unavailable(code="model_missing"))
            continue
        if model not in account.allowed_models:
            reasons.append(Unavailable(code="model_off"))
            continue
        if account.rate_limited_until and account.rate_limited_until > now:
            reasons.append(Unavailable(code="rate_limited", returns_at=account.rate_limited_until))
            continue
        # Đã tới giờ thử lại thì chính lượt này là lượt thử, không chờ một stage nào mở khóa giúp.
        if account.quota_exhausted_at and (account.next_try_at is None or account.next_try_at > now):
            reasons.append(Unavailable(code="quota", returns_at=account.next_try_at))
            continue
        if account.kind in ("claude_login", "chatgpt") and (
            account.running_count >= (1 if account.quota_exhausted_at else account.max_parallel)
            or account.id in waiting
        ):
            reasons.append(Unavailable(code="busy"))
            continue
        return Picked(**account.model_dump(), model=model)
    timed = [r for r in reasons if r.returns_at is not None]
    if timed:
        return min(timed, key=lambda r: r.returns_at or now)
    for code in ("needs_signin", "model_missing", "model_off", "quota", "rate_limited", "busy"):
        for reason in reasons:
            if reason.code == code:
                return reason
    return Unavailable(code="no_account")


def waiting_query():
    latest = (
        select(t.manager_decision.c.after)
        .where(
            t.manager_decision.c.project_id == t.stage_run.c.project_id,
            t.manager_decision.c.stage_run_id == t.stage_run.c.id,
            t.manager_decision.c.cause == "route",
        )
        .order_by(t.manager_decision.c.at.desc(), t.manager_decision.c.id.desc())
        .limit(1)
        .correlate(t.stage_run)
        .scalar_subquery()
    )
    return (
        select(latest["account_id"].astext)
        .where(
            t.stage_run.c.status == "queued",
            t.stage_run.c.reason.in_(("busy", "quota")),
        )
        .select_from(t.stage_run)
    )


def waiting_accounts(conn):
    return frozenset(conn.scalars(waiting_query()))


def stage_waiting(conn, account_id):
    return account_id in waiting_accounts(conn)


class Answered(Contract):
    text: str
    usage: UsageRecord
    truncated: bool
    problem: Literal["protocol"] | None = None


class NotSent(Contract):
    code: str


class Refused(Contract):
    code: str
    returns_at: datetime | None = None


class Unknown(Contract):
    code: str


def _counter(value):
    return value if type(value) is int and value >= 0 else None


def _answer(value, provider, model, call_id, now):
    usage = value.get("usage") if isinstance(value.get("usage"), dict) else {}
    inp, out = _counter(usage.get("input_tokens")), _counter(usage.get("output_tokens"))
    input_details = usage.get("input_tokens_details")
    output_details = usage.get("output_tokens_details")
    input_details = input_details if isinstance(input_details, dict) else {}
    output_details = output_details if isinstance(output_details, dict) else {}
    read = (
        _counter(usage.get("cache_read_input_tokens"))
        if provider == "anthropic"
        else _counter(input_details.get("cached_tokens"))
    )
    write = _counter(usage.get("cache_creation_input_tokens")) if provider == "anthropic" else None
    total = inp
    if provider == "anthropic":
        total = inp + read + write if inp is not None and read is not None and write is not None else None
    receipt = value.get("id")
    if not isinstance(receipt, str) or not receipt or len(receipt) > 200:
        receipt = None
    record = UsageRecord(
        provider=provider,
        model=model,
        adapter_namespace="ask_manager",
        adapter_call_key=call_id,
        source_namespace=provider if receipt else None,
        provider_call_id=receipt,
        observed_at=now,
        input_total=total,
        input_uncached=inp if provider == "anthropic" else None,
        cache_read=read,
        cache_write=write,
        output_total=out,
        reasoning_output=_counter(output_details.get("reasoning_tokens")),
    )
    blocks = value.get("content") if provider == "anthropic" else value.get("output")
    texts = []
    if isinstance(blocks, list):
        for block in blocks:
            if not isinstance(block, dict):
                continue
            content = [block] if provider == "anthropic" else block.get("content", [])
            if isinstance(content, list):
                texts.extend(
                    item["text"]
                    for item in content
                    if isinstance(item, dict)
                    and item.get("type") in ("text", "output_text")
                    and isinstance(item.get("text"), str)
                )
    text = "".join(texts)
    bad = not text or len(text.encode()) > 256 * 1024 or value.get("model") != model
    return Answered(
        text="" if bad else text,
        usage=record,
        truncated=value.get("stop_reason") == "max_tokens" or value.get("status") == "incomplete",
        problem="protocol" if bad else None,
    )


def call(
    engine,
    data_dir,
    account,
    messages,
    *,
    output_tokens,
    call_id,
    still_mine,
    now,
    trust=None,
    limits=None,
    resolver=socket.getaddrinfo,
    docker=None,
    binaries=None,
):
    if not still_mine():
        return NotSent(code="lease_lost")
    if account.kind in ("claude_login", "chatgpt"):
        from aegisflow.ask_manager.cli_dispatch import dispatch

        return dispatch(
            engine,
            data_dir,
            account,
            messages,
            output_tokens=output_tokens,
            call_id=call_id,
            still_mine=still_mine,
            docker=docker,
            binaries=binaries,
        )
    with engine.connect() as conn:
        row = (
            conn.execute(select(t.runtime_account).where(t.runtime_account.c.id == account.id))
            .mappings()
            .one_or_none()
        )
    if (
        row is None
        or row["epoch"] != account.epoch
        or not row["enabled"]
        or row["status"] != "active"
        or row["kind"] != "api_key"
    ):
        return NotSent(code="account_changed")
    try:
        key = read_credential(
            engine, data_dir, {"account_id": account.id, "credential_version": row["credential_version"]}
        ).decode("utf-8")
    except (AccountError, OSError, UnicodeError):
        return NotSent(code="account_changed")
    with engine.connect() as conn:
        current = (
            conn.execute(select(t.runtime_account).where(t.runtime_account.c.id == account.id))
            .mappings()
            .one_or_none()
        )
        changing = conn.scalar(
            select(t.runtime_account_save_intent.c.id)
            .where(
                t.runtime_account_save_intent.c.target_account_id == account.id,
                t.runtime_account_save_intent.c.state.in_(("intended", "file_written")),
            )
            .limit(1)
        )
    if (
        current is None
        or changing
        or current["epoch"] != account.epoch
        or not current["enabled"]
        or current["status"] != "active"
        or current["kind"] != "api_key"
        or current["credential_version"] != row["credential_version"]
        or current["needs_signin_at"] is not None
    ):
        return NotSent(code="account_changed")
    provider = row["provider"]
    model = account.model
    if not model:
        return NotSent(code="model_missing")
    system = "\n".join(m.content for m in messages if m.role == "system")
    inputs = [{"role": m.role, "content": m.content} for m in messages if m.role != "system"]
    anthropic = provider == "anthropic"
    body = (
        {
            "model": model,
            "max_tokens": output_tokens,
            "system": [{"type": "text", "text": system, "cache_control": {"type": "ephemeral"}}],
            "messages": inputs,
        }
        if anthropic
        else {
            "model": model,
            "max_output_tokens": output_tokens,
            "instructions": system,
            "input": inputs,
            "store": False,
        }
    )
    try:
        origin = Origin(
            (row["custom_origin"] or ("https://api.anthropic.com" if anthropic else "https://api.openai.com"))
            + (row["api_path"] or "/v1")
        )
        path = origin.prefix + ("/messages" if anthropic else "/responses")
        style = (
            "x-api-key"
            if anthropic
            and (row["auth_style"] or ("bearer" if row["custom_origin"] else "x_api_key")) == "x_api_key"
            else "bearer"
        )
        egress = Egress(origin, key, style, (("POST", path),), trust=trust, limits=limits, resolver=resolver)
        raw = json.dumps(body).encode()
    except EgressError as error:  # cấu hình sai thì chưa có gì được gửi
        return NotSent(code=error.code)
    except (ValueError, TypeError):
        return NotSent(code="protocol")
    if not still_mine():
        return NotSent(code="lease_lost")
    try:
        with egress.request(
            "POST",
            path,
            body=BytesIO(raw),
            length=len(raw),
            headers=(("content-type", "application/json"), ("anthropic-version", "2023-06-01")),
        ) as response:
            chunks = []
            for chunk in response.chunks():
                if not still_mine():
                    return Unknown(code="lease_lost")
                chunks.append(chunk)
            try:
                value = json.loads(b"".join(chunks))
            except (ValueError, UnicodeError, RecursionError):
                value = None
            if 400 <= response.status < 500:
                error = value.get("error", {}) if isinstance(value, dict) else {}
                code = error.get("code") if isinstance(error, dict) else None
                status = response.status
                reason = (
                    "quota"
                    if status == 429 and code in ("insufficient_quota", "quota_exceeded")
                    else "rate_limited"
                    if status == 429
                    else "model_missing"
                    if status == 404 or code in ("model_not_found", "model_not_allowed")
                    else "key"
                    if status in (401, 403)
                    else "money"
                    if status == 402
                    else "too_large"
                    if status == 413
                    else "protocol"
                )
                retry = dict(response.headers).get("retry-after")
                returns = (
                    now + timedelta(seconds=min(int(retry), 3600))
                    if reason == "rate_limited" and retry and retry.isdigit()
                    else None
                )
                return Refused(code=reason, returns_at=returns)
            if not 200 <= response.status < 300 or not isinstance(value, dict):
                return Unknown(code="protocol")
            return _answer(value, provider, model, call_id, now)
    except EgressError as error:
        return Unknown(code=error.code) if error.sent else NotSent(code=error.code)
    except (ValueError, TypeError, KeyError, OverflowError):
        return Unknown(code="protocol")
    finally:
        key = ""
