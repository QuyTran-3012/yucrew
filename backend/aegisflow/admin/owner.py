"""Cấp chủ sở hữu đầu tiên và khôi phục. Mã khôi phục chỉ nằm trong file, DB giữ hash Argon2."""

import os
import secrets
import uuid
from collections.abc import Callable
from pathlib import Path

from argon2 import PasswordHasher
from argon2.exceptions import InvalidHashError, VerificationError
from sqlalchemy import Connection, Engine, insert, select, text, update

from aegisflow.api.sessions import lock_throttle, revoke, utcnow
from aegisflow.db.tables import (
    actor,
    audit_log,
    login_throttle,
    owner_credential,
    project,
    project_member,
    stream_counter,
)

MIN_PASSWORD = 12
MAX_PASSWORD = 1024  # bằng giới hạn của POST /api/v1/session

UNKNOWN_OUTCOME = 1
BAD_INPUT = 2
OWNER_EXISTS = 3
BAD_RECOVERY = 4
NO_OWNER = 3  # project-create trên máy chưa owner-init


class OwnerError(Exception):
    def __init__(self, exit_code: int, message: str) -> None:
        super().__init__(message)
        self.exit_code = exit_code


AskPassword = Callable[[], str]


def _checked(password: str) -> str:
    if not MIN_PASSWORD <= len(password) <= MAX_PASSWORD:
        raise OwnerError(BAD_INPUT, f"password must have {MIN_PASSWORD} to {MAX_PASSWORD} characters")
    return password


def _create_private(path: Path, content: str) -> None:
    """Tạo file mới quyền 0600 và ghi xuống đĩa. Từ chối file hay symlink đã có."""
    try:
        descriptor = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    except OSError as error:
        raise OwnerError(BAD_INPUT, f"cannot create the recovery file: {error.strerror}") from None
    try:
        with os.fdopen(descriptor, "w") as file:
            os.fchmod(descriptor, 0o600)
            file.write(content)
            file.flush()
            os.fsync(descriptor)
        # Tên file nằm trong thư mục: không fsync thư mục thì mất điện có thể mất cả file.
        directory = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY)
        try:
            os.fsync(directory)
        finally:
            os.close(directory)
    except BaseException:
        path.unlink(missing_ok=True)
        raise


def init_owner(engine: Engine, recovery_file: Path, ask_password: AskPassword) -> None:
    exists = select(owner_credential.c.actor_id)
    taken = OwnerError(OWNER_EXISTS, "an owner already exists")
    with engine.connect() as conn:
        if conn.execute(exists).first():
            raise taken
    if os.path.lexists(recovery_file) or not recovery_file.parent.is_dir():
        raise OwnerError(BAD_INPUT, "the recovery file must be a new file in an existing directory")
    password = _checked(ask_password())
    code = secrets.token_urlsafe(32)
    hasher = PasswordHasher()
    hashes = {"password_hash": hasher.hash(password), "recovery_hash": hasher.hash(code)}
    _create_private(recovery_file, code + "\n")
    committing = False
    try:
        with engine.begin() as conn:
            # Chưa có hàng singleton để khóa, nên khóa bảng: tiến trình thứ hai đợi rồi thấy đã có chủ.
            conn.execute(text(f"LOCK TABLE {owner_credential.name} IN EXCLUSIVE MODE"))
            if conn.execute(exists).first():
                raise taken
            actor_id = uuid.uuid4().hex
            conn.execute(insert(actor).values(id=actor_id, kind="owner", name="owner"))
            conn.execute(insert(owner_credential).values(actor_id=actor_id, **hashes))
            conn.execute(insert(audit_log).values(actor_id=actor_id, action="owner.init", detail={}))
            committing = True
    except BaseException as error:
        if not committing:
            recovery_file.unlink(missing_ok=True)
        elif isinstance(error, Exception):
            # Lỗi lúc commit thì không biết đã ghi chưa: giữ file, vì có thể đó là bản mã duy nhất.
            raise OwnerError(
                UNKNOWN_OUTCOME,
                f"the outcome is unknown: keep {recovery_file}, then run owner-init again with a "
                "new --recovery-file path (exit 3 then means the owner exists)",
            ) from None
        raise


def _matches(hashed: str, code: bytes) -> bool:
    try:
        return PasswordHasher().verify(hashed, code)
    except (VerificationError, InvalidHashError):
        return False


def recover_owner(engine: Engine, recovery_file: Path, ask_password: AskPassword) -> None:
    refused = OwnerError(BAD_RECOVERY, "the recovery material is missing or wrong")
    try:
        with recovery_file.open("rb") as file:
            code = file.read(1024).strip()
    except OSError:
        raise refused from None
    with engine.connect() as conn:
        owner = conn.execute(select(owner_credential)).first()
    if owner is None or not _matches(owner.recovery_hash, code):
        raise refused
    password_hash = PasswordHasher().hash(_checked(ask_password()))
    with engine.begin() as conn:
        lock_throttle(conn)  # cùng thứ tự khóa với login
        owner = conn.execute(select(owner_credential).with_for_update()).one()
        if not _matches(owner.recovery_hash, code):
            raise refused
        now = utcnow()
        conn.execute(update(owner_credential).values(password_hash=password_hash, updated_at=now))
        revoked = revoke(conn, now)
        conn.execute(update(login_throttle).values(failures=0, blocked_until=None))
        conn.execute(
            insert(audit_log).values(
                actor_id=owner.actor_id,
                action="owner.recover",
                detail={"sessions_revoked": revoked},
                at=now,
            )
        )


def create_project(engine: Engine, name: str) -> str:
    """Tạo project của chủ sở hữu, kèm bộ đếm event và audit. Trả project_id."""
    name = name.strip()
    if not name:
        raise OwnerError(BAD_INPUT, "the project name must not be blank")
    with engine.begin() as conn:
        owner_id = conn.scalar(select(owner_credential.c.actor_id))
        if owner_id is None:
            raise OwnerError(NO_OWNER, "there is no owner yet, run owner-init first")
        return create_project_rows(conn, name, owner_id)


def create_project_rows(conn: Connection, name: str, owner_id: str) -> str:
    """Ghi project, thành viên, bộ đếm và audit trong giao dịch của bên gọi."""
    project_id = uuid.uuid4().hex
    conn.execute(insert(project).values(id=project_id, name=name))
    conn.execute(insert(project_member).values(project_id=project_id, actor_id=owner_id))
    conn.execute(insert(stream_counter).values(project_id=project_id))
    conn.execute(
        insert(audit_log).values(actor_id=owner_id, project_id=project_id, action="project.create", detail={})
    )
    return project_id
