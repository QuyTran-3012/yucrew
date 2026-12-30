"""Lệnh quản trị chạy trên máy chủ. Mật khẩu chỉ nhập ẩn, không nhận qua tham số hay biến môi trường.

Mã thoát: 0 xong, 1 lỗi khác, 2 sai tham số hoặc đầu vào, 3 đã có chủ (project-create: chưa có chủ),
4 vật liệu khôi phục sai.
"""

import argparse
import getpass
import json
import os
import shutil
import sys
import warnings
from collections.abc import Sequence
from datetime import UTC, datetime
from pathlib import Path

from pydantic import ValidationError
from sqlalchemy import func, insert, select, text, update
from sqlalchemy.dialects.postgresql import insert as pg_insert

from aegisflow.admin.backup import BackupError, create_backup, prune_bundles, verify_backup
from aegisflow.admin.baseline_import import import_baseline
from aegisflow.admin.github import remove_token, set_bootstrap_token, set_token
from aegisflow.admin.knowledge_import import import_corpus
from aegisflow.admin.owner import BAD_INPUT, OwnerError, create_project, init_owner, recover_owner
from aegisflow.admin.profiles import grant_profile
from aegisflow.admin.rehearsal import RehearsalError, record_rehearsal
from aegisflow.admin.restore import RestoreError, SchemaRevisionMismatch, restore, resume_service
from aegisflow.admin.retention import run_retention
from aegisflow.admin.runtime import (
    add_account,
    certify,
    login_account,
    reset_box,
    revoke_account,
    set_enabled,
)
from aegisflow.api.blobs import BlobStore
from aegisflow.api.commands import lock_key
from aegisflow.api.sessions import password_required
from aegisflow.db import tables as t
from aegisflow.db.engine import make_engine
from aegisflow.design.errors import DesignRejected
from aegisflow.orchestration.worker import _install_id
from aegisflow.runtime.codex_driver import find_codex_binary
from aegisflow.runtime.docker import Docker
from aegisflow.settings import Settings

_COMMANDS = {"owner-init": init_owner, "owner-recover": recover_owner}


def _ask_password(
    first_prompt: str = "New owner password: ",
    repeat_prompt: str = "Repeat password: ",
    mismatch_message: str = "the passwords do not match",
) -> str:
    with warnings.catch_warnings():
        # getpass không tắt được echo thì cảnh báo rồi vẫn đọc; ở đây coi là lỗi.
        warnings.simplefilter("error", getpass.GetPassWarning)
        try:
            password = getpass.getpass(first_prompt)
            repeated = getpass.getpass(repeat_prompt)
        except (getpass.GetPassWarning, EOFError):
            raise OwnerError(BAD_INPUT, "a terminal with hidden input is required") from None
    if password != repeated:
        raise OwnerError(BAD_INPUT, mismatch_message)
    return password


def failed_settings(error: ValueError) -> str:
    """Tên biến môi trường bị lỗi, không bao giờ kèm giá trị."""
    if isinstance(error, ValidationError):
        fields = [str(detail["loc"][0]) for detail in error.errors()]
    else:  # Settings.from_env: "<tên>_required"
        fields = [str(error).removesuffix("_required")]
    return ", ".join(f"YUCREW_{field.upper()}" for field in fields)


def password_login(engine, mode: str) -> None:
    from aegisflow.api.settings_views import _revision

    with engine.begin() as conn:
        conn.execute(
            text("SELECT pg_advisory_xact_lock(:lock)"),
            {"lock": lock_key("settings", "", "setting", "password_login")},
        )
        old = password_required(conn)
        if mode == "status":
            print("on" if old else "off")
            return
        owner_id = conn.scalar(select(t.owner_credential.c.actor_id))
        if owner_id is None:
            raise OwnerError(3, "there is no owner yet, run owner-init first")
        revision = _revision(conn, "password_login")
        required = mode == "on"
        stmt = pg_insert(t.safe_setting).values(
            key="password_login",
            value={"required": required},
            revision=revision + 1,
            changed_by=owner_id,
            changed_at=func.clock_timestamp(),
        )
        conn.execute(
            stmt.on_conflict_do_update(
                index_elements=[t.safe_setting.c.key],
                set_={
                    "value": stmt.excluded.value,
                    "revision": stmt.excluded.revision,
                    "changed_by": stmt.excluded.changed_by,
                    "changed_at": stmt.excluded.changed_at,
                },
            )
        )
        if required:
            conn.execute(
                update(t.session)
                .where(t.session.c.passwordless.is_(True), t.session.c.revoked_at.is_(None))
                .values(revoked_at=func.clock_timestamp())
            )
        conn.execute(
            insert(t.audit_log).values(
                actor_id=owner_id,
                action="owner.password_login",
                detail={"old": old, "new": required, "revision": revision + 1},
            )
        )
    if mode == "off":
        print("Anyone and any program on this computer can open YuCrew.")


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="aegisflow.admin.cli", allow_abbrev=False)
    commands = parser.add_subparsers(dest="command", required=True)
    for name in _COMMANDS:
        command = commands.add_parser(name, allow_abbrev=False)
        command.add_argument("--recovery-file", type=Path, required=True)
    command = commands.add_parser("password-login", allow_abbrev=False)
    command.add_argument("mode", choices=("on", "off", "status"))
    command = commands.add_parser("baseline-import", allow_abbrev=False)
    command.add_argument("--project", required=True)
    command.add_argument("--request", required=True)
    command.add_argument("--folder", type=Path, required=True)
    command = commands.add_parser("knowledge-import", allow_abbrev=False)
    command.add_argument("--corpus", type=Path, required=True)
    command = commands.add_parser("project-create", allow_abbrev=False)
    command.add_argument("--name", required=True)
    command = commands.add_parser("profile-grant", allow_abbrev=False)
    command.add_argument("--project", required=True)
    command.add_argument("--ref", required=True)
    command.add_argument("--read", action="store_true")
    command.add_argument("--push", action="store_true")
    command.add_argument("--open-pr", action="store_true")
    command = commands.add_parser("backup", allow_abbrev=False)
    command.add_argument("--target", type=Path, required=True)
    command.add_argument("--keep", help="bundle name that pruning must not remove")
    command = commands.add_parser("verify-backup", allow_abbrev=False)
    command.add_argument("bundle", type=Path)
    command = commands.add_parser("restore", allow_abbrev=False)
    command.add_argument("bundle", type=Path)
    command.add_argument("--database-url")
    command.add_argument("--data-dir", type=Path, required=True)
    command = commands.add_parser("restore-rehearsed", allow_abbrev=False)
    command.add_argument("--database-url-file", type=Path, required=True)
    command = commands.add_parser("service-resume", allow_abbrev=False)
    command.add_argument(
        "--github-checked",
        action="store_true",
        help="sau khi khôi phục: đã xem các pull request trên GitHub, cho chạy tiếp",
    )
    commands.add_parser("retention", allow_abbrev=False)
    command = commands.add_parser("runtime-certify", allow_abbrev=False)
    command.add_argument("--report", type=Path, required=True)
    command = commands.add_parser("runtime-enable", allow_abbrev=False)
    command.add_argument("--profile", required=True)
    command.add_argument("--accept-terms", action="store_true")
    command.add_argument("--accept-exception", action="append", default=[])
    command = commands.add_parser("runtime-disable", allow_abbrev=False)
    command.add_argument("--profile", required=True)
    commands.add_parser("account-reset-box", allow_abbrev=False)
    command = commands.add_parser("account-add", allow_abbrev=False)
    command.add_argument("--provider", choices=("anthropic", "openai"), required=True)
    command.add_argument("--kind", choices=("api_key",), default="api_key")
    command.add_argument("--label", required=True)
    command = commands.add_parser("account-login", allow_abbrev=False)
    command.add_argument("--cli", choices=("codex", "claude"), default="codex")
    command.add_argument("--method", choices=("device", "browser"))
    command.add_argument("--account")
    command.add_argument("--label", required=True)
    command = commands.add_parser("account-revoke", allow_abbrev=False)
    command.add_argument("--account", required=True)
    for name in ("github-token-set", "github-token-remove"):
        command = commands.add_parser(name, allow_abbrev=False)
        command.add_argument("--project", required=True)
        command.add_argument("--ref", required=True)
    commands.add_parser("github-bootstrap-token-set", allow_abbrev=False)
    arguments = parser.parse_args(argv)
    if arguments.command == "runtime-enable" and not arguments.accept_terms:
        print("error: terms acceptance required", file=sys.stderr)
        return BAD_INPUT
    if arguments.command == "verify-backup":
        report = verify_backup(arguments.bundle)
        print(report.model_dump_json())
        return 0 if report.ok else 1
    if arguments.command == "restore":
        database_url = arguments.database_url or os.environ.get("YUCREW_RESTORE_DATABASE_URL")
        if not database_url:
            print("error: YUCREW_RESTORE_DATABASE_URL is missing or not valid", file=sys.stderr)
            return BAD_INPUT
        try:
            restore(arguments.bundle, database_url, arguments.data_dir)
        except SchemaRevisionMismatch as error:
            print(
                f"error: {error.code} bundle={error.bundle_revision} current={error.current_revision}",
                file=sys.stderr,
            )
            return 1
        except RestoreError:
            print(f"error: {RestoreError.code}", file=sys.stderr)
            return 1
        print("done", file=sys.stderr)
        return 0
    try:
        settings = Settings.from_env(os.environ)
    except ValueError as error:
        print(f"error: {failed_settings(error)} is missing or not valid", file=sys.stderr)
        return BAD_INPUT
    try:
        engine = make_engine(settings.database_url)
        try:
            if arguments.command == "password-login":
                password_login(engine, arguments.mode)
                return 0
            elif arguments.command == "baseline-import":
                digest, count = import_baseline(
                    engine,
                    BlobStore(settings.data_dir),
                    settings,
                    root=Path(__file__).resolve().parents[3],
                    docker=Docker(_install_id(settings.data_dir)) if shutil.which("docker") else None,
                    project_id=arguments.project,
                    request_key=arguments.request,
                    folder=arguments.folder,
                )
                print(f"{digest} {count}")
                return 0
            if arguments.command == "runtime-certify":
                certify(engine, arguments.report)
            elif arguments.command == "runtime-enable":
                set_enabled(
                    engine,
                    arguments.profile,
                    enabled=True,
                    accept_terms=arguments.accept_terms,
                    accept_exceptions=tuple(arguments.accept_exception),
                )
            elif arguments.command == "runtime-disable":
                set_enabled(engine, arguments.profile, enabled=False)
            elif arguments.command == "account-add":
                print(
                    add_account(
                        engine,
                        settings.data_dir,
                        arguments.provider,
                        arguments.label,
                        lambda: _ask_password(
                            "OpenAI API key: " if arguments.provider == "openai" else "Anthropic API key: ",
                            "Repeat key: ",
                            "the entries do not match",
                        ),
                    )
                )
                return 0
            elif arguments.command == "account-login":
                try:
                    binary = (
                        settings.claude_path
                        if arguments.cli == "claude"
                        else find_codex_binary(settings.codex_path)
                        if settings.codex_path
                        else None
                    )
                except ValueError:
                    raise OwnerError(BAD_INPUT, "codex binary not found") from None
                print(
                    login_account(
                        engine,
                        settings.data_dir,
                        binary,
                        arguments.label,
                        cli=arguments.cli,
                        **({"method": arguments.method} if arguments.method is not None else {}),
                        account_id=arguments.account,
                    )
                )
                return 0
            elif arguments.command == "account-reset-box":
                reset_box(engine, settings.data_dir)
            elif arguments.command == "account-revoke":
                revoke_account(engine, settings.data_dir, arguments.account)
            elif arguments.command == "github-bootstrap-token-set":
                print("Token permissions: repository creation; Administration write.", file=sys.stderr)
                set_bootstrap_token(
                    engine,
                    settings.data_dir,
                    lambda: _ask_password("GitHub token: ", "Repeat token: ", "the entries do not match"),
                )
            elif arguments.command == "github-token-set":
                print(
                    "Token permissions: this repository only; Contents read/write; Pull requests read/write.",
                    file=sys.stderr,
                )
                set_token(
                    engine,
                    settings.data_dir,
                    arguments.project,
                    arguments.ref,
                    lambda: _ask_password("GitHub token: ", "Repeat token: ", "the entries do not match"),
                )
            elif arguments.command == "github-token-remove":
                remove_token(engine, settings.data_dir, arguments.project, arguments.ref)
            elif arguments.command == "knowledge-import":
                counts = import_corpus(engine, arguments.corpus)
                print(f"added={counts.added} unchanged={counts.unchanged} skipped={counts.skipped}")
            elif arguments.command == "project-create":
                print(create_project(engine, arguments.name))
            elif arguments.command == "profile-grant":
                grant_profile(
                    engine,
                    arguments.project,
                    arguments.ref,
                    can_read=arguments.read,
                    can_push=arguments.push,
                    can_open_pr=arguments.open_pr,
                )
            elif arguments.command == "backup":
                bundle = create_backup(
                    settings, arguments.target, warn=lambda message: print(message, file=sys.stderr)
                )
                if not verify_backup(bundle).ok:
                    raise BackupError("backup verification failed")
                prune_bundles(arguments.target, now=datetime.now(UTC), keep=arguments.keep)
                print(bundle)
            elif arguments.command == "retention":
                print(json.dumps(run_retention(engine, settings, now=datetime.now(UTC))))
            elif arguments.command == "service-resume":
                resume_service(engine, settings, settings.data_dir, github_checked=arguments.github_checked)
            elif arguments.command == "restore-rehearsed":
                recorded, bundle, restored_at = record_rehearsal(engine, arguments.database_url_file)
                if recorded:
                    print(f"rehearsed bundle={bundle} restored_at={restored_at}")
                else:
                    print(f"already recorded bundle={bundle} restored_at={restored_at}")
            else:
                _COMMANDS[arguments.command](engine, arguments.recovery_file, _ask_password)
        finally:
            engine.dispose()
    except DesignRejected as error:
        print(f"error: {error.code}", file=sys.stderr)
        return 1
    except OwnerError as error:
        print(f"error: {error}", file=sys.stderr)
        return error.exit_code
    except BackupError as error:
        detail = str(error)
        if detail.startswith("blob verification failed for artifacts: "):
            ids = detail.removeprefix("blob verification failed for artifacts: ")
            print(f"error: {BackupError.code}: {ids}", file=sys.stderr)
        else:
            print(f"error: {BackupError.code}", file=sys.stderr)
        return 1
    except RehearsalError as error:
        print(f"error: {error.code}", file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        return 130
    except Exception as error:
        # Chỉ tên lớp lỗi: nội dung có thể chứa URL database.
        print(f"error: {type(error).__name__}", file=sys.stderr)
        return 1
    print("done", file=sys.stderr)
    return 0


if __name__ == "__main__":
    sys.exit(main())
