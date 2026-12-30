"""Giữ chỗ chung cho câu hỏi CLI và dừng hộp khi mất quyền."""

import os
import re
from threading import Event, Thread

from sqlalchemy import func, select

from aegisflow.ask_manager.provider import NotSent, stage_waiting
from aegisflow.db import tables as t
from aegisflow.orchestration.selector import running_account_counts
from aegisflow.runtime import cli_answer, login
from aegisflow.runtime.cli_check import run_id


def current(conn, account, *, lock=False):
    query = select(t.runtime_account).where(t.runtime_account.c.id == account.id)
    row = conn.execute(query.with_for_update() if lock else query).one_or_none()
    changing = conn.scalar(
        select(t.runtime_account_save_intent.c.id)
        .where(
            t.runtime_account_save_intent.c.target_account_id == account.id,
            t.runtime_account_save_intent.c.state.in_(("intended", "file_written")),
        )
        .limit(1)
    )
    if (
        row is None
        or changing
        or row.epoch != account.epoch
        or not row.enabled
        or row.status != "active"
        or row.kind != account.kind
        or row.needs_signin_at is not None
    ):
        return None
    return row


def markers(data_dir):
    root = data_dir / "runtime" / "answer-slot"
    if root.is_symlink():
        return None
    root.mkdir(parents=True, mode=0o700, exist_ok=True)
    for marker in root.iterdir():
        if (
            marker.is_symlink()
            or not marker.is_file()
            or not re.fullmatch(r"check[0-9a-f]{32}", marker.name)
            or (data_dir / "runtime" / "checks" / marker.name).exists()
        ):
            return None
        marker.unlink()
    return root


def mark(root, identifier):
    marker = root / identifier
    fd = os.open(marker, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)
    fd = os.open(root, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)
    return marker


def dispatch(engine, data_dir, account, messages, *, output_tokens, call_id, still_mine, docker, binaries):
    if docker is None or not binaries or account.cli not in binaries:
        return NotSent(code="model_missing")
    try:
        binary = binaries[account.cli]()
    except Exception:
        return NotSent(code="model_missing")
    stop, done = Event(), Event()

    def watch():
        while not done.wait(0.1):
            try:
                valid = still_mine()
            except Exception:
                valid = False
            if not valid:
                stop.set()
                return

    with engine.connect() as slot:
        if not slot.scalar(select(func.pg_try_advisory_lock(70421006))):
            return NotSent(code="busy")
        account_slot = False
        try:
            root = markers(data_dir)
            if root is None:
                return NotSent(code="busy")
            row = current(slot, account, lock=True)
            if row is None:
                return NotSent(code="account_changed")
            counts = dict(slot.execute(running_account_counts()).all())
            limit = 1 if row.quota_exhausted_at else row.max_parallel
            if counts.get(account.id, 0) >= limit or stage_waiting(slot, account.id):
                return NotSent(code="busy")
            slot.execute(select(func.pg_advisory_lock(70421005, func.hashtext(account.id))))
            account_slot = True
            slot.commit()
            helper = Thread(target=watch, daemon=True)
            helper.start()
            try:
                with login.borrow_login(
                    data_dir,
                    account.id,
                    run_id(cli_answer.answer_id(call_id)),
                    stop=stop.is_set,
                    wait_s=0,
                    alive=lambda identity: login.run_alive(engine, docker, identity),
                    kind=account.kind,
                ) as loan:
                    with engine.connect() as conn:
                        if current(conn, account) is None:
                            return NotSent(code="account_changed")
                    if not still_mine():
                        return NotSent(code="lease_lost")
                    identifier = cli_answer.answer_id(call_id)
                    marker = mark(root, identifier)
                    try:
                        return cli_answer.answer(
                            docker,
                            data_dir,
                            cli=account.cli,
                            binary=binary,
                            credential=account.kind,
                            model=account.model,
                            system="\n".join(m.content for m in messages if m.role == "system"),
                            messages=tuple(m for m in messages if m.role != "system"),
                            output_tokens=output_tokens,
                            call_id=call_id,
                            stop=stop,
                            timeout_s=120,
                            loan=loan,
                        )
                    finally:
                        # Dấu quét chỉ mất sau khi hộp đã được đối soát và dọn xong.
                        if not (data_dir / "runtime" / "checks" / identifier).exists():
                            marker.unlink(missing_ok=True)
            except login.LoginRejected as error:
                return NotSent(code="busy" if error.code == "login_busy" else "account_changed")
            finally:
                done.set()
                helper.join()
        finally:
            slot.rollback()
            if account_slot:
                slot.execute(select(func.pg_advisory_unlock(70421005, func.hashtext(account.id))))
            slot.execute(select(func.pg_advisory_unlock(70421006)))
            slot.commit()
