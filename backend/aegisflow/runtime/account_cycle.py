"""Điều phối công việc tài khoản ngoài luồng stage."""

import logging
from pathlib import Path
from threading import Event
from time import monotonic
from uuid import uuid4

from sqlalchemy import Engine, func, or_, select

from aegisflow.delivery import github_token
from aegisflow.runtime import account_check, accounts
from aegisflow.runtime.cli_check import sweep_checks
from aegisflow.runtime.login import read_login
from aegisflow.runtime.sealed_box import WorkerBox
from aegisflow.runtime.signin_pty import (
    SigninPTY,
    SigninRejected,
    checked_link,
    device_code,
    paste_prompt,
)

log = logging.getLogger(__name__)


class AccountCycle:
    def __init__(
        self,
        engine: Engine,
        data_dir: Path,
        docker=None,
        binaries=None,
        stop=None,
        model_defaults=(),
        github_mode="simulated",
    ):
        self.model_defaults = model_defaults
        self.github_mode = github_mode
        self.docker, self.binaries, self.stop = docker, binaries, stop or Event()
        self.next_sweep = 0.0
        self.engine = engine
        self.data_dir = data_dir
        self.worker = uuid4().hex
        self.box: WorkerBox | None = None
        self.box_failed = False

    def __call__(self) -> bool:
        if self.docker is not None and monotonic() >= self.next_sweep:
            self.next_sweep = monotonic() + 60
            try:
                sweep_checks(self.docker, self.data_dir)
            except Exception:
                log.warning("check_sweep_failed")
        if self.box is None:
            try:
                self.box = WorkerBox(self.engine, self.data_dir)
                self.box_failed = False
            except Exception as error:
                if not self.box_failed:
                    code = error.code if isinstance(error, accounts.AccountError) else type(error).__name__
                    log.error("account_box_unavailable %s", code)
                self.box_failed = True
        if self.box is not None:
            with self.engine.connect() as conn:
                intents = tuple(
                    conn.scalars(
                        select(accounts.INTENT.c.id)
                        .where(accounts.INTENT.c.state.in_(("intended", "file_written")))
                        .order_by(accounts.INTENT.c.created_at, accounts.INTENT.c.id)
                    )
                )
            for identity in intents:
                try:
                    if accounts.process_save(self.engine, self.data_dir, self.box, identity):
                        return True
                except Exception as error:
                    log.error(
                        "account_save %s",
                        error.code if isinstance(error, accounts.AccountError) else type(error).__name__,
                    )
        try:
            if accounts.sweep_revoked(self.engine, self.data_dir):
                return True
        except Exception as error:
            log.error(
                "account_sweep %s",
                error.code if isinstance(error, accounts.AccountError) else type(error).__name__,
            )
        try:
            with self.engine.begin() as conn:
                if accounts.expire_drafts(conn):
                    return True
        except Exception as error:
            log.error(
                "account_expire %s",
                error.code if isinstance(error, accounts.AccountError) else type(error).__name__,
            )
        try:
            with self.engine.begin() as conn:
                if github_token.expire(conn):
                    return True
        except Exception as error:
            log.error("github_token_expire %s", type(error).__name__)
        if self.box is None:
            return False
        try:
            if github_token.cycle(
                self.engine,
                self.data_dir,
                self.box,
                self.worker,
                mode=self.github_mode,
            ):
                return True
        except Exception:
            log.error("github_token_cycle_failed")
        try:
            with self.engine.begin() as conn:
                draft = conn.scalar(
                    select(accounts.DRAFT.c.id)
                    .where(
                        accounts.DRAFT.c.expires_at > func.clock_timestamp(),
                        or_(
                            accounts.DRAFT.c.state == "pending",
                            (accounts.DRAFT.c.state == "checking")
                            & (accounts.DRAFT.c.lease_expires_at <= func.clock_timestamp()),
                        ),
                    )
                    .order_by(accounts.DRAFT.c.created_at, accounts.DRAFT.c.id)
                    .limit(1)
                    .with_for_update(skip_locked=True)
                )
            if draft is not None:
                return account_check.run_check(
                    self.engine,
                    self.box,
                    draft,
                    self.worker,
                    docker=self.docker,
                    binaries=self.binaries,
                    stop=self.stop,
                    model_defaults=self.model_defaults,
                )
        except Exception as error:
            log.error(
                "account_check %s",
                error.code if isinstance(error, accounts.AccountError) else type(error).__name__,
            )
        return False


class SigninCycle:
    """Luồng riêng để phiên dài không chặn Check/Save."""

    def __init__(self, engine: Engine, data_dir: Path, claude_path: Path | None, codex_path: Path | None):
        self.engine, self.data_dir = engine, data_dir
        self.paths = {"claude": claude_path, "codex": codex_path}
        self.worker = uuid4().hex
        self.box: WorkerBox | None = None

    def __call__(self, stop) -> bool:
        from aegisflow.runtime import account_signin as signin

        signin.recover_sessions(self.engine, self.data_dir)
        if stop():
            return False
        if self.box is None:
            self.box = WorkerBox(self.engine, self.data_dir)
        with self.engine.connect() as conn:
            row = (
                conn.execute(select(signin.SESSION).where(signin.SESSION.c.state == "starting").limit(1))
                .mappings()
                .one_or_none()
            )
        if row is None:
            return False
        binary = self.paths[row["cli"]]
        if binary is None:
            with self.engine.begin() as conn:
                current = accounts._row(conn, signin.SESSION, row["id"])
                if current["state"] == "starting":
                    signin._end(conn, current, "failed", "cli_unavailable")
            return True
        return signin.run_session(
            self.engine, self.data_dir, self.box, row["id"], self.worker, binary, stop=stop
        )


def _check_codex_port():
    import errno
    import socket

    try:
        with socket.socket() as probe:
            # Phiên vừa xong còn TIME_WAIT không phải cổng bận; cổng đang nghe thì vẫn báo bận.
            probe.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            probe.bind(("127.0.0.1", 1455))
    except OSError as error:
        raise SigninRejected(
            "signin_port_busy" if error.errno == errno.EADDRINUSE else "login_failed"
        ) from None


def _check_signin_status(engine, identity, worker, binary, child, stop, now):
    import os
    import signal
    import subprocess
    import time
    from datetime import timedelta

    from sqlalchemy import update

    from aegisflow.runtime import account_signin as signin

    process = subprocess.Popen(
        [str(binary), "auth", "status"],
        env=child.env,
        cwd=child.folder,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        start_new_session=True,
    )
    deadline = monotonic() + 15
    try:
        while True:
            with engine.begin() as conn:
                row = accounts._row(conn, signin.SESSION, identity)
                instant = accounts._now(conn, now)
                if row["state"] not in signin.OPEN:
                    return False
                if (
                    stop()
                    or row["worker_id"] != worker
                    or row["lease_expires_at"] <= instant
                    or row["expires_at"] <= instant
                ):
                    signin._end(
                        conn,
                        row,
                        "expired" if row["expires_at"] <= instant else "failed",
                        "expired" if row["expires_at"] <= instant else "worker_stopped",
                    )
                    return False
                if row["lease_expires_at"] <= instant + timedelta(seconds=5):
                    conn.execute(
                        update(signin.SESSION)
                        .where(signin.SESSION.c.id == identity)
                        .values(lease_expires_at=instant + timedelta(seconds=10))
                    )
            result = process.poll()
            if result is not None:
                if result:
                    raise SigninRejected("login_failed")
                return True
            if monotonic() >= deadline:
                raise SigninRejected("login_failed")
            time.sleep(0.05)
    finally:
        if process.poll() is None:
            try:
                os.killpg(process.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
            process.wait()


def _run_signin(engine, data_dir, box, identity, worker, binary, stop, now):
    import os
    import stat
    import time
    from datetime import timedelta

    from sqlalchemy import update

    from aegisflow.runtime import account_signin as signin

    with engine.begin() as conn:
        row = accounts._row(conn, signin.SESSION, identity)
        instant = accounts._now(conn, now)
        if row["state"] != "starting" or row["worker_id"] is not None:
            return False
        if row["expires_at"] <= instant:
            signin._end(conn, row, "expired", "expired")
            return True
        conn.execute(
            update(signin.SESSION)
            .where(signin.SESSION.c.id == identity)
            .values(worker_id=worker, lease_expires_at=instant + timedelta(seconds=10))
        )
        cli = row["cli"]
        method = row["method"]
    try:
        if cli == "codex" and method == "browser":
            _check_codex_port()
        with SigninPTY(binary, cli, data_dir / "runtime/signin" / identity, method=method) as child:
            prompts = 0
            link = None
            sent = False
            retried = False
            errors = 0
            link_start = 0
            validating = True
            started = monotonic()
            while True:
                text = child.read()
                complete = (
                    text if text.endswith("\n") or child.exit_code is not None else text.rpartition("\n")[0]
                )
                prompt_count = text.count("Paste code here if prompted")
                if cli == "claude" and method == "browser":
                    path = child.folder / "browser-link"
                    try:
                        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
                    except FileNotFoundError:
                        fd = None
                    if fd is not None:
                        with os.fdopen(fd, "rb") as source:
                            if not stat.S_ISREG(os.fstat(source.fileno()).st_mode):
                                raise SigninRejected("link_invalid")
                            raw_link = source.read(4097)
                        if len(raw_link) > 4096:
                            raise SigninRejected("link_invalid")
                        try:
                            candidate = raw_link.decode("ascii")
                        except UnicodeDecodeError:
                            raise SigninRejected("link_invalid") from None
                        link = checked_link(candidate, cli, method)
                        if link is not None and link != candidate:
                            raise SigninRejected("link_invalid")
                    if link is None and (monotonic() - started >= 15 or child.exit_code is not None):
                        raise SigninRejected("link_missing")
                elif cli == "codex":
                    link = checked_link(complete, cli, method)
                elif validating:
                    link = checked_link(complete[link_start:], cli, method) or link
                if (
                    sent
                    and not retried
                    and text.count("OAuth error") > errors
                    and "Press Enter to retry" in text[text.rfind("OAuth error") :]
                ):
                    child.retry()
                    retried = True
                    link_start = len(text)
                    validating = True
                with engine.begin() as conn:
                    row = accounts._row(conn, signin.SESSION, identity)
                    instant = accounts._now(conn, now)
                    if row["state"] not in signin.OPEN:
                        return True
                    if (
                        stop()
                        or row["worker_id"] != worker
                        or row["lease_expires_at"] <= instant
                        or row["expires_at"] <= instant
                    ):
                        signin._end(
                            conn,
                            row,
                            "expired" if row["expires_at"] <= instant else "failed",
                            "expired" if row["expires_at"] <= instant else "worker_stopped",
                        )
                        return True
                    if row["lease_expires_at"] <= instant + timedelta(seconds=5):
                        conn.execute(
                            update(signin.SESSION)
                            .where(signin.SESSION.c.id == identity)
                            .values(lease_expires_at=instant + timedelta(seconds=10))
                        )
                    submitted = dict(row) if row["pasted_code_ciphertext"] is not None else None
                    if submitted:
                        signin._change(
                            conn,
                            row,
                            pasted_code_ciphertext=None,
                            encryption_key_id=None,
                            result_code="code_sent",
                        )
                    elif link and (row["state"] == "starting" or prompt_count > prompts):
                        signin._change(
                            conn,
                            row,
                            state="waiting",
                            checked_link=link,
                            device_code=device_code(text) if cli == "codex" and method == "device" else None,
                            result_code=("code_rejected" if prompts else "paste_code")
                            if cli == "claude" and method != "browser" and paste_prompt(text)
                            else "waiting",
                        )
                if submitted:
                    validating = False
                    sent = True
                    errors = text.count("OAuth error")
                    retried = False
                    child.submit(
                        box.open(
                            signin._binding(submitted, submitted["encryption_key_id"]),
                            submitted["pasted_code_ciphertext"],
                        )
                    )
                prompts = prompt_count
                if child.exit_code is not None:
                    if child.exit_code:
                        raise SigninRejected("login_failed")
                    if cli == "claude":
                        if not _check_signin_status(engine, identity, worker, binary, child, stop, now):
                            return True
                        raw = child.folder / "login"
                    else:
                        raw = read_login(child.folder / "auth.json")
                    signin.finish_signin(engine, data_dir, identity, raw, worker=worker, now=now)
                    return True
                time.sleep(0.05)
    except Exception as error:
        with engine.begin() as conn:
            row = accounts._row(conn, signin.SESSION, identity)
            if row["state"] in signin.OPEN:
                code = (
                    error.code
                    if isinstance(error, (SigninRejected, accounts.AccountError))
                    else "login_failed"
                )
                signin._end(conn, row, "failed", code)
        accounts.reconcile_signins(engine, data_dir)
        return True
