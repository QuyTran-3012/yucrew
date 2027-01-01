"""Bản chụp chỉ đọc dùng khi chuyển bản cài host."""

import os
import re
from pathlib import Path

from sqlalchemy import Connection, text
from sqlalchemy.engine import Engine

from aegisflow.admin.backup import run_tool, safe_database_url


class AdoptError(RuntimeError):
    pass


def present_name(key: str) -> str:
    """Bản cài trước khi đổi tên dùng tiền tố cũ; đọc cả hai, chỉ ghi tên mới."""
    old = "AEGISFLOW_"
    return "YUCREW_" + key.removeprefix(old) if key.startswith(old) else key


def read_config(path: Path) -> dict[str, str]:
    import stat

    from aegisflow.runtime.worker_container import _TOOLS, _VALUES

    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        with os.fdopen(fd) as handle:
            info = os.fstat(handle.fileno())
            if (
                not stat.S_ISREG(info.st_mode)
                or info.st_uid != os.getuid()
                or stat.S_IMODE(info.st_mode) not in (0o600, 0o644)
            ):
                raise AdoptError("adopt_config_invalid")
            lines = handle.read().splitlines()
    except (OSError, UnicodeError):
        raise AdoptError("adopt_config_invalid") from None
    values: dict[str, str] = {}
    for line in lines:
        if not line.strip() or line.startswith("#"):
            continue
        key, separator, value = line.partition("=")
        key = present_name(key)
        if not separator or not re.fullmatch(r"YUCREW_[A-Z_]+", key) or key in values:
            raise AdoptError("adopt_config_invalid")
        if key.removeprefix("YUCREW_") not in (_TOOLS | _VALUES) - {"DATA_DIR", "EXECUTION"}:
            raise AdoptError(f"adopt_config_unknown: {key}")
        values[key] = value
    imported_configuration(values, "simulated")
    return values


def imported_configuration(values: dict[str, str], execution: str) -> str:
    """Chỉ mang cấu hình worker hỗ trợ, không chép bí mật hoặc đường dẫn dữ liệu."""
    from aegisflow.api.secret_filter import find_secrets
    from aegisflow.runtime.worker_container import _TOOLS, _VALUES

    if execution not in {"simulated", "claude"}:
        raise AdoptError("adopt_config_invalid")
    supported = _TOOLS | _VALUES - {"DATA_DIR", "EXECUTION"}
    result = {"YUCREW_EXECUTION": execution}
    for key, value in values.items():
        if not key.startswith("YUCREW_") or key.removeprefix("YUCREW_") not in supported:
            continue
        if re.fullmatch(r"[a-zA-Z0-9_./:=,@+\-]+", value) is None or find_secrets(value.encode()):
            raise AdoptError("adopt_config_invalid")
        result[key] = value
    return "".join(f"{key}={value}\n" for key, value in sorted(result.items()))


def table_counts(connection: Connection) -> dict[str, int]:
    names = connection.execute(
        text("SELECT tablename FROM pg_tables WHERE schemaname = 'public' ORDER BY tablename")
    ).scalars()
    quote = connection.dialect.identifier_preparer.quote
    return {
        name: int(connection.execute(text(f"SELECT count(*) FROM public.{quote(name)}")).scalar_one())
        for name in names
    }


def dump_snapshot(engine: Engine, destination: Path) -> dict[str, int]:
    """Đếm và dump cùng snapshot, không thay đổi database nguồn."""
    safe_url, url = safe_database_url(engine.url.render_as_string(hide_password=False))
    try:
        descriptor = os.open(destination, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
    except FileExistsError:
        raise AdoptError("adopt_dump_exists") from None
    os.close(descriptor)
    try:
        with engine.connect().execution_options(isolation_level="REPEATABLE READ") as connection:
            with connection.begin():
                connection.execute(text("SET TRANSACTION READ ONLY"))
                snapshot = connection.scalar(text("SELECT pg_export_snapshot()"))
                counts = table_counts(connection)
                command = [
                    "pg_dump",
                    "--format=custom",
                    "--no-owner",
                    "--snapshot",
                    str(snapshot),
                    "--file",
                    str(destination),
                    "--dbname",
                    safe_url,
                ]
                if not run_tool(command, url, pgoptions="-c default_transaction_read_only=on"):
                    raise AdoptError("adopt_dump_failed")
        os.chmod(destination, 0o600)
        return counts
    except Exception:
        destination.unlink(missing_ok=True)
        raise


def blob_digests(data_dir: Path) -> dict[str, str]:
    """Tính digest từng blob mà không đi qua liên kết tượng trưng."""
    import hashlib
    import stat

    root = data_dir / "sha256"
    result: dict[str, str] = {}
    if not root.is_dir() or root.is_symlink():
        raise AdoptError("adopt_blobs_invalid")
    for prefix in root.iterdir():
        if prefix.is_symlink() or not prefix.is_dir():
            raise AdoptError("adopt_blobs_invalid")
        for path in prefix.iterdir():
            if len(path.name) != 64 or any(c not in "0123456789abcdef" for c in path.name):
                raise AdoptError("adopt_blobs_invalid")
            if prefix.name != path.name[:2]:
                raise AdoptError("adopt_blobs_invalid")
            try:
                descriptor = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
                with os.fdopen(descriptor, "rb") as handle:
                    if not stat.S_ISREG(os.fstat(handle.fileno()).st_mode):
                        raise AdoptError("adopt_blobs_invalid")
                    digest = hashlib.file_digest(handle, "sha256").hexdigest()
            except OSError:
                raise AdoptError("adopt_blobs_invalid") from None
            if digest != path.name:
                raise AdoptError("adopt_blob_corrupt")
            result[path.name] = digest
    return result


def verify_blobs(source: Path, destination: Path) -> None:
    if blob_digests(source) != blob_digests(destination):
        raise AdoptError("adopt_blobs_mismatch")


def read_source(old: Path) -> dict[str, str]:
    """Đọc KEY=VALUE như dữ liệu, không thực thi shell."""
    from sqlalchemy.engine import make_url
    from sqlalchemy.exc import ArgumentError

    values: dict[str, str] = {}
    for line in (old / "secrets/aegisflow.env").read_text().splitlines():
        if not line.strip() or line.startswith("#"):
            continue
        key, separator, value = line.partition("=")
        key = present_name(key)
        if not separator or not re.fullmatch(r"YUCREW_[A-Z_]+", key) or key in values:
            raise AdoptError("adopt_config_invalid")
        values[key] = value
    try:
        url = make_url(values["YUCREW_DATABASE_URL"])
        if url.drivername not in {"postgresql", "postgresql+psycopg"} or url.host != "127.0.0.1" or url.query:
            raise ValueError
        if values["YUCREW_DATA_DIR"] != str(old / "data") or values["YUCREW_KEY_FILE"] != str(
            old / "secrets/key"
        ):
            raise ValueError
    except (KeyError, ValueError, ArgumentError):
        raise AdoptError("adopt_config_invalid") from None
    return values


def preflight(connection: Connection, old: Path, home: Path) -> None:
    import shutil

    from alembic.script import ScriptDirectory

    from aegisflow.db.migrate import alembic_config
    from aegisflow.ops.store import try_worker_lock

    blobs = old / "data/sha256"
    for path in (blobs, *blobs.rglob("*")):
        info = path.lstat()
        if info.st_uid != os.getuid() or info.st_mode & 0o026:
            raise AdoptError("adopt_source_invalid")
    blob_digests(old / "data")
    if not try_worker_lock(connection):
        raise AdoptError("adopt_old_running")
    names = set(table_counts(connection))
    revision = (
        connection.scalar(text("SELECT version_num FROM alembic_version"))
        if "alembic_version" in names
        else None
    )
    scripts = ScriptDirectory.from_config(alembic_config(connection))
    ancestors = {entry.revision for entry in scripts.walk_revisions()}
    if revision is None or revision not in ancestors:
        raise AdoptError("adopt_schema_newer")
    checks = (
        ("stage_run", "status IN ('queued','running','waiting_approval')"),
        ("runtime_attempt", "closed_at IS NULL OR extinction IS DISTINCT FROM 'confirmed'"),
        ("preview", "closed_at IS NULL"),
        ("external_operation", "status IN ('intended','unknown')"),
        ("repository_operation", "status = 'running'"),
        ("runtime_account_draft", "state IN ('checking','saving')"),
        ("runtime_signin_session", "state IN ('starting','waiting','checking')"),
        ("runtime_account_save_intent", "state IN ('intended','file_written')"),
        ("github_token_draft", "state IN ('checking','saving')"),
    )
    for table, predicate in checks:
        if table in names and connection.scalar(
            text(f"SELECT EXISTS (SELECT 1 FROM {table} WHERE {predicate})")
        ):
            raise AdoptError("adopt_work_open")
    # Chừa thêm 5 GiB như doctor; không mở file đăng nhập.
    size = sum(p.lstat().st_size for p in old.rglob("*") if not p.is_symlink())
    database_size = int(connection.scalar(text("SELECT pg_database_size(current_database())")) or 0)
    disk = home
    while not disk.exists():
        disk = disk.parent
    if shutil.disk_usage(disk).free < 5 * 1024**3 + 2 * (size + database_size):
        raise AdoptError("adopt_disk")


def migrated_counts(connection: Connection, counts: dict[str, int]) -> dict[str, int]:
    """0026 thêm đúng một audit cho mỗi tài khoản setup_token bị thu hồi."""
    from alembic.script import ScriptDirectory

    from aegisflow.db.migrate import alembic_config

    scripts = ScriptDirectory.from_config(alembic_config(connection))
    revision = connection.scalar(text("SELECT version_num FROM alembic_version"))
    pending = {entry.revision for entry in scripts.iterate_revisions("head", revision)}
    expected = dict(counts)
    if "0026_drop_setup_token" not in pending or "runtime_account_draft" not in counts:
        return expected
    added = int(
        connection.scalar(
            text("""
        SELECT count(*) FROM runtime_account a WHERE a.status <> 'revoked' AND (
          a.kind = 'setup_token' OR (a.provider = 'anthropic' AND a.id IN (
            SELECT i.target_account_id FROM runtime_account_save_intent i
            JOIN runtime_account_draft d ON d.id=i.draft_id
            WHERE d.form->>'kind'='setup_token' AND
              (i.state IN ('intended','file_written') OR
               (i.state='failed' AND i.result_code='signin_required'))
          )))
    """)
        )
        or 0
    )
    expected["audit_log"] += added
    print(f"migration.0026.audit_added: {added}")
    return expected


def rewrite_paths(connection: Connection, old: Path, home: Path) -> None:
    """Quét bản đã restore; chỉ vị trí clone được đổi, chứng cứ giữ nguyên."""
    columns = connection.execute(
        text("""
        SELECT table_name,column_name,data_type FROM information_schema.columns
        WHERE table_schema='public' AND data_type IN ('text','character varying','jsonb','json')
        ORDER BY table_name,ordinal_position
    """)
    ).all()
    quote = connection.dialect.identifier_preparer.quote
    grouped: dict[str, list[str]] = {}
    for index, (table, column, _kind) in enumerate(columns):
        grouped.setdefault(table, []).append(
            f"CASE WHEN bool_or(strpos({quote(column)}::text,:old)>0) THEN {index} END"
        )
    # Một lần quét mỗi bảng, một lượt trao đổi cho toàn bộ vị trí.
    scans = tuple(
        f"SELECT array_remove(ARRAY[{','.join(terms)}]::integer[],NULL) FROM public.{quote(table)}"
        for table, terms in grouped.items()
    )
    found = connection.scalars(text(" UNION ALL ".join(scans)), {"old": str(old)}) if scans else ()
    matched = sorted(int(index) for row in found for index in row)
    for index in matched:
        table, column, _kind = columns[index]
        target = f"public.{quote(table)}"
        field = quote(column)
        location = (table, column) == ("repository_binding", "clone_path")
        if location:
            connection.execute(
                text(
                    f"UPDATE {target} SET {field}=:home || substring({field} FROM :start) "
                    f"WHERE {field}=:old OR starts_with({field},:prefix)"
                ),
                {"home": str(home), "start": len(str(old)) + 1, "old": str(old), "prefix": str(old) + "/"},
            )
        print(f"paths.{'rewritten' if location else 'preserved'}: {table}.{column}")


def copy_files(old: Path, home: Path) -> None:
    import shutil

    for name in ("clones", "github", "runtime", "sha256", "tmp"):
        shutil.copytree(old / "data" / name, home / "data" / name, symlinks=True)
    blobs = home / "data/sha256"
    for path in (blobs, *blobs.rglob("*")):
        if not path.is_symlink():
            path.chmod(0o700 if path.is_dir() else 0o600)
    shutil.copytree(old / "backups", home / "backups", symlinks=True, dirs_exist_ok=True)
    if (old / "login").exists():
        shutil.copytree(old / "login", home / "login", symlinks=True, dirs_exist_ok=True)
    else:
        (home / "login").mkdir(mode=0o700, exist_ok=True)
    shutil.copytree(old / "certification", home / "data/certification", symlinks=True)
    print("paths.rewritten: certification.directory")
    # Chỉ đổi đích liên kết, không mở nội dung file đăng nhập.
    for root in (home / "data", home / "login", home / "backups"):
        for path in root.rglob("*"):
            if not path.is_symlink():
                continue
            relative = path.relative_to(home)
            source = old / relative
            if path.is_relative_to(home / "data/certification"):
                source = old / "certification" / path.relative_to(home / "data/certification")
            link = os.readlink(path)
            destination = Path(os.path.abspath(source.parent / link))
            if not destination.is_relative_to(old):
                continue
            mapped = home / destination.relative_to(old)
            if destination.is_relative_to(old / "certification"):
                mapped = home / "data/certification" / destination.relative_to(old / "certification")
            if Path(os.path.abspath(path.parent / link)) != mapped:
                path.unlink()
                path.symlink_to(mapped)
                print("paths.rewritten: files.symlink")
    if (old / "github-token").exists():
        shutil.copyfile(old / "github-token", home / "github-token")
        (home / "github-token").chmod(0o600)
    shutil.copyfile(old / "secrets/owner-recovery", home / "secrets/owner-recovery")
    (home / "secrets/owner-recovery").chmod(0o600)
    verify_blobs(old / "data", home / "data")
    print("blobs.verified: yes")
    install = (home / ".aegisflow-home").read_text().strip()
    identity = home / "data/runtime/install-id.new"
    identity.unlink(missing_ok=True)
    identity.write_text(install + "\n")
    identity.replace(home / "data/runtime/install-id")
    # Git giữ các đường dẫn worktree ngoài thư mục .git.
    for path in (home / "data/clones").rglob("*"):
        if path.is_symlink() or not path.is_file():
            continue
        parts = path.relative_to(home / "data/clones").parts
        reference = path.name == ".git" or (
            path.name in {"gitdir", "commondir"} and parts[-4:-2] == (".git", "worktrees")
        )
        config = path.name in {"config", "config.worktree"} and ".git" in parts
        alternate = (
            ".git" in parts
            and path.name == "alternates"
            and path.parent.name == "info"
            and path.parent.parent.name == "objects"
        )
        if not (reference or config or alternate):
            continue
        content = path.read_text()
        if config:
            core = False
            lines = []
            for line in content.splitlines(keepends=True):
                if line.lstrip().startswith("["):
                    core = line.strip().lower() == "[core]"
                if core and re.match(r"\s*worktree\s*=", line, re.I):
                    line = line.replace(str(old) + "/", str(home) + "/")
                lines.append(line)
            rewritten = "".join(lines)
        else:
            rewritten = content.replace(str(old) + "/", str(home) + "/")
        if rewritten != content:
            path.write_text(rewritten)
            print(
                "paths.rewritten: clones.git-worktree"
                if reference
                else "paths.rewritten: clones.git-location"
            )


def prove_keys(connection: Connection, home: Path) -> None:
    """Kiểm từng loại hộp mã hóa trước khi vô hiệu hóa bản nháp."""
    from cryptography.hazmat.primitives.asymmetric.x25519 import X25519PrivateKey
    from sqlalchemy import select

    from aegisflow.db import tables as t
    from aegisflow.delivery.github_token import binding as github_binding
    from aegisflow.runtime import account_signin, accounts
    from aegisflow.runtime.sealed_box import WorkerBox

    # secrets/key là cờ quyền cũ; hộp thư dùng runtime/box.key riêng.
    if not (home / "secrets/key").read_bytes():
        print("key.install: no")
        raise AdoptError("adopt_key_mismatch")
    key_path = home / "data/runtime/box.key"
    box = object.__new__(WorkerBox)
    if os.path.lexists(key_path):
        try:
            descriptor = os.open(key_path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
            with os.fdopen(descriptor, "rb") as handle:
                box._private = X25519PrivateKey.from_private_bytes(handle.read(33))
        except (OSError, ValueError):
            print("key.runtime_box_key: no")
            raise AdoptError("adopt_key_mismatch") from None
        box.public_key = box._private.public_key().public_bytes_raw()
        import hashlib

        box.key_id = hashlib.sha256(box.public_key).hexdigest()
        for key in connection.execute(select(t.runtime_box_key)).mappings():
            ok = key["key_id"] == box.key_id and bytes(key["public_key"]) == box.public_key
            print(f"key.runtime_box_key: {'yes' if ok else 'no'}")
            if not ok:
                raise AdoptError("adopt_key_mismatch")
    kinds = (
        (t.runtime_account_draft, "credential_ciphertext", accounts.binding),
        (
            t.runtime_signin_session,
            "pasted_code_ciphertext",
            lambda row: account_signin._binding(row, row["encryption_key_id"]),
        ),
        (
            t.github_token_draft,
            "ciphertext",
            lambda row: github_binding(
                row["project_id"], row["profile_ref"], row["id"], row["key_id"], row["purpose"]
            ),
        ),
    )
    for table, column, binding in kinds:
        row = (
            connection.execute(select(table).where(table.c[column].is_not(None)).limit(1)).mappings().first()
        )
        if row is None:
            continue
        try:
            if not os.path.lexists(key_path):
                raise ValueError
            box.open(binding(row), bytes(row[column]))
        except Exception:
            print(f"key.{table.name}: no")
            raise AdoptError("adopt_key_mismatch") from None
        print(f"key.{table.name}: yes")


def mark(home: Path, phase: str) -> None:
    temporary = home / "adopt-state.tmp"
    temporary.write_text(phase + "\n")
    temporary.replace(home / "adopt-state")


def retain_adopted_credentials(connection: Connection, data: Path) -> None:
    import json

    from sqlalchemy import select, update

    from aegisflow.context.projection import mask_secrets
    from aegisflow.db import tables as t
    from aegisflow.delivery.credentials import credential_ref, token_modified_at
    from aegisflow.delivery.github_token import invalidate_restored_tokens
    from aegisflow.runtime.accounts import AccountError, _credential_present, invalidate_restored_accounts

    accounts = tuple(
        connection.execute(
            select(t.runtime_account).where(t.runtime_account.c.status != "revoked")
        ).mappings()
    )
    profiles = tuple(connection.execute(select(t.repository_profile)).mappings())
    present = set()
    for row in accounts:
        try:
            if _credential_present(data, row):
                present.add(row["id"])
        except (OSError, AccountError):
            pass
    tokens = {
        (row["project_id"], row["ref"])
        for row in profiles
        if token_modified_at(data, credential_ref(row["project_id"], row["ref"])) is not None
    }
    invalidate_restored_accounts(connection)
    invalidate_restored_tokens(connection)
    for row in accounts:
        if row["id"] in present:
            connection.execute(
                update(t.runtime_account)
                .where(t.runtime_account.c.id == row["id"])
                .values(needs_signin_at=row["needs_signin_at"], needs_signin_code=row["needs_signin_code"])
            )
        else:
            print(
                "signin.restored: "
                + json.dumps(mask_secrets(row["label"].encode()).decode(), ensure_ascii=True)
            )
    for row in profiles:
        if (row["project_id"], row["ref"]) in tokens:
            connection.execute(
                update(t.repository_profile)
                .where(
                    t.repository_profile.c.project_id == row["project_id"],
                    t.repository_profile.c.ref == row["ref"],
                )
                .values(
                    token_stored=row["token_stored"],
                    token_stored_at=row["token_stored_at"],
                    token_checked_at=row["token_checked_at"],
                    token_result=row["token_result"],
                )
            )
        elif row["token_stored"]:
            print(
                "github.signin_required: "
                + json.dumps(mask_secrets(row["ref"].encode()).decode(), ensure_ascii=True)
            )


def adopt(old: Path, home: Path, execution: str, config: Path | None = None) -> None:
    from sqlalchemy import insert as sql_insert
    from sqlalchemy.dialects.postgresql import insert

    from aegisflow.api.sessions import revoke, utcnow
    from aegisflow.db import tables as t
    from aegisflow.db.engine import make_engine
    from aegisflow.db.migrate import migrate

    values = read_source(old)
    if config is not None:
        values.update(read_config(config))
    configuration = imported_configuration(values, execution)
    source = make_engine(values["YUCREW_DATABASE_URL"])
    target_url = (home / "secrets/database-url").read_text().strip()
    target = make_engine(target_url)
    try:
        mark(home, "preflight")
        with source.connect() as connection:
            connection.execute(text("SET TRANSACTION READ ONLY"))
            preflight(connection, old, home)
            # Giữ khóa chặn claim worker đến khi chụp xong.
            with target.connect() as destination:
                if table_counts(destination):
                    raise AdoptError("adopt_target_not_empty")
            mark(home, "dump")
            staging = home / "adopt.tmp"
            staging.mkdir(mode=0o700)
            counts = dump_snapshot(source, staging / "database.dump")
        mark(home, "restore")
        safe_url, url = safe_database_url(target_url)
        if not run_tool(
            [
                "pg_restore",
                "--exit-on-error",
                "--single-transaction",
                "--no-owner",
                "--dbname",
                safe_url,
                str(staging / "database.dump"),
            ],
            url,
        ):
            raise AdoptError("adopt_restore_failed")
        with target.begin() as connection:
            if table_counts(connection) != counts:
                raise AdoptError("adopt_counts_mismatch")
            expected = migrated_counts(connection, counts)
            mark(home, "migrate")
            migrate(connection)
            migrated = table_counts(connection)
            if any(migrated.get(name) != count for name, count in expected.items()):
                raise AdoptError("adopt_counts_mismatch")
            print(f"tables.verified: {len(counts)}")
        mark(home, "copy")
        copy_files(old, home)
        (home / "config").write_text(configuration)
        (home / "config").chmod(0o600)
        with target.begin() as connection:
            from aegisflow.admin.restore import requeue_restored_graphs

            requeue_restored_graphs(connection)
            rewrite_paths(connection, old, home)
            mark(home, "keys")
            prove_keys(connection, home)
            retain_adopted_credentials(connection, home / "data")
            now = utcnow()
            revoke(connection, now)
            connection.execute(
                sql_insert(t.audit_log).values(
                    actor_id=None,
                    project_id=None,
                    action="backup.restore",
                    detail={"source": "host", "countsVerified": True},
                    at=now,
                )
            )
            connection.execute(
                insert(t.service_state)
                .values(singleton=True, paused=True, pause_reason="restored")
                .on_conflict_do_update(
                    index_elements=[t.service_state.c.singleton],
                    set_={"paused": True, "pause_reason": "restored"},
                )
            )
        mark(home, "restored")
    finally:
        source.dispose()
        target.dispose()


def main() -> None:
    import argparse
    import sys

    parser = argparse.ArgumentParser()
    parser.add_argument("--old", type=Path, required=True)
    parser.add_argument("--home", type=Path, required=True)
    parser.add_argument("--preflight", action="store_true")
    parser.add_argument("--execution", choices=("simulated", "claude"), default="simulated")
    parser.add_argument("--config", type=Path)
    args = parser.parse_args()
    try:
        if args.preflight:
            from aegisflow.db.engine import make_engine

            values = read_source(args.old)
            if args.config is not None:
                values.update(read_config(args.config))
            imported_configuration(values, args.execution)
            source = make_engine(values["YUCREW_DATABASE_URL"])
            try:
                with source.connect() as connection:
                    connection.execute(text("SET TRANSACTION READ ONLY"))
                    preflight(connection, args.old, args.home)
            finally:
                source.dispose()
        else:
            adopt(args.old, args.home, args.execution, args.config)
    except AdoptError as error:
        print(str(error), file=sys.stderr)
        raise SystemExit(1) from None
    except Exception:
        print("adopt_failed", file=sys.stderr)
        raise SystemExit(1) from None


if __name__ == "__main__":
    main()
