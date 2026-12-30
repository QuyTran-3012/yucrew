"""Worker kiểm bản nháp qua egress; chỉ giữ mã và tên model đã lọc."""

import json
import socket
from contextlib import nullcontext
from datetime import timedelta
from io import BytesIO
from threading import Event
from typing import Any
from uuid import uuid4

from sqlalchemy import Engine, select, update

from aegisflow.runtime import accounts
from aegisflow.runtime.account_models import models_to_check
from aegisflow.runtime.cli_check import CliModels, ask_model, run_id
from aegisflow.runtime.login import LoginRejected, borrow_login, run_alive
from aegisflow.runtime.provider_egress import Egress, EgressError, Origin, Trust
from aegisflow.runtime.provider_egress_wire import Limits
from aegisflow.runtime.sealed_box import BoxError, WorkerBox


class CheckFailure(Exception):
    def __init__(self, code: str):
        self.code = code
        super().__init__(code)


def _egress_code(error: EgressError) -> str:
    if error.code == "timeout":
        return "timeout"
    if error.code in (
        "origin_invalid",
        "address_refused",
        "connect_failed",
        "tls_failed",
        "redirect_refused",
    ):
        return "address"
    return "protocol"


def _request(egress: Egress, method: str, path: str, payload=None):
    raw = json.dumps(payload).encode() if payload is not None else b""
    with egress.request(
        method,
        path,
        body=BytesIO(raw),
        length=len(raw),
        headers=(("content-type", "application/json"), ("anthropic-version", "2023-06-01")),
    ) as response:
        body = b"".join(response.chunks())
        try:
            value = json.loads(body)
        except (ValueError, UnicodeError, RecursionError):
            value = None
        return response.status, value


def _status(status: int, value, *, models: bool = False) -> None:
    error = value.get("error") if isinstance(value, dict) else None
    if (
        not models
        and status in (403, 404)
        and isinstance(error, dict)
        and error.get("code") in ("model_not_found", "model_not_allowed")
    ):
        raise CheckFailure("model_missing")
    if status in (401, 403):
        raise CheckFailure("key")
    if status == 402:
        raise CheckFailure("money")
    if status == 429 and isinstance(value, dict):
        error = value.get("error")
        if isinstance(error, dict) and error.get("code") in ("insufficient_quota", "quota_exceeded"):
            raise CheckFailure("quota")
    if status == 404 and not models:
        raise CheckFailure("model_missing")
    if not 200 <= status < 300:
        raise CheckFailure("protocol")


def _models(value, secret: str, *, bounded: bool = True) -> tuple[str, ...]:
    if not isinstance(value, dict) or not isinstance(value.get("data"), list):
        raise CheckFailure("protocol")
    result, size = [], 0
    for item in value["data"][:500]:
        name = item.get("id") if isinstance(item, dict) else None
        if (
            isinstance(name, str)
            and 0 < len(name) <= 200
            and name.isprintable()
            and secret not in name
            and name not in result
        ):
            cost = len(json.dumps(name, ensure_ascii=False).encode("utf-8")) + 96
            if bounded and size + cost > 58000:
                break
            size += cost
            result.append(name)
    return tuple(result)


def _check(
    form,
    secret: str,
    result: dict[str, Any],
    *,
    trust,
    limits,
    resolver,
    purpose="save",
    model_defaults=(),
    known=(),
    renew=None,
    target=None,
    before_send=None,
) -> None:
    if form["kind"] in ("chatgpt", "claude_login"):
        raise CheckFailure("cli_required")
    claude = form["provider"] == "anthropic"
    origin = Origin(
        (form["custom_origin"] or ("https://api.anthropic.com" if claude else "https://api.openai.com"))
        + (form["api_path"] or "/v1")
    )
    prefix = origin.prefix
    listing, call = prefix + "/models", prefix + ("/messages" if claude else "/responses")
    auth_style = form["auth_style"] or ("bearer" if form["custom_origin"] is not None else "x_api_key")
    style = "x-api-key" if claude and auth_style == "x_api_key" else "bearer"
    if form["kind"] == "chatgpt":
        raise CheckFailure("protocol")
    egress = Egress(
        origin,
        secret,
        style,
        (("GET", listing), ("POST", call)),
        trust=trust,
        limits=limits,
        resolver=resolver,
    )
    names = ()
    if form["kind"] == "api_key" and target is None:
        status, value = _request(egress, "GET", listing)
        result["lines"].append("address")
        if status in (404, 405) and form["custom_origin"] is not None:
            result["lines"].append("none")
        else:
            _status(status, value, models=True)
            names = _models(value, secret)
            result["lines"].append("key")
    result["models"] = [{"model": name, "status": "not_checked"} for name in names]
    chosen = (target,) if target is not None else models_to_check(form, model_defaults, known)
    if not chosen:
        raise CheckFailure("model_missing")
    first_failure = None
    answered = 0
    for index, model in enumerate(chosen):
        if index and renew is not None:
            renew()
        payload = (
            {"model": model, "max_tokens": 1, "messages": [{"role": "user", "content": "."}]}
            if claude
            else {"model": model, "max_output_tokens": 16, "input": "."}
        )
        if target is not None and before_send is not None:
            before_send()
        try:
            status, value = _request(egress, "POST", call, payload)
            _status(status, value)
        except EgressError as error:
            first_failure = first_failure or _egress_code(error)
            continue
        except CheckFailure as error:
            if error.code == "model_missing":
                result["models"] = [m for m in result["models"] if m["model"] != model]
                result["models"].append({"model": model, "status": "not_allowed"})
            if error.code == "key":
                raise CheckFailure("key" if answered else first_failure or "key") from None
            first_failure = first_failure or error.code
            continue
        if (
            not isinstance(value, dict)
            or value.get("model") != model
            or (claude and (value.get("type") != "message" or not isinstance(value.get("content"), list)))
            or (
                not claude
                and (value.get("object") != "response" or not isinstance(value.get("output"), list))
            )
        ):
            first_failure = first_failure or "protocol"
            continue
        if target is not None:
            blocks = value.get("content") if claude else value.get("output")
            if not isinstance(blocks, list):
                raise CheckFailure("protocol")
            if not claude:
                blocks = [
                    part
                    for item in blocks
                    if isinstance(item, dict)
                    and item.get("type") == "message"
                    and isinstance(item.get("content"), list)
                    for part in item["content"]
                ]
            if not any(
                isinstance(part, dict)
                and part.get("type") == ("text" if claude else "output_text")
                and isinstance(part.get("text"), str)
                and part["text"].strip()
                for part in blocks
            ):
                raise CheckFailure("protocol")
        result["models"] = [m for m in result["models"] if m["model"] != model]
        # 500 tên tối đa, dành chỗ cho các model thực sự gọi.
        result["models"] = result["models"][-498:]
        result["models"].append({"model": model, "status": "available"})
        answered += 1
    if not answered:
        raise CheckFailure(first_failure or "model_missing")
    result["lines"].append("models")


def _list_api(form, secret, result, *, trust, limits, resolver):
    claude = form["provider"] == "anthropic"
    origin = Origin(
        (form["custom_origin"] or ("https://api.anthropic.com" if claude else "https://api.openai.com"))
        + (form["api_path"] or "/v1")
    )
    path = origin.prefix + "/models"
    auth_style = form["auth_style"] or ("bearer" if form["custom_origin"] is not None else "x_api_key")
    style = "x-api-key" if claude and auth_style == "x_api_key" else "bearer"
    egress = Egress(origin, secret, style, (("GET", path),), trust=trust, limits=limits, resolver=resolver)
    status, value = _request(egress, "GET", path)
    if status in (404, 405) and form["custom_origin"] is not None:
        raise CheckFailure("list_unsupported")
    _status(status, value, models=True)
    try:
        names = _models(value, secret, bounded=False)
    except CheckFailure:
        raise CheckFailure("list_unreadable") from None
    result["models"] = [{"model": name, "status": "not_checked"} for name in names]


def _list_subscription(engine, box, claim, result, *, docker, binaries, stop, test_endpoint, network):
    form = claim["form"]
    if form["kind"] == "claude_login":
        raise CheckFailure("list_unsupported")
    if docker is None or not binaries or "codex" not in binaries:
        raise CheckFailure("cli_unavailable")
    try:
        binary = binaries["codex"]()
    except Exception:
        raise CheckFailure("cli_unavailable") from None
    check_id = "check" + uuid4().hex
    try:
        with borrow_login(
            box.data_dir,
            claim["account_id"],
            run_id(check_id),
            stop=stop.is_set,
            wait_s=0,
            alive=lambda identity: run_alive(engine, docker, identity),
            kind="chatgpt",
            exclusive=True,
        ) as loan:
            outcome = ask_model(
                docker,
                box.data_dir,
                cli="codex",
                binary=binary,
                credential="chatgpt",
                model="",
                stop=stop,
                timeout_s=45,
                loan=loan,
                check_id=check_id,
                test_endpoint=test_endpoint,
                network=network,
                operation="list_models",
            )
    except LoginRejected as error:
        if error.code == "login_busy":
            raise accounts.AccountError("account_busy") from None
        raise CheckFailure("key") from None
    if stop.is_set():
        raise LeaseLost()
    if not isinstance(outcome, CliModels) or outcome.code != "ok":
        raise CheckFailure("list_unreadable")
    result["models"] = [{"model": name, "status": "not_checked"} for name in outcome.models]


class LeaseLost(Exception):
    pass


def check_subscription(
    engine,
    box,
    claim,
    result,
    *,
    docker,
    binaries,
    stop,
    test_endpoint=None,
    network=None,
    model_defaults=(),
    known=(),
    target=None,
    before_send=None,
):
    form = claim["form"]
    cli = "claude" if form["kind"] == "claude_login" else "codex"
    if docker is None or not binaries or cli not in binaries:
        raise CheckFailure("cli_unavailable")
    try:
        binary = binaries[cli]()
    except Exception:
        raise CheckFailure("cli_unavailable") from None
    if cli == "codex" and claim.get("account_id") is None:
        raise CheckFailure("cli_required")
    model_form = dict(form, provider=form.get("provider", "anthropic" if cli == "claude" else "openai"))
    chosen = (target,) if target is not None else models_to_check(model_form, model_defaults, known)
    if not chosen:
        raise CheckFailure("model_missing")
    first_failure = None
    answered = 0
    secret = None
    for index, model in enumerate(chosen):
        if index:
            _renew_lease(engine, claim)
        check_id = "check" + uuid4().hex

        def alive(identity):
            return run_alive(engine, docker, identity)

        try:
            loan_context = (
                borrow_login(
                    box.data_dir,
                    claim["account_id"],
                    run_id(check_id),
                    stop=stop.is_set,
                    wait_s=0,
                    alive=alive,
                    kind=form["kind"],
                    exclusive=True,
                )
                if form["kind"] in ("chatgpt", "claude_login")
                else nullcontext(None)
            )
            with loan_context as loan:
                if target is not None and before_send is not None:
                    before_send()
                outcome = ask_model(
                    docker,
                    box.data_dir,
                    cli=cli,
                    binary=binary,
                    credential=form["kind"],
                    model=model,
                    stop=stop,
                    timeout_s=45,
                    secret=secret,
                    loan=loan,
                    check_id=check_id,
                    test_endpoint=test_endpoint,
                    network=network,
                )
        except LoginRejected as error:
            if error.code == "login_busy":
                raise accounts.AccountError("account_busy") from None
            raise CheckFailure("key") from None
        if outcome.code != "ok" and stop.is_set():
            raise LeaseLost()  # worker dừng giữa chừng không nói gì về tài khoản; lượt sau kiểm lại
        if outcome.code == "model_missing":
            result["models"].append({"model": model, "status": "not_allowed"})
        if outcome.code != "ok":
            if outcome.code == "key":
                raise CheckFailure("key" if answered else first_failure or "key")
            first_failure = first_failure or outcome.code
            continue
        result["models"].append({"model": model, "status": "available"})
        answered += 1
        if "key" not in result["lines"]:
            result["lines"].append("key")
    if not answered:
        raise CheckFailure(first_failure or "model_missing")
    result["lines"].append("models")


def _renew_lease(engine, claim):
    with engine.begin() as conn:
        row = (
            conn.execute(select(accounts.DRAFT).where(accounts.DRAFT.c.id == claim["id"]).with_for_update())
            .mappings()
            .one_or_none()
        )
        now = accounts._now(conn, None)
        if (
            row is None
            or row["state"] != "checking"
            or row["worker_id"] != claim["worker_id"]
            or row["revision"] != claim["revision"]
            or row["lease_expires_at"] <= now
            or row["expires_at"] <= now
        ):
            raise LeaseLost()
        conn.execute(
            update(accounts.DRAFT)
            .where(accounts.DRAFT.c.id == claim["id"])
            .values(lease_expires_at=min(row["expires_at"], now + timedelta(minutes=2)))
        )


def _mark_allow_sent(engine, claim):
    with engine.begin() as conn:
        row = (
            conn.execute(select(accounts.DRAFT).where(accounts.DRAFT.c.id == claim["id"]).with_for_update())
            .mappings()
            .one_or_none()
        )
        now = accounts._now(conn, None)
        if (
            row is None
            or row["state"] != "checking"
            or row["worker_id"] != claim["worker_id"]
            or row["revision"] != claim["revision"]
            or row["lease_expires_at"] <= now
            or row["expires_at"] <= now
        ):
            raise LeaseLost()
        result = {"lines": ["sent"], "models": claim["result"]["models"]}
        conn.execute(update(accounts.DRAFT).where(accounts.DRAFT.c.id == claim["id"]).values(result=result))


def run_check(
    engine: Engine,
    box: WorkerBox,
    identity: str,
    worker: str,
    *,
    trust: Trust | None = None,
    limits: Limits | None = None,
    resolver=socket.getaddrinfo,
    docker=None,
    binaries=None,
    stop=None,
    test_endpoint=None,
    network=None,
    model_defaults=(),
) -> bool:
    with engine.begin() as conn:
        claimed = accounts.claim_draft(conn, identity, worker)
    if claimed is None:
        return False
    claim: dict[str, Any] = dict(claimed)
    with engine.connect() as conn:
        from aegisflow.db import tables as t

        automatic = tuple(
            conn.execute(select(t.automatic_model.c.cli, t.automatic_model.c.tier, t.automatic_model.c.model))
        )
        model_defaults = (*model_defaults, *automatic)
        if claim["account_id"] is not None and claim["purpose"] != "models":
            known = tuple(
                conn.execute(
                    select(t.runtime_account_model.c.model, t.runtime_account_model.c.allowed)
                    .where(t.runtime_account_model.c.account_id == claim["account_id"])
                    .order_by(t.runtime_account_model.c.model)
                )
            )
            chosen = models_to_check(claim["form"], model_defaults, known) if known else ()
            claim = dict(claim, form=dict(claim["form"], models=chosen))
            # Tập rỗng cũng phải chặn kiểm model tự động mới.
            if not chosen:
                model_defaults = ()
    known = ()
    result: dict[str, Any] = {"lines": [], "models": []}
    target = (
        claim["result"]["models"][0]["model"]
        if claim["purpose"] == "models" and claim["result"] is not None
        else None
    )
    try:
        if target is not None and claim["result"] is not None and "sent" in claim["result"]["lines"]:
            raise CheckFailure("check_unknown")
        if (
            target is None
            and claim["purpose"] == "models"
            and claim["form"]["kind"] in ("chatgpt", "claude_login")
        ):
            _list_subscription(
                engine,
                box,
                claim,
                result,
                docker=docker,
                binaries=binaries,
                stop=stop or Event(),
                test_endpoint=test_endpoint,
                network=network,
            )
        elif target is None and claim["purpose"] == "models":
            raw = (
                box.open(accounts.binding(claim), claim["credential_ciphertext"])
                if claim["credential_ciphertext"] is not None
                else accounts.read_credential(engine, box.data_dir, claim)
            )
            _list_api(
                claim["form"],
                raw.decode("ascii"),
                result,
                trust=trust,
                limits=limits or Limits(body=2 * 1024 * 1024, connect=5, idle=5, total=15),
                resolver=resolver,
            )
        elif claim["form"]["kind"] in ("chatgpt", "claude_login"):
            check_subscription(
                engine,
                box,
                claim,
                result,
                docker=docker,
                binaries=binaries,
                stop=stop or Event(),
                test_endpoint=test_endpoint,
                network=network,
                model_defaults=model_defaults,
                known=known,
                target=target,
                before_send=lambda: _mark_allow_sent(engine, claim),
            )
        else:
            raw = (
                box.open(accounts.binding(claim), claim["credential_ciphertext"])
                if claim["credential_ciphertext"] is not None
                else accounts.read_credential(engine, box.data_dir, claim)
            )
            secret = raw.decode("ascii")
            _check(
                claim["form"],
                secret,
                result,
                trust=trust,
                limits=limits or Limits(body=2 * 1024 * 1024, connect=5, idle=5, total=15),
                resolver=resolver,
                purpose=claim["purpose"],
                model_defaults=model_defaults,
                known=known,
                renew=lambda: _renew_lease(engine, claim),
                target=target,
                before_send=lambda: _mark_allow_sent(engine, claim),
            )
        code = "ok"
    except LeaseLost:
        return False
    except accounts.AccountError as error:
        if error.code == "account_busy":
            return False
        code = "key"
    except (BoxError, UnicodeError, OSError):
        code = "key"
    except CheckFailure as error:
        code = error.code
    except EgressError as error:
        code = _egress_code(error)
    result["lines"].append(code)
    with engine.begin() as conn:
        return accounts.finish_check(conn, claim, worker, code, result)
