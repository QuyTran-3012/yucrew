"""Cấp quyền profile và thu hồi kết quả kiểm tra cũ."""

import unicodedata

from sqlalchemy import Engine, insert, select, update
from sqlalchemy.dialects.postgresql import insert as pg_insert

from aegisflow.admin.owner import BAD_INPUT, NO_OWNER, OwnerError
from aegisflow.context.projection import mask_secrets
from aegisflow.db.tables import audit_log, owner_credential, project, repository_binding, repository_profile
from aegisflow.delivery.credentials import _valid_token


def valid_profile_ref(ref: str) -> bool:
    if not ref.strip() or len(ref) > 100 or any(unicodedata.category(char) == "Cc" for char in ref):
        return False
    try:
        raw = ref.encode()
    except UnicodeError:
        return False
    return not _valid_token(ref) and mask_secrets(raw) == raw


def grant_profile(
    engine: Engine, project_id: str, ref: str, *, can_read: bool, can_push: bool, can_open_pr: bool
) -> None:
    if not valid_profile_ref(ref):
        raise OwnerError(BAD_INPUT, "invalid profile reference")
    flags = {"can_read": can_read, "can_push": can_push, "can_open_pr": can_open_pr}
    with engine.begin() as conn:
        owner = conn.scalar(select(owner_credential.c.actor_id))
        if owner is None:
            raise OwnerError(NO_OWNER, "there is no owner yet")
        if (
            "\x00" in project_id
            or conn.scalar(select(project.c.id).where(project.c.id == project_id)) is None
        ):
            raise OwnerError(BAD_INPUT, "project not found")
        rows = conn.execute(
            select(repository_binding)
            .where(
                repository_binding.c.project_id == project_id,
                repository_binding.c.profile_ref == ref,
                repository_binding.c.archived_at.is_(None),
            )
            .order_by(repository_binding.c.id)
            .with_for_update()
        ).all()
        existing = conn.execute(
            select(repository_profile)
            .where(repository_profile.c.project_id == project_id, repository_profile.c.ref == ref)
            .with_for_update()
        ).first()
        changed = existing is not None and any(
            existing._mapping[key] != value for key, value in flags.items()
        )
        statement = pg_insert(repository_profile).values(project_id=project_id, ref=ref, **flags)
        conn.execute(
            statement.on_conflict_do_update(
                index_elements=["project_id", "ref"],
                set_=flags | {"revision": repository_profile.c.revision + 1},
            )
        )
        if changed:
            for row in rows:
                conn.execute(
                    update(repository_binding)
                    .where(repository_binding.c.project_id == project_id, repository_binding.c.id == row.id)
                    .values(
                        permissions={"can_read": None, "can_push": None, "can_open_pr": None},
                        permission_revision=repository_binding.c.permission_revision + 1,
                        epoch=repository_binding.c.epoch + 1,
                        revision=repository_binding.c.revision + 1,
                    )
                )
        conn.execute(
            insert(audit_log).values(
                actor_id=owner, project_id=project_id, action="profile.grant", detail={"ref": ref, **flags}
            )
        )
