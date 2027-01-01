"""Chứng nhận và bật profile runtime."""

import hashlib
import json
import os
import subprocess
import tempfile
from pathlib import Path
from typing import Any
from uuid import uuid4

from sqlalchemy import Connection, Engine, func, insert, select, update
from sqlalchemy.dialects.postgresql import insert as pg_insert

from aegisflow.admin.owner import BAD_INPUT, OwnerError
from aegisflow.contracts.base import canonical_json
from aegisflow.db.tables import audit_log, runtime_account, runtime_profile
from aegisflow.runtime.conformance import EXCEPTIONS, PROFILE_CASES
from aegisflow.runtime.login import LoginRejected, login_identity, read_login
from aegisflow.runtime.profiles import known_profiles
from aegisflow.usage.parser import supports


def validate_report(report: dict[str, Any]) -> None:
    digest = report.get("digest")
    fields = {key: value for key, value in report.items() if key != "digest"}
    raw = canonical_json(fields)
    if not isinstance(digest, str) or hashlib.sha256(raw).hexdigest() != digest:
        raise OwnerError(BAD_INPUT, "invalid report")
    if report.get("status") != "certified":
        raise OwnerError(BAD_INPUT, "invalid report")
    profile = report.get("profile")
    profile_id = profile.get("id") if isinstance(profile, dict) else None
    if not isinstance(profile_id, str):
        profile_id = ""
    required = PROFILE_CASES.get(profile_id, PROFILE_CASES["claude-linux"])
    expected_exceptions = list(EXCEPTIONS.get(profile_id, {}))
    if report.get("exceptions", []) != expected_exceptions or (
        not expected_exceptions and "exceptions" in report
    ):
        raise OwnerError(BAD_INPUT, "report exceptions not valid")
    cases = report.get("cases")
    if isinstance(cases, list) and not any(
        isinstance(case, dict) and case.get("id") == "code-map-tool" for case in cases
    ):
        required = {key: value for key, value in required.items() if key != "code-map-tool"}
    if (
        not isinstance(cases, list)
        or len(cases) != len(required)
        or any(not isinstance(case, dict) or case.get("status") != "pass" for case in cases)
        or {case.get("id") for case in cases} != set(required)
    ):
        raise OwnerError(BAD_INPUT, "report cases not passed")


def certify(engine: Engine, path: Path) -> None:
    try:
        report = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(report, dict):
            raise ValueError
    except (OSError, ValueError, TypeError):
        raise OwnerError(BAD_INPUT, "invalid report") from None
    certify_report(engine, report)


def certify_report(engine: Engine, report: dict[str, Any]) -> None:
    try:
        validate_report(report)
        profile = report["profile"]
        profile_id = profile["id"]
        if not isinstance(profile_id, str) or known_profiles().get(profile_id, ...) is not None:
            raise OwnerError(BAD_INPUT, "invalid profile")
        expected_cli = "codex" if profile_id == "codex-linux" else "claude"
        if profile["cli"] != expected_cli:
            raise OwnerError(BAD_INPUT, "invalid report")
        version = profile["version"]
        if not isinstance(version, str) or not supports(f"{profile['cli']}/{version}"):
            raise OwnerError(BAD_INPUT, "cli_version_unknown")
        values = dict(
            id=profile_id,
            cli=profile["cli"],
            cli_version=profile["version"],
            os=profile["os"],
            backend=profile["backend"],
            binary_sha256=profile["binary_sha256"],
            status="certified",
            report=report,
            report_digest=report["digest"],
            certified_at=func.now(),
            enabled_at=None,
        )
    except (OSError, ValueError, KeyError, TypeError):
        raise OwnerError(BAD_INPUT, "invalid report") from None
    with engine.begin() as conn:
        stmt = pg_insert(runtime_profile).values(**values)
        conn.execute(
            stmt.on_conflict_do_update(
                index_elements=[runtime_profile.c.id],
                set_=values | {"revision": runtime_profile.c.revision + 1},
            )
        )
        conn.execute(insert(audit_log).values(action="runtime.certify", detail={"profile": profile_id}))


def set_enabled(
    engine: Engine,
    profile_id: str,
    *,
    enabled: bool,
    accept_terms: bool = False,
    accept_exceptions: tuple[str, ...] = (),
) -> None:
    if enabled and not accept_terms:
        raise OwnerError(BAD_INPUT, "terms acceptance required")
    with engine.begin() as conn:
        set_enabled_in_transaction(
            conn,
            profile_id,
            enabled=enabled,
            accept_terms=accept_terms,
            accept_exceptions=accept_exceptions,
        )


def set_enabled_in_transaction(
    conn: Connection,
    profile_id: str,
    *,
    enabled: bool,
    accept_terms: bool = False,
    accept_exceptions: tuple[str, ...] = (),
    actor_id: str | None = None,
    audit_metadata: dict[str, Any] | None = None,
) -> None:
    if enabled and not accept_terms:
        raise OwnerError(BAD_INPUT, "terms acceptance required")
    row = (
        conn.execute(select(runtime_profile).where(runtime_profile.c.id == profile_id).with_for_update())
        .mappings()
        .one_or_none()
    )
    if row is None:
        raise OwnerError(BAD_INPUT, "profile not found")
    if enabled:
        cli_version = row["cli_version"]
        if not supports(f"{row['cli']}/{cli_version}"):
            raise OwnerError(BAD_INPUT, "cli_version_unknown")
        if (
            row["report"] is None
            or row["certified_at"] is None
            or row["report_digest"] != row["report"].get("digest")
        ):
            raise OwnerError(BAD_INPUT, "invalid report")
        validate_report(row["report"])
        expected = tuple(row["report"].get("exceptions", []))
        if set(accept_exceptions) != set(expected) or len(accept_exceptions) != len(expected):
            names = ", ".join(expected) if expected else "none"
            raise OwnerError(BAD_INPUT, f"exceptions must be accepted: {names}")
    conn.execute(
        update(runtime_profile)
        .where(runtime_profile.c.id == profile_id)
        .values(
            status="enabled" if enabled else "disabled",
            enabled_at=func.now() if enabled else None,
            revision=runtime_profile.c.revision + 1,
        )
    )
    conn.execute(
        insert(audit_log).values(
            actor_id=actor_id,
            action="runtime.enable" if enabled else "runtime.disable",
            detail=(
                {
                    "profile": profile_id,
                    **({"exceptions": list(row["report"].get("exceptions", []))} if enabled else {}),
                    **(audit_metadata or {}),
                }
            ),
        )
    )


def _account_dir(data_dir: Path, account_id: str, *, create: bool) -> int:
    if len(account_id) != 32 or any(c not in "0123456789abcdef" for c in account_id):
        raise OwnerError(BAD_INPUT, "account not found")
    fd = os.open(data_dir, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        for component in ("runtime", "accounts", account_id):
            if create:
                try:
                    os.mkdir(component, 0o700, dir_fd=fd)
                    os.fsync(fd)
                except FileExistsError:
                    pass
            child = os.open(component, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=fd)
            os.close(fd)
            fd = child
        return fd
    except BaseException:
        os.close(fd)
        raise


def add_account(engine: Engine, data_dir: Path, provider: str, label: str, ask: Any) -> str:
    from aegisflow.runtime.accounts import AccountError, add_local_account

    if provider not in {"anthropic", "openai"} or not label.strip():
        raise OwnerError(BAD_INPUT, "invalid account")
    token = ask()
    if not isinstance(token, str):
        raise OwnerError(BAD_INPUT, "invalid token")
    try:
        return add_local_account(engine, data_dir, provider, label, token)
    except AccountError:
        raise OwnerError(BAD_INPUT, "invalid token") from None


def login_account(
    engine: Engine,
    data_dir: Path,
    binary: Path | None,
    label: str,
    *,
    cli: str = "codex",
    method: str | None = None,
    account_id: str | None = None,
    run: Any = subprocess.run,
) -> str:
    if binary is None or cli not in ("codex", "claude"):
        raise OwnerError(BAD_INPUT, "cli path required")
    if (cli == "claude" and method is not None) or (
        cli == "codex" and method not in (None, "device", "browser")
    ):
        raise OwnerError(BAD_INPUT, "invalid method")
    if not label.strip() or (account_id is not None and cli != "claude"):
        raise OwnerError(BAD_INPUT, "invalid account")
    from aegisflow.runtime import accounts

    try:
        accounts.reconcile_signins(engine, data_dir)
    except accounts.AccountError:
        raise OwnerError(BAD_INPUT, "account busy") from None
    root = accounts._signin_journals(data_dir).parent
    with tempfile.TemporaryDirectory(prefix="signin-terminal-", dir=root) as temporary:
        home = Path(temporary)
        env = {
            "PATH": "/usr/local/bin:/usr/bin:/bin",
            "HOME": str(home),
            "CODEX_HOME": str(home),
            "TERM": "xterm",
        }
        try:
            if cli == "claude":
                from aegisflow.runtime.login import claude_login_present

                login = home / "login"
                login.mkdir(mode=0o700)
                config = home / "config"
                config.mkdir(mode=0o700)
                env.pop("CODEX_HOME")
                env["CLAUDE_CONFIG_DIR"] = str(config)
                env["CLAUDE_SECURESTORAGE_CONFIG_DIR"] = str(login)
                if account_id is not None:
                    with engine.connect() as conn:
                        row = (
                            conn.execute(select(runtime_account).where(runtime_account.c.id == account_id))
                            .mappings()
                            .one_or_none()
                        )
                        if (
                            row is None
                            or row["kind"] != "claude_login"
                            or row["status"] != "active"
                            or accounts._busy(conn, account_id)
                        ):
                            raise accounts.AccountError("account_busy")
                    directory = accounts._folder(data_dir, account_id, create=False)
                    try:
                        with accounts._login_guard(
                            directory,
                            True,
                            alive=lambda previous: accounts._run_alive(engine, data_dir, previous),
                        ):
                            pass
                    finally:
                        os.close(directory)
                run([str(binary), "auth", "login"], env=env, check=True)
                run(
                    [str(binary), "auth", "status"],
                    env=env,
                    check=True,
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                )
                if not claude_login_present(login):
                    raise LoginRejected("login_invalid")
                from aegisflow.db import tables as t
                from aegisflow.orchestration.worker import _install_id
                from aegisflow.runtime.docker import Docker
                from aegisflow.runtime.login import run_alive
                from aegisflow.runtime.sealed_box import WorkerBox

                with engine.connect() as conn:
                    owner = conn.scalar(select(t.actor.c.id).where(t.actor.c.kind == "owner").limit(1))
                if owner is not None:
                    WorkerBox(engine, data_dir)

                def confirm(conn):
                    if owner is not None:
                        row = (
                            conn.execute(select(runtime_account).where(runtime_account.c.id == target))
                            .mappings()
                            .one()
                        )
                        form = accounts.account_form(row)
                        accounts.create_draft(
                            conn,
                            owner,
                            form,
                            None,
                            account_id=target,
                            purpose="check" if account_id is not None else "models",
                        )

                target = account_id or uuid4().hex
                with accounts._account_guard(engine, "signin-store"):
                    return accounts.store_signin(
                        engine,
                        data_dir,
                        target,
                        login,
                        provider="anthropic",
                        label=label,
                        identity_key=None,
                        confirm=confirm,
                        alive=lambda previous: run_alive(engine, Docker(_install_id(data_dir)), previous),
                    )
            run(
                [str(binary), "login"] + ([] if method == "browser" else ["--device-auth"]),
                env=env,
                check=True,
            )
            raw = read_login(home / "auth.json")
            key = login_identity(raw)
            from aegisflow.db import tables as t
            from aegisflow.runtime.sealed_box import WorkerBox

            with accounts._account_guard(engine, "signin-store"):
                with engine.connect() as conn:
                    existing = (
                        conn.scalar(
                            select(runtime_account.c.id).where(
                                runtime_account.c.provider == "openai",
                                runtime_account.c.identity_key == key,
                                runtime_account.c.status == "active",
                            )
                        )
                        if key
                        else None
                    )
                    owner = (
                        conn.scalar(select(t.actor.c.id).where(t.actor.c.kind == "owner").limit(1))
                        if existing is not None
                        else None
                    )
                if owner is not None:
                    WorkerBox(engine, data_dir)

                def confirm_codex(conn):
                    if owner is not None:
                        row = (
                            conn.execute(select(runtime_account).where(runtime_account.c.id == existing))
                            .mappings()
                            .one()
                        )
                        accounts.create_draft(
                            conn,
                            owner,
                            accounts.account_form(row),
                            None,
                            account_id=existing,
                            purpose="check",
                        )

                return accounts.store_signin(
                    engine,
                    data_dir,
                    existing or uuid4().hex,
                    raw,
                    provider="openai",
                    label=label,
                    identity_key=key,
                    confirm=confirm_codex,
                )
        except (OSError, subprocess.SubprocessError, LoginRejected, accounts.AccountError):
            raise OwnerError(BAD_INPUT, "login failed") from None


def revoke_account(engine: Engine, data_dir: Path, account_id: str) -> None:
    from aegisflow.runtime.accounts import AccountError, remove_account

    try:
        remove_account(engine, data_dir, account_id)
    except AccountError as error:
        message = {"account_busy": "account busy", "not_found": "account not found"}.get(
            error.code, "invalid account"
        )
        raise OwnerError(BAD_INPUT, message) from None


def reset_box(engine: Engine, data_dir: Path) -> None:
    from aegisflow.runtime.accounts import reset_box as reset

    reset(engine, data_dir)
