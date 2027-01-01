"""Quản lý token GitHub theo profile repository."""

from collections.abc import Callable
from contextlib import nullcontext
from pathlib import Path

from sqlalchemy import Engine, func, insert, select, update

from aegisflow.admin.owner import BAD_INPUT, OwnerError
from aegisflow.db.tables import audit_log, bootstrap_token, owner_credential, repository_profile
from aegisflow.delivery.credentials import (
    CredentialRejected,
    credential_ref,
    read_token,
    remove_token_file,
    save_token,
)
from aegisflow.delivery.token_lock import profile_lock


def _credential(engine: Engine, project: str, ref: str) -> str:
    with engine.connect() as conn:
        exists = conn.scalar(
            select(repository_profile.c.ref).where(
                repository_profile.c.project_id == project, repository_profile.c.ref == ref
            )
        )
    if exists is None:
        raise OwnerError(BAD_INPUT, "repository profile not found")
    return credential_ref(project, ref)


def set_token(engine: Engine, data_dir: Path, project: str, ref: str, ask: Callable[[], str]) -> None:
    with profile_lock(engine, project, ref):
        _set_token(engine, data_dir, project, ref, ask)


def _set_token(engine: Engine, data_dir: Path, project: str, ref: str, ask: Callable[[], str]) -> None:
    credential = _credential(engine, project, ref)
    path = data_dir / "github" / credential / "token"
    previous = read_token(data_dir, credential) if path.exists() else None
    token = ask()
    try:
        save_token(data_dir, credential, token)
    except CredentialRejected as error:
        raise OwnerError(BAD_INPUT, f"token not saved: {error.code}") from None
    try:
        with engine.begin() as conn:
            conn.execute(
                update(repository_profile)
                .where(repository_profile.c.project_id == project, repository_profile.c.ref == ref)
                .values(
                    token_stored=True,
                    token_stored_at=func.clock_timestamp(),
                    revision=repository_profile.c.revision + 1,
                )
            )
            conn.execute(
                insert(audit_log).values(action="github.token.set", detail={"project": project, "ref": ref})
            )
    except BaseException:
        if previous is None:
            path.unlink(missing_ok=True)
        else:
            save_token(data_dir, credential, previous)
        raise


def remove_token(engine: Engine, data_dir: Path, project: str, ref: str, *, locked: bool = False) -> None:
    with nullcontext() if locked else profile_lock(engine, project, ref):
        credential = _credential(engine, project, ref)
        remove_token_file(data_dir, credential)
        with engine.begin() as conn:
            conn.execute(
                update(repository_profile)
                .where(repository_profile.c.project_id == project, repository_profile.c.ref == ref)
                .values(
                    token_stored=False,
                    token_stored_at=None,
                    token_result="removed",
                    revision=repository_profile.c.revision + 1,
                )
            )
            conn.execute(
                insert(audit_log).values(
                    action="github.token.remove", detail={"project": project, "ref": ref}
                )
            )


def set_bootstrap_token(engine: Engine, data_dir: Path, ask: Callable[[], str]) -> None:
    """Chủ sở hữu cấp riêng token tạo kho, không dùng profile project."""
    from aegisflow.delivery.github_token import BOOTSTRAP_OWNER

    with profile_lock(engine, BOOTSTRAP_OWNER, "bootstrap"):
        _set_bootstrap_token_locked(engine, data_dir, ask)


def _set_bootstrap_token_locked(engine: Engine, data_dir: Path, ask: Callable[[], str]) -> None:
    path = data_dir / "github/bootstrap/token"
    previous = read_token(data_dir, "bootstrap") if path.exists() else None
    try:
        save_token(data_dir, "bootstrap", ask())
    except CredentialRejected as error:
        raise OwnerError(BAD_INPUT, f"token not saved: {error.code}") from None
    try:
        with engine.begin() as conn:
            actor_id = conn.scalar(select(owner_credential.c.actor_id))
            from sqlalchemy.dialects.postgresql import insert as pg_insert

            statement = pg_insert(bootstrap_token).values(
                id="bootstrap",
                stored=True,
                stored_at=func.clock_timestamp(),
                result_code="not_checked",
                revision=1,
            )
            conn.execute(
                statement.on_conflict_do_update(
                    index_elements=[bootstrap_token.c.id],
                    set_={
                        "stored": True,
                        "stored_at": func.clock_timestamp(),
                        "checked_at": None,
                        "result_code": "not_checked",
                        "permissions": None,
                        "revision": bootstrap_token.c.revision + 1,
                    },
                )
            )
            conn.execute(
                insert(audit_log).values(actor_id=actor_id, action="github.bootstrap.token.set", detail={})
            )
    except BaseException:
        if previous is None:
            path.unlink(missing_ok=True)
        else:
            save_token(data_dir, "bootstrap", previous)
        raise
