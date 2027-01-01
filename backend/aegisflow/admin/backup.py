"""Sao lưu PostgreSQL và blob theo cùng một snapshot."""

import hashlib
import json
import os
import re
import shutil
import subprocess
import tomllib
import uuid
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from pydantic import Field
from sqlalchemy import text
from sqlalchemy.engine import URL, make_url

from aegisflow.api.blobs import BlobStore, blob_references, lock_blobs
from aegisflow.contracts.base import Contract
from aegisflow.db.engine import make_engine
from aegisflow.settings import Settings

_BUNDLE = "aegisflow-"


class BackupError(RuntimeError):
    code = "backup_failed"


class RestoreReport(Contract):
    ok: bool
    missing: tuple[str, ...]
    corrupt: tuple[str, ...]
    schema_revision: str = Field(min_length=1)


def safe_database_url(value: str) -> tuple[str, URL]:
    url = make_url(value)
    query = {key: value for key, value in url.query.items() if key != "password"}
    safe = url._replace(drivername="postgresql", password=None, query=query).render_as_string(
        hide_password=False
    )
    return safe, url


def _escaped(value: str) -> str:
    return value.replace("\\", "\\\\").replace(":", "\\:")


def run_tool(command: list[str], url: URL, *, pgoptions: str | None = None) -> bool:
    """Chạy công cụ PostgreSQL. File mật khẩu chỉ nằm trong bộ nhớ, nên bị kill cũng không để lại gì."""
    query_password = url.query.get("password")
    password = str(query_password if query_password is not None else (url.password or ""))
    fields = (url.host or "localhost", str(url.port or 5432), url.database or "*", url.username or "*")
    descriptor = os.memfd_create("aegisflow-pgpass")
    try:
        os.fchmod(descriptor, 0o600)
        line = ":".join((fields[0], fields[1], _escaped(fields[2]), _escaped(fields[3]), _escaped(password)))
        os.write(descriptor, f"{line}\n".encode())
        environment = {key: value for key, value in os.environ.items() if key != "PGPASSWORD"}
        if pgoptions is not None:
            environment["PGOPTIONS"] = pgoptions
        environment["PGPASSFILE"] = f"/proc/self/fd/{descriptor}"
        result = subprocess.run(
            command, env=environment, capture_output=True, check=False, pass_fds=(descriptor,)
        )
    finally:
        os.close(descriptor)
    return result.returncode == 0


def _run_dump(database_url: str, snapshot: str, destination: Path) -> None:
    safe_url, url = safe_database_url(database_url)
    command = [
        "pg_dump",
        "--format=custom",
        "--no-owner",
        *(
            f"--exclude-table-data=public.{name}"
            for name in (
                "runtime_box_key",
                "github_token_draft",
                "runtime_account_draft",
                "runtime_signin_session",
                "runtime_account_save_intent",
            )
        ),
        "--snapshot",
        snapshot,
        "--file",
        str(destination),
        "--dbname",
        safe_url,
    ]
    if not run_tool(command, url):
        raise BackupError("pg_dump failed")
    try:
        os.chmod(destination, 0o600)
        with destination.open("rb") as handle:
            os.fsync(handle.fileno())
    except OSError as error:
        raise BackupError("database dump is unavailable") from error


def _fsync_directory(path: Path) -> None:
    descriptor = os.open(path, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        os.fsync(descriptor)
    finally:
        os.close(descriptor)


def _write_private(path: Path, content: bytes) -> None:
    descriptor = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    try:
        os.fchmod(descriptor, 0o600)
        with os.fdopen(descriptor, "wb") as handle:
            handle.write(content)
            handle.flush()
            os.fsync(handle.fileno())
    except BaseException:
        path.unlink(missing_ok=True)
        raise


def copy_blob_verified(source: BlobStore, digest: str, destination: Path, expected_size: int | None) -> None:
    destination.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    destination.parent.parent.chmod(0o700)
    destination.parent.chmod(0o700)
    descriptor = os.open(destination, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    digestor = hashlib.sha256()
    size = 0
    try:
        with source.open(digest) as input_file, os.fdopen(descriptor, "wb") as output_file:
            for chunk in iter(lambda: input_file.read(65536), b""):
                digestor.update(chunk)
                size += len(chunk)
                output_file.write(chunk)
            if (expected_size is not None and size != expected_size) or digestor.hexdigest() != digest:
                raise BackupError("blob verification failed")
            output_file.flush()
            os.fsync(output_file.fileno())
        _fsync_directory(destination.parent)
        _fsync_directory(destination.parent.parent)
    except BaseException:
        destination.unlink(missing_ok=True)
        raise


def _file_digest(path: Path) -> tuple[int, str]:
    digest = hashlib.sha256()
    size = 0
    with path.open("rb") as handle:
        while chunk := handle.read(65536):
            digest.update(chunk)
            size += len(chunk)
    return size, digest.hexdigest()


def schema_head() -> str:
    from alembic.config import Config
    from alembic.script import ScriptDirectory

    config = Config()
    config.set_main_option("script_location", str(Path(__file__).parents[1] / "db" / "migrations"))
    head = ScriptDirectory.from_config(config).get_current_head()
    if head is None:
        raise BackupError("migration head is missing")
    return head


def _canonical_manifest(manifest: dict[str, Any]) -> bytes:
    fields = {key: value for key, value in manifest.items() if key != "digest"}
    return json.dumps(fields, sort_keys=True, separators=(",", ":"), ensure_ascii=True).encode()


def _manifest(bundle: Path) -> dict[str, Any]:
    try:
        value = json.loads((bundle / "manifest.json").read_text(encoding="utf-8"))
        if not isinstance(value, dict) or not isinstance(value.get("artifacts"), list):
            raise ValueError
        return value
    except (OSError, UnicodeError, ValueError, TypeError, json.JSONDecodeError) as error:
        raise ValueError("invalid backup manifest") from error


def product_version() -> str | None:
    """Đọc từ pyproject: image không cài gói `aegisflow`, nên metadata của gói không có ở đó."""
    try:
        path = Path(__file__).parents[2] / "pyproject.toml"
        return str(tomllib.loads(path.read_text(encoding="utf-8"))["project"]["version"])
    except (OSError, ValueError, KeyError):
        return None


def create_backup(settings: Settings, target: Path, warn: Callable[[str], None] | None = None) -> Path:
    target.mkdir(parents=True, exist_ok=True, mode=0o700)
    settings.data_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
    if target.stat().st_dev == settings.data_dir.stat().st_dev:
        if warn is not None:
            warn("warning: backup target shares a filesystem with the blob store")
    final = target / f"{_BUNDLE}{datetime.now(UTC).strftime('%Y%m%dT%H%M%SZ')}"
    if final.exists():
        raise BackupError("backup bundle already exists")
    partial = target / f".partial-{uuid.uuid4().hex}"
    partial.mkdir(mode=0o700)
    engine = make_engine(settings.database_url)
    completed = False
    try:
        connection = engine.connect().execution_options(isolation_level="REPEATABLE READ")
        try:
            with connection.begin():
                lock_blobs(connection, shared=True)
                snapshot = connection.scalar(text("SELECT pg_export_snapshot()"))
                rows = blob_references(connection)
                dump = partial / "database.dump"
                _run_dump(settings.database_url, str(snapshot), dump)
                blob_store = BlobStore(settings.data_dir)
                (partial / "blobs").mkdir(mode=0o700)
                copied: set[str] = set()
                failures: set[str] = set()
                sizes: dict[str, int] = {}
                for row in rows:
                    if row["blob_sha256"] in copied:
                        continue
                    try:
                        copy_blob_verified(
                            blob_store,
                            row["blob_sha256"],
                            partial / "blobs" / "sha256" / row["blob_sha256"][:2] / row["blob_sha256"],
                            row["size_bytes"],
                        )
                        copied.add(row["blob_sha256"])
                        sizes[row["blob_sha256"]] = (
                            (partial / "blobs" / "sha256" / row["blob_sha256"][:2] / row["blob_sha256"])
                            .stat()
                            .st_size
                        )
                    except Exception:
                        failures.update(
                            str(other["id"]) for other in rows if other["blob_sha256"] == row["blob_sha256"]
                        )
                for row in rows:
                    if row["size_bytes"] is not None and sizes.get(row["blob_sha256"]) != row["size_bytes"]:
                        failures.add(str(row["id"]))
                if failures:
                    raise BackupError("blob verification failed for artifacts: " + ",".join(sorted(failures)))
                revision = connection.scalar(text("SELECT version_num FROM alembic_version")) or "base"
                dump_size, dump_digest = _file_digest(dump)
                manifest = {
                    "created_at": datetime.now(UTC).isoformat().replace("+00:00", "Z"),
                    "product_version": product_version(),
                    "schema_revision": revision,
                    "dump_sha256": dump_digest,
                    "dump_size": dump_size,
                    "artifacts": [dict(row) | {"size_bytes": sizes[row["blob_sha256"]]} for row in rows],
                }
                manifest["digest"] = hashlib.sha256(_canonical_manifest(manifest)).hexdigest()
                _write_private(
                    partial / "manifest.json",
                    json.dumps(manifest, sort_keys=True, separators=(",", ":")).encode(),
                )
                _fsync_directory(partial / "blobs" / "sha256") if (
                    partial / "blobs" / "sha256"
                ).exists() else None
                _fsync_directory(partial)
                completed = True
        finally:
            connection.close()
    except BackupError:
        raise
    except Exception as error:
        raise BackupError("backup failed") from error
    finally:
        engine.dispose()
        if not completed and partial.exists():
            for path in sorted(partial.rglob("*"), reverse=True):
                if path.is_file() or path.is_symlink():
                    path.unlink(missing_ok=True)
                elif path.is_dir():
                    path.rmdir()
            partial.rmdir()
    os.replace(partial, final)
    _fsync_directory(target)
    return final


def list_backups(target: Path) -> tuple[Path, ...]:
    if not target.is_dir():
        return ()
    result = []
    for path in target.iterdir():
        if not path.is_dir() or not path.name.startswith(_BUNDLE) or not path.name.endswith("Z"):
            continue
        if (
            (path / "database.dump").is_file()
            and (path / "manifest.json").is_file()
            and (path / "blobs").is_dir()
        ):
            result.append(path)
    return tuple(sorted(result, key=lambda path: path.name))


def verify_backup(bundle: Path) -> RestoreReport:
    try:
        manifest = _manifest(bundle)
        revision = str(manifest["schema_revision"])
        digest = manifest.get("digest")
        if not isinstance(digest, str) or hashlib.sha256(_canonical_manifest(manifest)).hexdigest() != digest:
            return RestoreReport(ok=False, missing=(), corrupt=(), schema_revision=revision)
        dump = bundle / "database.dump"
        dump_size, dump_digest = _file_digest(dump)
        valid_dump = dump_size == manifest["dump_size"] and dump_digest == manifest["dump_sha256"]
        missing: list[str] = []
        corrupt: list[str] = []
        for row in manifest["artifacts"]:
            artifact_id = str(row["id"])
            digest = str(row["blob_sha256"])
            path = bundle / "blobs" / "sha256" / digest[:2] / digest
            if not path.is_file():
                missing.append(artifact_id)
                continue
            size, actual = _file_digest(path)
            if size != row["size_bytes"] or actual != digest:
                corrupt.append(artifact_id)
        return RestoreReport(
            ok=valid_dump and not missing and not corrupt,
            missing=tuple(sorted(set(missing))),
            corrupt=tuple(sorted(set(corrupt))),
            schema_revision=revision,
        )
    except Exception:
        return RestoreReport(ok=False, missing=(), corrupt=(), schema_revision="unknown")


def prune_bundles(target: Path, *, now: datetime, keep: str | None = None) -> None:
    """Giữ bản mới nhất theo ngày và tuần, cùng bản `keep` đang được khôi phục; không đi theo liên kết."""
    if not target.is_dir() or target.is_symlink():
        return
    bundles: list[tuple[datetime, Path]] = []
    for path in target.iterdir():
        if path.is_symlink() or not path.is_dir():
            continue
        if re.fullmatch(r"\.partial-[0-9a-f]{32}", path.name):
            if path.stat().st_mtime < (now - timedelta(days=1)).timestamp():
                shutil.rmtree(path)
            continue
        if not re.fullmatch(r"aegisflow-\d{8}T\d{6}Z", path.name):
            continue
        try:
            stamp = datetime.strptime(path.name.removeprefix(_BUNDLE), "%Y%m%dT%H%M%SZ").replace(tzinfo=UTC)
        except ValueError:
            continue
        if any((path / name).is_symlink() for name in ("database.dump", "manifest.json", "blobs")):
            continue
        if (
            (path / "database.dump").is_file()
            and (path / "manifest.json").is_file()
            and (path / "blobs").is_dir()
        ):
            bundles.append((stamp, path))
    bundles.sort(reverse=True)
    days = sorted({stamp.date() for stamp, _ in bundles}, reverse=True)[:7]
    weeks = sorted({stamp.isocalendar()[:2] for stamp, _ in bundles}, reverse=True)[:4]
    kept: set[Path] = set()
    for day in days:
        kept.add(next(path for stamp, path in bundles if stamp.date() == day))
    for week in weeks:
        kept.add(next(path for stamp, path in bundles if stamp.isocalendar()[:2] == week))
    for _, path in bundles:
        if path not in kept and path.name != keep:
            shutil.rmtree(path)
