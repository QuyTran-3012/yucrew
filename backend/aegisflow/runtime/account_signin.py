"""Lệnh đăng nhập và lease; không đưa output CLI ra ngoài worker."""

import os
import shutil
from collections.abc import Callable
from datetime import datetime, timedelta
from pathlib import Path
from uuid import uuid4

from sqlalchemy import Connection, Engine, insert, select, update

from aegisflow.db import tables as t
from aegisflow.runtime import accounts as a
from aegisflow.runtime.login import login_identity, remove_entry
from aegisflow.runtime.sealed_box import Binding, WorkerBox, seal

SESSION = t.runtime_signin_session
OPEN = ("starting", "waiting", "checking")


def claude_paste_enabled() -> bool:
    return os.environ.get("YUCREW_CLAUDE_PASTE", "on") == "on"


def _owned(conn, owner, identity, revision=None):
    a._owner(conn, owner)
    row = a._row(conn, SESSION, identity)
    if row["owner_id"] != owner:
        raise a.AccountError("not_found")
    if revision is not None:
        a._revision(row, revision)
    return row


def _change(conn, row, **values):
    conn.execute(
        update(SESSION).where(SESSION.c.id == row["id"]).values(revision=row["revision"] + 1, **values)
    )


def _end(conn, row, state, code):
    _change(
        conn,
        row,
        state=state,
        result_code=code,
        checked_link=None,
        device_code=None,
        pasted_code_ciphertext=None,
        encryption_key_id=None,
        worker_id=None,
        lease_expires_at=None,
    )


def create_session(
    conn: Connection,
    owner: str,
    cli: str,
    label: str,
    *,
    account_id: str | None = None,
    method: str | None = None,
    identity: str | None = None,
    now: datetime | None = None,
):
    a._owner(conn, owner)
    provider = a._provider(cli)
    method = method or ("browser" if cli == "claude" else "device")
    if method not in (("device", "browser") if cli == "codex" else ("browser", "paste")):
        raise a.AccountError("method_invalid")
    if cli == "claude" and method == "paste" and not claude_paste_enabled():
        raise a.AccountError("method_off")
    values = a.AccountForm.model_validate(
        {
            "provider": provider,
            "kind": "chatgpt" if cli == "codex" else "claude_login",
            "label": label,
        }
    ).normalized()
    # Khóa advisory chung làm lệnh trùng trả mã, không lộ lỗi SQL.
    conn.execute(select(a.func.pg_advisory_xact_lock(a.func.hashtextextended("signin-create", 0))))
    if identity is not None:
        existing = conn.execute(select(SESSION).where(SESSION.c.id == identity)).mappings().one_or_none()
        if existing is not None:
            if (
                existing["owner_id"],
                existing["cli"],
                existing["label"],
                existing["target_account_id"],
                existing["method"],
            ) != (
                owner,
                cli,
                values["label"],
                account_id,
                method,
            ):
                raise a.AccountError("idempotency_conflict")
            return read_session(conn, owner, identity)
    if conn.scalar(select(SESSION.c.id).where(SESSION.c.state.in_(OPEN)).limit(1)):
        raise a.AccountError("signin_busy")
    if account_id is not None:
        account = a._row(conn, a.ACCOUNT, account_id)
        if (
            account["provider"] != provider
            or account["status"] != "active"
            or account["kind"] != values["kind"]
        ):
            raise a.AccountError("not_found")
    instant = a._now(conn, now)
    identity = identity or uuid4().hex
    conn.execute(
        insert(SESSION).values(
            id=identity,
            owner_id=owner,
            cli=cli,
            method=method,
            label=values["label"],
            target_account_id=account_id,
            created_at=instant,
            expires_at=instant + timedelta(minutes=10 if cli == "claude" else 15),
        )
    )
    return read_session(conn, owner, identity)


def read_session(conn: Connection, owner: str, identity: str):
    a._owner(conn, owner)
    columns = tuple(c for c in SESSION.c if c.name not in ("pasted_code_ciphertext", "encryption_key_id"))
    row = (
        conn.execute(select(*columns).where(SESSION.c.id == identity, SESSION.c.owner_id == owner))
        .mappings()
        .one_or_none()
    )
    if row is None:
        raise a.AccountError("not_found")
    return dict(row)


def read_current_session(conn: Connection, owner: str):
    a._owner(conn, owner)
    identity = conn.scalar(
        select(SESSION.c.id).where(SESSION.c.owner_id == owner, SESSION.c.state.in_(OPEN)).limit(1)
    )
    return read_session(conn, owner, identity) if identity is not None else None


def _binding(row, key_id):
    return Binding(
        table=SESSION.name,
        row_id=row["id"],
        owner_id=row["owner_id"],
        credential_version=str(row["revision"]),
        key_id=key_id,
    )


def submit_code(
    conn: Connection, owner: str, identity: str, revision: int, code: str, *, now: datetime | None = None
):
    row = _owned(conn, owner, identity, revision)
    if (
        row["cli"] != "claude"
        or row["method"] == "browser"
        or row["state"] != "waiting"
        or row["result_code"] not in ("paste_code", "code_rejected")
        or row["expires_at"] <= a._now(conn, now)
    ):
        raise a.AccountError("code_not_requested")
    if (
        not code
        or len(code) > 4096
        or not code.isascii()
        or any(c.isspace() or not c.isprintable() for c in code)
    ):
        raise a.AccountError("code_invalid")
    key = conn.execute(select(t.runtime_box_key)).mappings().one_or_none()
    if key is None:
        raise a.AccountError("box_unavailable")
    binding = _binding(dict(row) | {"revision": revision + 1}, key["key_id"])
    _change(
        conn,
        row,
        pasted_code_ciphertext=seal(key["public_key"], binding, code.encode()),
        encryption_key_id=key["key_id"],
        result_code="code_submitted",
    )


def cancel_session(conn: Connection, owner: str, identity: str, revision: int):
    row = _owned(conn, owner, identity, revision)
    if row["state"] not in OPEN:
        raise a.AccountError("signin_closed")
    _end(conn, row, "cancelled", "cancelled")


def finish_signin(
    engine: Engine,
    data_dir: Path,
    identity: str,
    raw: bytes | Path,
    *,
    worker: str | None = None,
    now: datetime | None = None,
    checkpoint: Callable[[str], None] = lambda _: None,
) -> str:
    with a._account_guard(engine, "signin-store"):
        with engine.begin() as conn:
            row = a._row(conn, SESSION, identity)
            if (
                row["state"] not in OPEN
                or (worker is not None and row["worker_id"] != worker)
                or row["expires_at"] <= a._now(conn, now)
            ):
                raise a.AccountError("signin_closed")
            directory_login = row["cli"] == "claude" and row["method"] in ("browser", "paste")
            if directory_login != isinstance(raw, Path):
                raise a.AccountError("credential_changed")
            key = login_identity(raw) if isinstance(raw, bytes) and row["cli"] == "codex" else None
            target = row["target_account_id"]
            existing = (
                conn.execute(select(a.ACCOUNT).where(a.ACCOUNT.c.id == target)).mappings().one_or_none()
                if target
                else None
            )
            if existing and existing["identity_key"] is not None and existing["identity_key"] != key:
                raise a.AccountError("identity_mismatch")
            duplicate = (
                conn.scalar(
                    select(a.ACCOUNT.c.id).where(
                        a.ACCOUNT.c.provider == a._provider(row["cli"]),
                        a.ACCOUNT.c.identity_key == key,
                        a.ACCOUNT.c.status == "active",
                    )
                )
                if key
                else None
            )
            if target and duplicate and target != duplicate:
                raise a.AccountError("identity_mismatch")
            recheck = existing is not None or duplicate is not None
            target = target or duplicate or uuid4().hex
            _change(
                conn,
                row,
                state="checking",
                target_account_id=target,
                pasted_code_ciphertext=None,
                encryption_key_id=None,
            )
            cli, label = row["cli"], row["label"]
        checkpoint("target")
        if recheck:
            WorkerBox(engine, data_dir)

        def confirm(conn):
            current = a._row(conn, SESSION, identity)
            instant = a._now(conn, now)
            if (
                current["state"] != "checking"
                or current["expires_at"] <= instant
                or (
                    worker is not None
                    and (current["worker_id"] != worker or current["lease_expires_at"] <= instant)
                )
            ):
                raise a.AccountError("signin_closed")
            _end(conn, current, "signed_in", "ok")
            conn.execute(update(SESSION).where(SESSION.c.id == identity).values(account_id=target))
            if recheck:
                account = conn.execute(select(a.ACCOUNT).where(a.ACCOUNT.c.id == target)).mappings().one()
                drafts = (
                    conn.execute(
                        select(a.DRAFT)
                        .join(SESSION, SESSION.c.id == a.DRAFT.c.id)
                        .where(
                            a.DRAFT.c.account_id == target,
                            a.DRAFT.c.purpose == "check",
                            a.DRAFT.c.state.in_(("pending", "checking")),
                            SESSION.c.account_id == target,
                        )
                        .with_for_update(of=a.DRAFT)
                    )
                    .mappings()
                    .all()
                )
                for draft in drafts:
                    a._end_draft(conn, draft, "cancelled")
                a.create_draft(
                    conn,
                    current["owner_id"],
                    a.account_form(account),
                    None,
                    account_id=target,
                    purpose="check",
                    identity=identity,
                    automatic=True,
                )

        def alive(previous: str) -> bool:
            from aegisflow.orchestration.worker import _install_id
            from aegisflow.runtime.docker import Docker
            from aegisflow.runtime.login import run_alive

            return run_alive(engine, Docker(_install_id(data_dir)), previous)

        return a.store_signin(
            engine,
            data_dir,
            target,
            raw,
            provider=a._provider(cli),
            label=label,
            identity_key=key,
            confirm=confirm,
            alive=alive,
            checkpoint=checkpoint,
        )


def recover_sessions(engine: Engine, data_dir: Path, *, now: datetime | None = None) -> int:
    a.reconcile_signins(engine, data_dir)
    with engine.connect() as conn:
        legacy = (SESSION.c.cli == "claude") & (SESSION.c.method == "device")
        rows = tuple(conn.execute(select(SESSION).where(SESSION.c.state.in_(OPEN) | legacy)).mappings())
    count = 0
    for initial in rows:
        try:
            with a._account_guard(engine, "signin:" + initial["id"]):
                if initial["state"] not in OPEN:
                    directory = data_dir / "runtime/signin" / initial["id"]
                    present = os.path.lexists(directory)
                    remove_entry(directory)
                    count += int(present)
                    continue
                with engine.begin() as conn:
                    row = a._row(conn, SESSION, initial["id"])
                    instant = a._now(conn, now)
                    dead = row["worker_id"] is not None and row["lease_expires_at"] <= instant
                    if row["state"] not in OPEN or not (
                        dead or row["state"] == "checking" or row["expires_at"] <= instant
                    ):
                        continue
                    _end(conn, row, "expired" if row["expires_at"] <= instant else "failed", "worker_lost")
                shutil.rmtree(data_dir / "runtime/signin" / initial["id"], ignore_errors=True)
                count += 1
        except a.AccountError as error:
            if error.code != "account_busy":
                raise
    return count


def run_session(
    engine: Engine,
    data_dir: Path,
    box: WorkerBox,
    identity: str,
    worker: str,
    binary: Path,
    *,
    stop: Callable[[], bool] = lambda: False,
    now: datetime | None = None,
) -> bool:
    try:
        with a._account_guard(engine, "signin:" + identity):
            from aegisflow.runtime.account_cycle import _run_signin

            return _run_signin(engine, data_dir, box, identity, worker, binary, stop, now)
    except a.AccountError as error:
        if error.code == "account_busy":
            return False
        raise
