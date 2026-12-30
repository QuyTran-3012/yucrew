"""Kho tài khoản và bản nháp; API không cần đọc thư mục runtime."""

import errno
import fcntl
import hashlib
import logging
import os
import stat
import time
from collections.abc import Callable
from contextlib import ExitStack, contextmanager
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, Literal
from uuid import uuid4
from weakref import WeakKeyDictionary

from sqlalchemy import Connection, Engine, delete, func, insert, select, text, tuple_, update
from sqlalchemy.dialects.postgresql import insert as pg_insert

from aegisflow.contracts.base import Contract, canonical_json
from aegisflow.db import tables as t
from aegisflow.orchestration.selector import occupied_accounts
from aegisflow.runtime.gates import account_lock
from aegisflow.runtime.provider_egress import EgressError, Origin
from aegisflow.runtime.sealed_box import Binding, BoxError, WorkerBox, seal
from aegisflow.settings import Settings

PROVIDERS = {"claude": "anthropic", "codex": "openai"}
DRAFT = t.runtime_account_draft
ACCOUNT = t.runtime_account
INTENT = t.runtime_account_save_intent


class AccountError(Exception):
    def __init__(self, code: str):
        self.code = code
        super().__init__(code)


class AccountForm(Contract):
    provider: Literal["anthropic", "openai"]
    kind: Literal["api_key", "chatgpt", "claude_login"]
    label: str
    custom_origin: str | None = None
    api_path: str | None = None
    auth_style: Literal["x_api_key", "bearer"] | None = None
    models: tuple[str, ...] = ()

    def normalized(self) -> dict[str, Any]:
        values = self.model_dump(mode="json")
        if (
            not self.label.strip()
            or len(self.label) > 200
            or not self.label.isprintable()
            or (self.kind == "chatgpt" and self.provider != "openai")
            or (self.kind == "claude_login" and self.provider != "anthropic")
            or (self.auth_style is not None and (self.provider != "anthropic" or self.kind != "api_key"))
        ):
            raise AccountError("form_invalid")
        values["label"] = self.label.strip()
        if len(self.models) > 5:
            raise AccountError("form_invalid")
        for value in self.models:
            if not value.strip() or len(value) > 200 or not value.isprintable():
                raise AccountError("form_invalid")
        values["models"] = list(dict.fromkeys(value.strip() for value in self.models))
        if (self.custom_origin is None) != (self.api_path is None):
            raise AccountError("address")
        if self.custom_origin is not None:
            if self.kind != "api_key":
                raise AccountError("address")
            try:
                origin = Origin(self.custom_origin + (self.api_path or ""))
                # Origin chuẩn hóa cả đường dẫn; không nhận path ẩn trong ô origin.
                base = Origin(self.custom_origin)
                if base.prefix:
                    raise EgressError("origin_invalid")
                values["custom_origin"] = f"https://{origin.host}" + (
                    f":{origin.port}" if origin.port != 443 else ""
                )
                values["api_path"] = origin.prefix or "/"
            except EgressError:
                raise AccountError("address") from None
        if self.provider == "anthropic" and self.kind == "api_key":
            values["auth_style"] = self.auth_style or (
                "bearer" if self.custom_origin is not None else "x_api_key"
            )
        return values


def account_form(row) -> AccountForm:
    return AccountForm(**{k: row[k] for k in AccountForm.model_fields if k != "models"})


def _provider(cli: str) -> str:
    if cli not in PROVIDERS:
        raise AccountError("cli_invalid")
    return PROVIDERS[cli]


def _now(conn: Connection, now: datetime | None) -> datetime:
    return now if now is not None else conn.execute(select(func.clock_timestamp())).scalar_one()


def _owner(conn: Connection, owner: str) -> None:
    if not conn.scalar(select(t.actor.c.id).where(t.actor.c.id == owner, t.actor.c.kind == "owner")):
        raise AccountError("not_found")


def _row(conn: Connection, table, identity: str):
    row = conn.execute(select(table).where(table.c.id == identity).with_for_update()).mappings().one_or_none()
    if row is None:
        raise AccountError("not_found")
    return row


def _revision(row, revision: int) -> None:
    if row["revision"] != revision:
        raise AccountError("revision_conflict")


def list_accounts(
    conn: Connection, cli: str, *, after: tuple[int, str] | None = None, limit: int = 100
) -> tuple[dict[str, Any], ...]:
    stmt = select(ACCOUNT).where(ACCOUNT.c.provider == _provider(cli), ACCOUNT.c.status == "active")
    if after is not None:
        stmt = stmt.where(tuple_(ACCOUNT.c.position, ACCOUNT.c.id) > after)
    return tuple(
        dict(r)
        for r in conn.execute(
            stmt.order_by(ACCOUNT.c.position, ACCOUNT.c.id).limit(max(1, min(limit, 500)))
        ).mappings()
    )


def set_order(conn: Connection, cli: str, order: tuple[tuple[str, int], ...]) -> None:
    rows = (
        conn.execute(
            select(ACCOUNT)
            .where(ACCOUNT.c.provider == _provider(cli), ACCOUNT.c.status == "active")
            .order_by(ACCOUNT.c.id)
            .with_for_update()
        )
        .mappings()
        .all()
    )
    indexed = {r["id"]: r for r in rows}
    if len(order) != len(indexed) or {i for i, _ in order} != indexed.keys():
        raise AccountError("revision_conflict")
    for identity, revision in order:
        _revision(indexed[identity], revision)
    for position, (identity, _) in enumerate(order):
        conn.execute(
            update(ACCOUNT)
            .where(ACCOUNT.c.id == identity)
            .values(position=position, revision=ACCOUNT.c.revision + 1)
        )


def set_account_enabled(conn: Connection, identity: str, revision: int, enabled: bool) -> None:
    row = _row(conn, ACCOUNT, identity)
    _revision(row, revision)
    if row["status"] != "active":
        raise AccountError("not_found")
    conn.execute(
        update(ACCOUNT).where(ACCOUNT.c.id == identity).values(enabled=enabled, revision=revision + 1)
    )


def set_account_parallel(conn: Connection, identity: str, revision: int, max_parallel: int) -> None:
    row = _row(conn, ACCOUNT, identity)
    _revision(row, revision)
    if row["status"] != "active":
        raise AccountError("not_found")
    if type(max_parallel) is not int or not 1 <= max_parallel <= 4:
        raise AccountError("form_invalid")
    conn.execute(
        update(ACCOUNT)
        .where(ACCOUNT.c.id == identity)
        .values(max_parallel=max_parallel, revision=revision + 1)
    )


def cli_settings(conn: Connection, cli: str) -> dict[str, Any]:
    _provider(cli)
    row = (
        conn.execute(select(t.runtime_cli_settings).where(t.runtime_cli_settings.c.cli == cli))
        .mappings()
        .one_or_none()
    )
    return dict(row) if row is not None else {"cli": cli, "auto_switch": True, "revision": 1}


def set_auto_switch(conn: Connection, cli: str, revision: int, enabled: bool) -> None:
    _provider(cli)
    table = t.runtime_cli_settings
    conn.execute(pg_insert(table).values(cli=cli).on_conflict_do_nothing())
    row = conn.execute(select(table).where(table.c.cli == cli).with_for_update()).mappings().one()
    _revision(row, revision)
    conn.execute(update(table).where(table.c.cli == cli).values(auto_switch=enabled, revision=revision + 1))


def import_legacy(conn: Connection, settings: Settings) -> None:
    for cli, provider in PROVIDERS.items():
        identity = getattr(settings, cli + "_account")
        row = (
            conn.execute(select(ACCOUNT).where(ACCOUNT.c.id == identity, ACCOUNT.c.provider == provider))
            .mappings()
            .one_or_none()
        )
        identity = row["id"] if row else None
        claimed = conn.scalar(
            pg_insert(t.runtime_account_import)
            .values(provider=provider, account_id=identity)
            .on_conflict_do_nothing()
            .returning(t.runtime_account_import.c.provider)
        )
        if claimed and row and row["kind"] is None:
            conn.execute(
                update(ACCOUNT)
                .where(ACCOUNT.c.id == identity)
                .values(
                    kind=None,
                    enabled=False,
                    revision=ACCOUNT.c.revision + 1,
                )
            )


def binding(row) -> Binding:
    return Binding(
        table=DRAFT.name,
        row_id=row["id"],
        owner_id=row["owner_id"],
        credential_version=row["credential_version"],
        key_id=row["encryption_key_id"],
    )


def create_draft(
    conn: Connection,
    owner: str,
    form: AccountForm,
    credential: str | None,
    *,
    account_id: str | None = None,
    purpose: str = "save",
    identity: str | None = None,
    now: datetime | None = None,
    automatic: bool = False,
) -> dict[str, Any]:
    _owner(conn, owner)
    values = form.normalized()
    if form.kind == "claude_login" and (purpose == "save" or credential is not None):
        raise AccountError("form_invalid")
    if credential is not None:
        if credential.startswith("sk-ant-oat01-"):
            raise AccountError("key_invalid")
        if not credential or len(credential) > 8192 or any(not 33 <= ord(c) <= 126 for c in credential):
            raise AccountError("key_invalid")
        if credential in str(values):
            raise AccountError("form_invalid")
    elif account_id is None or purpose == "save":
        raise AccountError("key_invalid")
    version = "1"
    account = None
    if account_id is not None:
        account = _row(conn, ACCOUNT, account_id)
        if account["status"] != "active" or account["provider"] != values["provider"]:
            raise AccountError("not_found")
        version = str(int(account["credential_version"] or "0") + (purpose == "save"))
        if purpose != "save" and any(
            values[k] != account[k] for k in ("provider", "kind", "custom_origin", "api_path", "auth_style")
        ):
            raise AccountError("credential_changed")
    if purpose not in ("save", "check", "models") or (purpose != "save" and account_id is None):
        raise AccountError("form_invalid")
    if purpose in ("check", "models") and account is not None and not automatic:
        busy = conn.scalar(
            select(DRAFT.c.id)
            .where(
                DRAFT.c.account_id == account_id,
                DRAFT.c.purpose.in_(("check", "models")),
                DRAFT.c.state.in_(("pending", "checking")),
                DRAFT.c.expires_at > _now(conn, now),
            )
            .limit(1)
        )
        if busy is not None:
            raise AccountError("account_busy")
    key = conn.execute(select(t.runtime_box_key)).mappings().one_or_none()
    if key is None:
        raise AccountError("box_unavailable")
    identity = identity or uuid4().hex
    bind = Binding(
        table=DRAFT.name, row_id=identity, owner_id=owner, credential_version=version, key_id=key["key_id"]
    )
    fingerprint_data = {"form": values, "credential_version": version}
    if purpose == "models" and account is not None:
        fingerprint_data["account_revision"] = account["revision"]
    fingerprint = hashlib.sha256(canonical_json(fingerprint_data)).hexdigest()
    instant = _now(conn, now)
    conn.execute(
        insert(DRAFT).values(
            id=identity,
            owner_id=owner,
            account_id=account_id,
            purpose=purpose,
            fingerprint=fingerprint,
            credential_version=version,
            form=values,
            credential_ciphertext=seal(key["public_key"], bind, credential.encode())
            if credential is not None
            else None,
            encryption_key_id=key["key_id"] if credential is not None else None,
            created_at=instant,
            expires_at=instant + timedelta(minutes=10),
        )
    )
    return read_draft(conn, owner, identity)


def read_draft(conn: Connection, owner: str, identity: str) -> dict[str, Any]:
    _owner(conn, owner)
    columns = tuple(
        c
        for c in DRAFT.c
        if c.name not in ("credential_ciphertext", "encryption_key_id", "worker_id", "lease_expires_at")
    )
    row = (
        conn.execute(select(*columns).where(DRAFT.c.id == identity, DRAFT.c.owner_id == owner))
        .mappings()
        .one_or_none()
    )
    if row is None:
        raise AccountError("not_found")
    return dict(row)


def _end_draft(conn: Connection, row, state: str) -> None:
    conn.execute(
        update(DRAFT)
        .where(DRAFT.c.id == row["id"])
        .values(
            state=state,
            revision=row["revision"] + 1,
            credential_ciphertext=None,
            encryption_key_id=None,
            worker_id=None,
            lease_expires_at=None,
        )
    )


def cancel_draft(conn: Connection, owner: str, identity: str, revision: int) -> None:
    _owner(conn, owner)
    row = _row(conn, DRAFT, identity)
    if row["owner_id"] != owner:
        raise AccountError("not_found")
    _revision(row, revision)
    if row["state"] not in ("pending", "checking", "checked"):
        raise AccountError("draft_closed")
    _end_draft(conn, row, "cancelled")


def expire_drafts(conn: Connection, *, now: datetime | None = None) -> int:
    rows = (
        conn.execute(
            select(DRAFT)
            .where(DRAFT.c.state.in_(("pending", "checking", "checked")))
            .order_by(DRAFT.c.id)
            .with_for_update(skip_locked=True)
        )
        .mappings()
        .all()
    )
    instant, count = _now(conn, now), 0
    for row in rows:
        if row["expires_at"] <= instant:
            _end_draft(conn, row, "expired")
            count += 1
    return count


def claim_draft(conn: Connection, identity: str, worker: str, *, now: datetime | None = None):
    row = _row(conn, DRAFT, identity)
    instant = _now(conn, now)
    if row["state"] not in ("pending", "checking"):
        return None
    if row["expires_at"] <= instant:
        _end_draft(conn, row, "expired")
        return None
    if row["state"] == "checking" and row["lease_expires_at"] and row["lease_expires_at"] > instant:
        return None
    result = dict(row) | {
        "state": "checking",
        "revision": row["revision"] + 1,
        "worker_id": worker,
        "lease_expires_at": min(row["expires_at"], instant + timedelta(minutes=2)),
    }
    conn.execute(
        update(DRAFT)
        .where(DRAFT.c.id == identity)
        .values(**{k: result[k] for k in ("state", "revision", "worker_id", "lease_expires_at")})
    )
    return result


def finish_check(
    conn: Connection, claim, worker: str, code: str, result: dict[str, Any], *, now: datetime | None = None
) -> bool:
    account = None
    if claim["purpose"] in ("check", "models"):
        account = (
            conn.execute(select(ACCOUNT).where(ACCOUNT.c.id == claim["account_id"]).with_for_update())
            .mappings()
            .one_or_none()
        )
    row = _row(conn, DRAFT, claim["id"])
    instant = _now(conn, now)
    if (
        row["state"] != "checking"
        or row["worker_id"] != worker
        or row["revision"] != claim["revision"]
        or row["lease_expires_at"] <= instant
    ):
        return False
    if row["expires_at"] <= instant:
        _end_draft(conn, row, "expired")
        return False
    valid = (
        account is not None
        and account["status"] == "active"
        and account["credential_version"] == row["credential_version"]
    )
    if row["purpose"] == "models":
        fingerprint = hashlib.sha256(
            canonical_json(
                {
                    "form": row["form"],
                    "credential_version": row["credential_version"],
                    "account_revision": account["revision"] if account else None,
                }
            )
        ).hexdigest()
        valid = valid and fingerprint == row["fingerprint"]
        if not valid:
            code = "account_changed"
            result["lines"][-1:] = [code]
    if row["purpose"] == "models" and claim["result"] is not None and valid:
        target = claim["result"]["models"][0]["model"]
        if not any(model["model"] == target for model in result["models"]):
            result["models"].append({"model": target, "status": "not_checked"})
    all_models = [dict(model, checked_at=instant.isoformat()) for model in result["models"]]
    visible_models = all_models
    if row["purpose"] == "models" and claim["result"] is None:
        visible_models = []
        size = 0
        for model in all_models:
            size += len(canonical_json(model)) + 2
            if size > 58000:
                break
            visible_models.append(model)
    result = {"lines": result["lines"], "models": visible_models}
    values = dict(
        state="checked" if code == "ok" else "failed",
        revision=row["revision"] + 1,
        checked_revision=row["revision"] + 1,
        checked_fingerprint=row["fingerprint"],
        result_code=code,
        result=result,
        worker_id=None,
        lease_expires_at=None,
    )
    if code != "ok" or row["purpose"] != "save":
        values.update(credential_ciphertext=None, encryption_key_id=None)
    if row["purpose"] in ("check", "models"):
        if valid:
            _store_models(conn, row["account_id"], all_models)
            if row["purpose"] == "models" and claim["result"] is not None and code == "ok":
                target = claim["result"]["models"][0]["model"]
                if any(
                    item["model"] == target and item["status"] == "available" for item in result["models"]
                ):
                    conn.execute(
                        update(t.runtime_account_model)
                        .where(
                            t.runtime_account_model.c.account_id == row["account_id"],
                            t.runtime_account_model.c.model == target,
                        )
                        .values(allowed=True)
                    )
                    conn.execute(
                        update(ACCOUNT)
                        .where(ACCOUNT.c.id == row["account_id"])
                        .values(revision=ACCOUNT.c.revision + 1)
                    )
            if account is not None and account["kind"] == "claude_login" and code == "key":
                conn.execute(
                    update(ACCOUNT)
                    .where(ACCOUNT.c.id == account["id"])
                    .values(
                        needs_signin_at=instant,
                        needs_signin_code="auth",
                        epoch=ACCOUNT.c.epoch + 1,
                        revision=ACCOUNT.c.revision + 1,
                    )
                )
    conn.execute(update(DRAFT).where(DRAFT.c.id == row["id"]).values(**values))
    return True


def save_draft(
    conn: Connection,
    owner: str,
    identity: str,
    revision: int,
    fingerprint: str,
    *,
    now: datetime | None = None,
) -> str:
    _owner(conn, owner)
    # Khóa account trước draft để hai bản nháp thay cùng key không chen nhau.
    target = conn.scalar(select(DRAFT.c.account_id).where(DRAFT.c.id == identity, DRAFT.c.owner_id == owner))
    if target is not None and not account_lock(conn, target):
        raise AccountError("account_busy")
    account = _row(conn, ACCOUNT, target) if target is not None else None
    row = _row(conn, DRAFT, identity)
    instant = _now(conn, now)
    if row["owner_id"] != owner:
        raise AccountError("not_found")
    _revision(row, revision)
    if (
        row["state"] != "checked"
        or row["purpose"] != "save"
        or row["result_code"] != "ok"
        or row["checked_revision"] != revision
        or row["checked_fingerprint"] != fingerprint
        or row["fingerprint"] != fingerprint
        or row["expires_at"] <= instant
    ):
        raise AccountError("check_invalid")
    if account is not None:
        if account["status"] != "active" or row["credential_version"] != str(
            int(account["credential_version"] or "0") + 1
        ):
            raise AccountError("credential_changed")
        if conn.scalar(
            select(INTENT.c.id).where(
                INTENT.c.target_account_id == account["id"], INTENT.c.state.in_(("intended", "file_written"))
            )
        ):
            raise AccountError("account_busy")
    intent, target = uuid4().hex, row["account_id"] or uuid4().hex
    conn.execute(
        insert(INTENT).values(
            id=intent,
            draft_id=identity,
            owner_id=owner,
            draft_revision=revision,
            draft_fingerprint=fingerprint,
            credential_version=row["credential_version"],
            target_account_id=target,
        )
    )
    conn.execute(
        update(DRAFT)
        .where(DRAFT.c.id == identity)
        .values(state="saving", revision=revision + 1, consumed_at=instant)
    )
    return intent


@contextmanager
def _account_guard(engine: Engine, identity: str):
    # Khóa phiên giữ qua I/O, không giữ giao dịch hay khóa hàng.
    with engine.connect() as conn:
        acquired = conn.scalar(select(func.pg_try_advisory_lock(func.hashtextextended(identity, 0))))
        conn.commit()
        if not acquired:
            raise AccountError("account_busy")
        try:
            yield
        finally:
            conn.execute(select(func.pg_advisory_unlock(func.hashtextextended(identity, 0))))
            conn.commit()


def _folder(data_dir: Path, identity: str, *, create: bool) -> int:
    from aegisflow.admin.runtime import _account_dir

    return _account_dir(data_dir, identity, create=create)


def _run_alive(engine: Engine, data_dir: Path, run_id: str) -> bool:
    from aegisflow.orchestration.worker import _install_id
    from aegisflow.runtime.docker import Docker
    from aegisflow.runtime.login import run_alive

    return run_alive(engine, Docker(_install_id(data_dir)), run_id)


@contextmanager
def _login_guard(directory: int, needed: bool, *, alive: Callable[[str], bool] | None = None):
    lock = None
    try:
        if needed:
            lock = os.open("login.lock", os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW, 0o600, dir_fd=directory)
            try:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                raise AccountError("account_busy") from None
            try:
                runs = os.open("login.runs", os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=directory)
            except FileNotFoundError:
                runs = None
            if runs is not None:
                try:
                    for name in os.listdir(runs):
                        if alive is None or alive(name):
                            raise AccountError("account_busy")
                        os.unlink(name, dir_fd=runs)
                finally:
                    os.close(runs)
        yield
    finally:
        if lock is not None:
            os.close(lock)


def _write_credential(
    directory: int, name: str, secret: bytes, temporary: str, checkpoint: Callable[[str], None]
) -> None:
    fd = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600, dir_fd=directory)
    with os.fdopen(fd, "wb") as file:
        checkpoint("temporary")
        file.write(secret)
        file.flush()
        os.fsync(file.fileno())
        checkpoint("fsync")
    os.replace(temporary, name, src_dir_fd=directory, dst_dir_fd=directory)
    checkpoint("rename")
    if name == "login/auth.json":
        target = os.open("login", os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=directory)
        try:
            os.fsync(target)
        finally:
            os.close(target)
    os.fsync(directory)
    checkpoint("directory")


def _busy(conn: Connection, identity: str) -> bool:
    # Claim dùng cùng khóa hàng: quyết định bận luôn đọc sau khi khóa.
    conn.execute(select(ACCOUNT.c.id).where(ACCOUNT.c.id == identity).with_for_update())
    busy = occupied_accounts().subquery()
    return bool(conn.scalar(select(busy.c.account_id).where(busy.c.account_id == identity).exists().select()))


def revoke_row(conn: Connection, identity: str, revision: int | None, actor_id: str | None = None) -> None:
    if not account_lock(conn, identity):
        raise AccountError("account_busy")
    row = _row(conn, ACCOUNT, identity)
    if revision is not None:
        _revision(row, revision)
    if _busy(conn, identity):
        raise AccountError("account_busy")
    conn.execute(
        update(ACCOUNT)
        .where(ACCOUNT.c.id == identity)
        .values(
            status="revoked",
            enabled=False,
            revoked_at=func.now(),
            epoch=row["epoch"] + 1,
            revision=row["revision"] + 1,
        )
    )
    conn.execute(
        insert(t.audit_log).values(actor_id=actor_id, action="account.revoke", detail={"account": identity})
    )


def sweep_revoked(engine: Engine, data_dir: Path) -> int:
    check_credentials(engine, data_dir)
    with engine.connect() as conn:
        orphaned = (
            select(INTENT.c.target_account_id)
            .join(DRAFT, INTENT.c.draft_id == DRAFT.c.id)
            .where(
                INTENT.c.state == "failed",
                INTENT.c.result_code == "signin_required",
                DRAFT.c.form["kind"].astext == "setup_token",
            )
        )
        identities = tuple(
            conn.scalars(select(ACCOUNT.c.id).where(ACCOUNT.c.status == "revoked").union(orphaned))
        )
    cleaned = 0
    for identity in identities:
        try:
            folder = _folder(data_dir, identity, create=False)
        except FileNotFoundError:
            continue
        try:
            names = os.listdir(folder)
            if not any(
                n in ("token", "auth.json", "login.run", "login.runs", "login", ".signin-old", ".signin-new")
                or n.startswith((".login-", ".save-"))
                for n in names
            ):
                continue
        finally:
            os.close(folder)
        try:
            with _account_guard(engine, identity):
                try:
                    folder = _folder(data_dir, identity, create=False)
                except FileNotFoundError:
                    continue
                try:
                    with _login_guard(folder, True, alive=lambda run: _run_alive(engine, data_dir, run)):
                        from aegisflow.runtime.login import remove_entry

                        removed = False
                        for name in ("login", "login.runs", ".signin-old", ".signin-new"):
                            path = data_dir / "runtime/accounts" / identity / name
                            removed |= os.path.lexists(path)
                            remove_entry(path)
                        for name in (
                            "token",
                            "auth.json",
                            "login.run",
                            *tuple(n for n in os.listdir(folder) if n.startswith((".login-", ".save-"))),
                        ):
                            try:
                                os.unlink(name, dir_fd=folder)
                                removed = True
                            except FileNotFoundError:
                                pass
                        os.fsync(folder)
                        cleaned += int(removed)
                finally:
                    os.close(folder)
        except AccountError as error:
            if error.code != "account_busy":
                raise
    return cleaned


def remove_account(engine: Engine, data_dir: Path, identity: str, revision: int | None = None) -> None:
    try:
        folder = _folder(data_dir, identity, create=False)
    except FileNotFoundError:
        folder = None
    try:
        if folder is None:
            with engine.begin() as conn:
                revoke_row(conn, identity, revision)
        else:
            with _login_guard(folder, True, alive=lambda run: _run_alive(engine, data_dir, run)):
                with engine.begin() as conn:
                    revoke_row(conn, identity, revision)
    finally:
        if folder is not None:
            os.close(folder)
    sweep_revoked(engine, data_dir)


def _store_models(conn: Connection, identity: str, models) -> None:
    if not models:
        return
    stmt = pg_insert(t.runtime_account_model).values(
        [
            dict(
                account_id=identity,
                model=model["model"],
                status=model["status"],
                allowed=model["status"] == "available",
                source="provider_list" if model["status"] == "not_checked" else "check",
                checked_at=datetime.fromisoformat(model["checked_at"]),
            )
            for model in models
        ]
    )
    conn.execute(
        stmt.on_conflict_do_update(
            index_elements=["account_id", "model"],
            set_={
                "status": stmt.excluded.status,
                "source": stmt.excluded.source,
                "checked_at": stmt.excluded.checked_at,
            },
            where=stmt.excluded.status != "not_checked",
        )
    )


def read_credential(engine: Engine, data_dir: Path, claim) -> bytes:
    with _account_guard(engine, claim["account_id"]):
        with engine.connect() as conn:
            if conn.scalar(
                select(INTENT.c.id)
                .where(
                    INTENT.c.target_account_id == claim["account_id"],
                    INTENT.c.state.in_(("intended", "file_written")),
                )
                .limit(1)
            ):
                raise AccountError("account_busy")
            row = (
                conn.execute(select(ACCOUNT).where(ACCOUNT.c.id == claim["account_id"]))
                .mappings()
                .one_or_none()
            )
            if (
                row is None
                or row["status"] != "active"
                or row["needs_signin_at"] is not None
                or row["credential_version"] != claim["credential_version"]
            ):
                raise AccountError("credential_changed")
        directory = _folder(data_dir, claim["account_id"], create=False)
        try:
            fd = os.open("token", os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=directory)
            with os.fdopen(fd, "rb") as file:
                info = os.fstat(file.fileno())
                if (
                    not stat.S_ISREG(info.st_mode)
                    or info.st_mode & 0o777 != 0o600
                    or info.st_uid != os.getuid()
                    or not 0 < info.st_size <= 8192
                ):
                    raise AccountError("credential_changed")
                return file.read(8193)
        finally:
            os.close(directory)


def _confirm(conn: Connection, intent, draft) -> None:
    identity = intent["target_account_id"]
    existing = (
        conn.execute(select(ACCOUNT).where(ACCOUNT.c.id == identity).with_for_update())
        .mappings()
        .one_or_none()
    )
    values = {k: v for k, v in draft["form"].items() if k != "models"}
    values["credential_version"] = draft["credential_version"]
    if existing is None:
        values["position"] = next_position(conn, values["provider"])
        conn.execute(insert(ACCOUNT).values(id=identity, status="active", **values))
    else:
        values["enabled"] = existing["enabled"]
        conn.execute(
            update(ACCOUNT)
            .where(ACCOUNT.c.id == identity)
            .values(
                **values,
                epoch=existing["epoch"] + 1,
                revision=existing["revision"] + 1,
                needs_signin_at=None,
                needs_signin_code=None,
                quota_exhausted_at=None,
                quota_reset_at=None,
                next_try_at=None,
                rate_limited_until=None,
                probe_project_id=None,
                probe_attempt_id=None,
                probe_lease_expires_at=None,
            )
        )
    _store_models(conn, identity, draft["result"]["models"])
    conn.execute(
        update(INTENT)
        .where(INTENT.c.id == intent["id"])
        .values(state="confirmed", account_id=identity, completed_at=func.now(), result_code="ok")
    )
    _end_draft(conn, draft, "saved")
    conn.execute(insert(t.audit_log).values(action="account.save", detail={"account": identity}))


def process_save(
    engine: Engine,
    data_dir: Path,
    box: WorkerBox,
    identity: str,
    *,
    checkpoint: Callable[[str], None] = lambda _: None,
) -> bool:
    with engine.connect() as conn:
        initial = conn.execute(select(INTENT).where(INTENT.c.id == identity)).mappings().one_or_none()
    if initial is None or initial["state"] in ("confirmed", "failed"):
        return False
    with _account_guard(engine, initial["target_account_id"]):
        with engine.begin() as conn:
            conn.execute(
                select(ACCOUNT.c.id).where(ACCOUNT.c.id == initial["target_account_id"]).with_for_update()
            )
            intent = dict(_row(conn, INTENT, identity))
            if intent["state"] in ("confirmed", "failed"):
                return False
            draft = dict(_row(conn, DRAFT, intent["draft_id"]))
            account = (
                conn.execute(select(ACCOUNT).where(ACCOUNT.c.id == intent["target_account_id"]))
                .mappings()
                .one_or_none()
            )
            invalid = draft["account_id"] is not None and (
                account is None
                or account["status"] != "active"
                or draft["credential_version"] != str(int(account["credential_version"] or "0") + 1)
            )
            if _busy(conn, intent["target_account_id"]):
                raise AccountError("account_busy")
        if invalid:
            _undo_save(engine, data_dir, intent, draft)
            return False
        try:
            secret = box.open(binding(draft), draft["credential_ciphertext"])
        except BoxError:
            _undo_save(engine, data_dir, intent, draft)
            return False
        folder = _folder(data_dir, intent["target_account_id"], create=True)
        temporary = ".save-" + identity
        try:
            with _login_guard(
                folder, draft["account_id"] is not None, alive=lambda run: _run_alive(engine, data_dir, run)
            ):
                # Tên tạm gắn intent; chỉ dọn chính file của intent này.
                try:
                    os.unlink(temporary, dir_fd=folder)
                except FileNotFoundError:
                    pass
                _write_credential(folder, "token", secret, temporary, checkpoint)
                with engine.begin() as conn:
                    conn.execute(update(INTENT).where(INTENT.c.id == identity).values(state="file_written"))
                checkpoint("file_written")
                with engine.begin() as conn:
                    intent = _row(conn, INTENT, identity)
                    draft = _row(conn, DRAFT, intent["draft_id"])
                    _confirm(conn, intent, draft)
                checkpoint("confirmed")
        finally:
            os.close(folder)
    return True


def _undo_save(engine: Engine, data_dir: Path, intent, draft, *, code: str = "box_invalid") -> None:
    try:
        folder = _folder(data_dir, intent["target_account_id"], create=False)
    except FileNotFoundError:
        folder = None
    if folder is not None:
        try:
            for name in (".save-" + intent["id"],) + (
                () if draft["account_id"] and code != "box_reset" else ("token",)
            ):
                try:
                    os.unlink(name, dir_fd=folder)
                except FileNotFoundError:
                    pass
            os.fsync(folder)
        finally:
            os.close(folder)
        if draft["account_id"] is None:
            (data_dir / "runtime/accounts" / intent["target_account_id"]).rmdir()
    with engine.begin() as conn:
        current = _row(conn, DRAFT, draft["id"])
        conn.execute(
            update(INTENT)
            .where(INTENT.c.id == intent["id"])
            .values(state="failed", completed_at=func.now(), result_code=code)
        )
        _end_draft(conn, current, "failed")
        conn.execute(update(DRAFT).where(DRAFT.c.id == draft["id"]).values(result_code=code))
        if code == "box_reset" and draft["account_id"] is not None:
            conn.execute(
                update(ACCOUNT)
                .where(ACCOUNT.c.id == draft["account_id"])
                .values(
                    needs_signin_at=func.clock_timestamp(),
                    needs_signin_code="credential_missing",
                    epoch=ACCOUNT.c.epoch + 1,
                    revision=ACCOUNT.c.revision + 1,
                )
            )


def reconcile_saves(engine: Engine, data_dir: Path, box: WorkerBox) -> int:
    with engine.connect() as conn:
        identities = tuple(
            conn.scalars(
                select(INTENT.c.id)
                .where(INTENT.c.state.in_(("intended", "file_written")))
                .order_by(INTENT.c.created_at, INTENT.c.id)
            )
        )
    count = 0
    for identity in identities:
        try:
            count += process_save(engine, data_dir, box, identity)
        except OSError as error:
            logging.getLogger(__name__).error("account_save %s", type(error).__name__)
        except AccountError as error:
            if error.code != "account_busy":
                raise
    return count


def next_position(conn: Connection, provider: str) -> int:
    conn.execute(select(func.pg_advisory_xact_lock(func.hashtextextended("account-order:" + provider, 0))))
    value = conn.scalar(
        select(func.coalesce(func.max(ACCOUNT.c.position) + 1, 0)).where(ACCOUNT.c.provider == provider)
    )
    assert value is not None
    return int(value)


def add_local_account(engine: Engine, data_dir: Path, provider: str, label: str, credential: str) -> str:
    kind = "api_key"
    values = AccountForm.model_validate({"provider": provider, "kind": kind, "label": label}).normalized()
    if (
        not credential
        or credential.startswith("sk-ant-oat01-")
        or len(credential) > 4096
        or any(not c.isprintable() or c.isspace() for c in credential)
    ):
        raise AccountError("key_invalid")
    values.pop("models")
    identity = uuid4().hex
    folder = _folder(data_dir, identity, create=True)
    try:
        _write_credential(folder, "token", credential.encode(), ".save-local", lambda _: None)
        with engine.begin() as conn:
            conn.execute(
                insert(ACCOUNT).values(
                    id=identity,
                    status="active",
                    credential_version="1",
                    position=next_position(conn, provider),
                    **values,
                )
            )
            conn.execute(insert(t.audit_log).values(action="account.add", detail={"account": identity}))
    except BaseException:
        for name in ("token", ".save-local"):
            try:
                os.unlink(name, dir_fd=folder)
            except FileNotFoundError:
                pass
        os.close(folder)
        (data_dir / "runtime/accounts" / identity).rmdir()
        raise
    else:
        os.close(folder)
    return identity


def _signin_journals(data_dir: Path) -> Path:
    from aegisflow.runtime.sealed_box import runtime_directory

    fd = runtime_directory(data_dir)
    try:
        try:
            os.mkdir("signin-store", 0o700, dir_fd=fd)
        except FileExistsError:
            pass
        child = os.open("signin-store", os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=fd)
        os.close(child)
    finally:
        os.close(fd)
    return data_dir / "runtime/signin-store"


def store_signin(
    engine: Engine,
    data_dir: Path,
    identity: str,
    raw: bytes | Path,
    *,
    provider: str,
    label: str,
    identity_key: str | None,
    confirm: Callable[[Connection], None] = lambda _: None,
    alive: Callable[[str], bool] | None = None,
    checkpoint: Callable[[str], None] = lambda _: None,
) -> str:
    """Ý định metadata bền trước I/O; phục hồi hoàn tất hoặc trả file cũ."""
    import json

    with _account_guard(engine, identity):
        with engine.connect() as conn:
            old = conn.execute(select(ACCOUNT).where(ACCOUNT.c.id == identity)).mappings().one_or_none()
            if old is not None and (old["status"] != "active" or _busy(conn, identity)):
                raise AccountError("account_busy")
        version = str(int(old["credential_version"] or "0") + 1) if old else "1"
        directory_login = isinstance(raw, Path)
        if provider == "anthropic" and not directory_login:
            raise AccountError("kind_invalid")
        kind = "claude_login" if directory_login else "chatgpt"
        name = "login" if directory_login else "login/auth.json"
        if directory_login:
            from aegisflow.runtime.login import claude_login_present

            if provider != "anthropic" or not claude_login_present(raw):
                raise AccountError("credential_changed")
            if old is not None and (old["kind"] != kind or old["provider"] != provider):
                raise AccountError("credential_changed")
            identity_key = None
        if old is not None and (old["provider"] != provider or old["kind"] not in (None, kind)):
            raise AccountError("credential_changed")
        values = AccountForm.model_validate({"provider": provider, "kind": kind, "label": label}).normalized()
        values.pop("models")
        journal = _signin_journals(data_dir) / (uuid4().hex + ".json")
        metadata = {"target": identity, "version": version, "name": name, "existing": old is not None}
        from aegisflow.runtime.login import _write

        _write(journal, json.dumps(metadata).encode())
        checkpoint("intent")
        directory = _folder(data_dir, identity, create=True)
        try:
            with _login_guard(
                directory, True, alive=alive or (lambda run: _run_alive(engine, data_dir, run))
            ):
                account = data_dir / "runtime/accounts" / identity
                if (account / "login.run").exists():
                    from aegisflow.runtime.login import LoginRejected, _recover_legacy

                    try:
                        _recover_legacy(
                            data_dir, account, kind, alive or (lambda run: _run_alive(engine, data_dir, run))
                        )
                    except LoginRejected as error:
                        raise AccountError(
                            "account_busy" if error.code == "login_busy" else "credential_changed"
                        ) from None
                if provider == "openai":
                    from aegisflow.runtime.login import migrate_codex_login

                    if old is not None:
                        migrate_codex_login(account)
                    else:
                        (account / "login").mkdir(mode=0o700, exist_ok=True)
                if old is not None and provider == "openai" and old["identity_key"] is None:
                    from aegisflow.runtime.login import LoginRejected, login_identity, read_login

                    try:
                        previous = login_identity(read_login(data_dir / "runtime/accounts" / identity / name))
                    except LoginRejected:  # đăng nhập cũ hỏng: không có gì để so
                        previous = None
                    if previous is not None and previous != identity_key:
                        raise AccountError("identity_mismatch")
                if directory_login:
                    account = data_dir / "runtime/accounts" / identity
                    if any(os.path.lexists(account / n) for n in ("token", "auth.json")):
                        raise AccountError("credential_changed")
                    marker = account / "login.run"
                    if marker.exists():
                        previous = marker.read_text(encoding="ascii")
                        if alive is None or alive(previous):
                            raise AccountError("account_busy")
                        marker.unlink()
                    if old is not None and os.path.lexists(account / "login/.credentials.json"):
                        os.mkdir(".signin-old", 0o700, dir_fd=directory)
                        os.link(
                            account / "login/.credentials.json",
                            account / ".signin-old/.credentials.json",
                            follow_symlinks=False,
                        )
                        backup_fd = os.open(
                            account / ".signin-old", os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
                        )
                        try:
                            os.fsync(backup_fd)
                        finally:
                            os.close(backup_fd)
                    os.fsync(directory)
                    checkpoint("backup")
                    os.mkdir(".signin-new", 0o700, dir_fd=directory)
                    checkpoint("temporary")
                    assert isinstance(raw, Path)
                    os.replace(raw / ".credentials.json", account / ".signin-new/.credentials.json")
                    staged = os.open(account / ".signin-new", os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
                    try:
                        os.fsync(staged)
                    finally:
                        os.close(staged)
                    checkpoint("fsync")
                    try:
                        os.mkdir("login", 0o700, dir_fd=directory)
                    except FileExistsError:
                        pass
                    target = os.open("login", os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=directory)
                    try:
                        os.replace(
                            account / ".signin-new/.credentials.json", ".credentials.json", dst_dir_fd=target
                        )
                        checkpoint("rename")
                        os.fsync(target)
                    finally:
                        os.close(target)
                    os.fsync(directory)
                    checkpoint("directory")
                else:
                    if old is not None:
                        os.link(
                            name,
                            ".signin-old",
                            src_dir_fd=directory,
                            dst_dir_fd=directory,
                            follow_symlinks=False,
                        )
                        os.fsync(directory)
                    checkpoint("backup")
                    assert isinstance(raw, bytes)
                    _write_credential(directory, name, raw, ".signin-new", checkpoint)
                with engine.begin() as conn:
                    current = (
                        conn.execute(select(ACCOUNT).where(ACCOUNT.c.id == identity).with_for_update())
                        .mappings()
                        .one_or_none()
                    )
                    if current is not None and (
                        current["status"] != "active"
                        or old is None
                        or current["credential_version"] != old["credential_version"]
                        or _busy(conn, identity)
                    ):
                        raise AccountError("account_busy")
                    changes = {
                        "credential_version": version,
                        "identity_key": identity_key,
                        "enabled": current["enabled"]
                        if current is not None
                        else provider != "openai" or identity_key is not None,
                        "needs_signin_at": None,
                        "needs_signin_code": None,
                    }
                    if current is None:
                        conn.execute(
                            insert(ACCOUNT).values(
                                id=identity,
                                status="active",
                                position=next_position(conn, provider),
                                **values,
                                **changes,
                            )
                        )
                    else:
                        conn.execute(
                            update(ACCOUNT)
                            .where(ACCOUNT.c.id == identity)
                            .values(**changes, epoch=current["epoch"] + 1, revision=current["revision"] + 1)
                        )
                    confirm(conn)
                    conn.execute(
                        insert(t.audit_log).values(action="account.signin", detail={"account": identity})
                    )
                checkpoint("confirmed")
                _reconcile_signin_file(engine, data_dir, journal, directory)
        finally:
            os.close(directory)
    return identity


def _reconcile_signin_file(engine: Engine, data_dir: Path, journal: Path, directory: int) -> bool:
    import json

    metadata = json.loads(journal.read_bytes())
    with engine.connect() as conn:
        row = conn.execute(
            select(ACCOUNT.c.credential_version, ACCOUNT.c.status).where(ACCOUNT.c.id == metadata["target"])
        ).one_or_none()
    revoked = row is not None and row.status == "revoked"
    confirmed = row is not None and row.credential_version == metadata["version"] and not revoked
    if metadata["name"] == "login":
        from aegisflow.runtime.login import remove_entry

        account = data_dir / "runtime/accounts" / metadata["target"]
        backup = account / ".signin-old/.credentials.json"
        if revoked:
            remove_entry(account / "login")
        elif not confirmed:
            if metadata["existing"]:
                if os.path.lexists(backup):
                    os.replace(backup, account / "login/.credentials.json")
            else:
                remove_entry(account / "login")
        for name in (".signin-old", ".signin-new"):
            remove_entry(account / name)
        if confirmed:
            for name in (".oauth_refresh.lock", ".oauth_refresh.lock.owner"):
                remove_entry(account / "login" / name)
        if (account / "login").exists():
            target = os.open(account / "login", os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
            try:
                os.fsync(target)
            finally:
                os.close(target)
    elif not confirmed:
        if metadata["existing"]:
            try:
                os.replace(".signin-old", metadata["name"], src_dir_fd=directory, dst_dir_fd=directory)
            except FileNotFoundError:
                pass
        else:
            try:
                os.unlink(metadata["name"], dir_fd=directory)
            except FileNotFoundError:
                pass
    if (
        metadata["name"] == "login/auth.json"
        and (data_dir / "runtime/accounts" / metadata["target"] / "login").exists()
    ):
        from aegisflow.runtime.login import _sync_directory

        _sync_directory(data_dir / "runtime/accounts" / metadata["target"] / "login")
    for name in (".signin-old", ".signin-new"):
        try:
            os.unlink(name, dir_fd=directory)
        except FileNotFoundError:
            pass
    os.fsync(directory)
    if not confirmed and not metadata["existing"]:
        try:
            os.unlink("login.lock", dir_fd=directory)
        except FileNotFoundError:
            pass
        account = data_dir / "runtime/accounts" / metadata["target"]
        if metadata["name"] == "login/auth.json":
            (account / "login").rmdir()
        account.rmdir()
    journal.unlink()
    fd = os.open(journal.parent, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)
    return confirmed


def reconcile_signins(engine: Engine, data_dir: Path) -> None:
    import json

    with _account_guard(engine, "signin-store"):
        journals = _signin_journals(data_dir)
        for temporary in journals.glob(".login-*"):
            temporary.unlink()
        for journal in sorted(journals.glob("*.json")):
            metadata = json.loads(journal.read_bytes())
            identity = metadata["target"]
            with _account_guard(engine, identity):
                try:
                    directory = _folder(data_dir, identity, create=False)
                except FileNotFoundError:
                    journal.unlink()
                    continue
                try:
                    with _login_guard(directory, True, alive=lambda run: _run_alive(engine, data_dir, run)):
                        _reconcile_signin_file(engine, data_dir, journal, directory)
                finally:
                    os.close(directory)


_GONE = (errno.ENOENT, errno.ENOTDIR, errno.ELOOP, errno.EACCES, errno.EPERM)
_CHECKED: WeakKeyDictionary[Engine, dict[Path, float]] = WeakKeyDictionary()


def invalidate_restored_accounts(conn: Connection) -> None:
    """Chỉ bỏ chặn xóa intent trong giao dịch khôi phục của quản trị."""
    conn.execute(
        text("ALTER TABLE runtime_account_save_intent DISABLE TRIGGER runtime_account_save_intent_kept")
    )
    conn.execute(delete(t.runtime_signin_session))
    conn.execute(delete(INTENT))
    conn.execute(delete(DRAFT))
    conn.execute(delete(t.runtime_box_key))
    conn.execute(
        text("ALTER TABLE runtime_account_save_intent ENABLE TRIGGER runtime_account_save_intent_kept")
    )
    conn.execute(
        update(ACCOUNT)
        .where(ACCOUNT.c.status != "revoked")
        .values(
            needs_signin_at=func.clock_timestamp(),
            needs_signin_code="restored",
            epoch=ACCOUNT.c.epoch + 1,
            revision=ACCOUNT.c.revision + 1,
        )
    )


def _credential_present(data_dir: Path, row, *, alive: Callable[[str], bool] | None = None) -> bool:
    if len(row["id"]) != 32 or any(c not in "0123456789abcdef" for c in row["id"]):
        return False
    directory = _folder(data_dir, row["id"], create=False)
    try:
        with _login_guard(directory, True, alive=alive):
            info = os.fstat(directory)
            if info.st_mode & 0o7777 != 0o700 or info.st_uid != os.getuid():
                return False
            if row["kind"] == "claude_login":
                from aegisflow.runtime.cli_adapter import credential_for
                from aegisflow.runtime.login import LoginRejected

                try:
                    return (
                        credential_for(data_dir / "runtime/accounts" / row["id"], "claude", row["kind"])
                        == "claude_login"
                    )
                except LoginRejected:
                    return False
            # Hàng Codex cũ chưa có kind: một trong hai file là đủ.
            names = {
                "chatgpt": ("login/auth.json", "auth.json"),
                None: ("login/auth.json", "auth.json", "token"),
            }.get(row["kind"], ("token",))
            for name in names:
                try:
                    info = os.stat(name, dir_fd=directory, follow_symlinks=False)
                except FileNotFoundError:
                    continue
                return (
                    stat.S_ISREG(info.st_mode)
                    and info.st_mode & 0o7777 == 0o600
                    and info.st_uid == os.getuid()
                    and info.st_size > 0
                )
            return False
    finally:
        os.close(directory)


def check_credentials(engine: Engine, data_dir: Path) -> None:
    """Kiểm metadata tối đa mỗi phút, không sửa file hay giữ khóa hàng qua I/O."""
    checked = _CHECKED.setdefault(engine, {})
    instant = time.monotonic()
    previous = checked.get(data_dir)
    if previous is not None and instant - previous < 60:
        return
    checked[data_dir] = instant
    occupied = occupied_accounts().subquery()
    busy = select(occupied.c.account_id).where(occupied.c.account_id == ACCOUNT.c.id).exists()
    changing = (
        select(INTENT.c.id)
        .where(
            INTENT.c.target_account_id == ACCOUNT.c.id,
            INTENT.c.state.in_(("intended", "file_written")),
        )
        .exists()
    )
    with engine.connect() as conn:
        rows = tuple(
            conn.execute(
                select(ACCOUNT).where(
                    ACCOUNT.c.status == "active",
                    ACCOUNT.c.needs_signin_at.is_(None),
                    ~busy,
                    ~changing,
                )
            ).mappings()
        )
    for row in rows:
        try:
            with _account_guard(engine, row["id"]):
                try:
                    present = _credential_present(
                        data_dir, row, alive=lambda run: _run_alive(engine, data_dir, run)
                    )
                except OSError as error:
                    # Lỗi tạm của máy (hết file mở, lỗi đọc) không chứng minh credential đã mất.
                    if error.errno not in _GONE:
                        logging.getLogger("aegisflow.runtime").warning(
                            "credential_scan_skipped %s", type(error).__name__
                        )
                        continue
                    present = False
                if present:
                    continue
                with engine.begin() as conn:
                    if _busy(conn, row["id"]):
                        continue
                    conn.execute(
                        update(ACCOUNT)
                        .where(
                            ACCOUNT.c.id == row["id"],
                            ACCOUNT.c.epoch == row["epoch"],
                            ACCOUNT.c.status == "active",
                            ACCOUNT.c.needs_signin_at.is_(None),
                            ~busy,
                            ~changing,
                        )
                        .values(
                            needs_signin_at=func.clock_timestamp(),
                            needs_signin_code="credential_missing",
                            epoch=ACCOUNT.c.epoch + 1,
                            revision=ACCOUNT.c.revision + 1,
                        )
                    )
        except AccountError as error:
            if error.code != "account_busy":
                raise


def reset_box(engine: Engine, data_dir: Path) -> None:
    """Kết thúc hộp nhận cũ trước khi công bố khóa máy này."""
    import shutil

    from aegisflow.runtime.sealed_box import _private_key

    reconcile_signins(engine, data_dir)
    private = _private_key(data_dir)
    public = private.public_key().public_bytes_raw()
    with ExitStack() as guards:
        guards.enter_context(_account_guard(engine, "signin-store"))
        with engine.connect() as conn:
            intents = tuple(
                conn.execute(
                    select(INTENT).where(
                        INTENT.c.state.in_(("intended", "file_written")),
                    )
                ).mappings()
            )
            sessions = tuple(
                conn.execute(
                    select(t.runtime_signin_session).where(
                        t.runtime_signin_session.c.state.in_(("starting", "waiting", "checking")),
                    )
                ).mappings()
            )
        for identity in sorted({r["target_account_id"] for r in intents}):
            guards.enter_context(_account_guard(engine, identity))
            with engine.connect() as conn:
                if _busy(conn, identity):
                    raise AccountError("account_busy")
        for session in sessions:
            guards.enter_context(_account_guard(engine, "signin:" + session["id"]))
        # Dọn I/O trước giao dịch, lặp lại an toàn nếu quản trị bị ngắt.
        for intent in intents:
            with engine.connect() as conn:
                draft = conn.execute(select(DRAFT).where(DRAFT.c.id == intent["draft_id"])).mappings().one()
            _undo_save(engine, data_dir, intent, draft, code="box_reset")
        for session in sessions:
            folder = data_dir / "runtime/signin" / session["id"]
            if folder.exists():
                shutil.rmtree(folder)
        with engine.begin() as conn:
            for session in sessions:
                conn.execute(
                    update(t.runtime_signin_session)
                    .where(
                        t.runtime_signin_session.c.id == session["id"],
                    )
                    .values(
                        state="failed",
                        revision=session["revision"] + 1,
                        result_code="box_reset",
                        device_code=None,
                        pasted_code_ciphertext=None,
                        encryption_key_id=None,
                        worker_id=None,
                        lease_expires_at=None,
                    )
                )
            drafts = tuple(
                conn.execute(
                    select(DRAFT).where(
                        DRAFT.c.state.in_(("pending", "checking", "checked", "saving")),
                    )
                ).mappings()
            )
            for draft in drafts:
                conn.execute(update(DRAFT).where(DRAFT.c.id == draft["id"]).values(result_code="box_reset"))
                _end_draft(conn, draft, "failed")
            conn.execute(delete(t.runtime_box_key))
            conn.execute(
                insert(t.runtime_box_key).values(
                    key_id=hashlib.sha256(public).hexdigest(),
                    public_key=public,
                )
            )
            conn.execute(insert(t.audit_log).values(action="account.reset_box", detail={"code": "box_reset"}))
