"""Khóa profile rồi các repository, không giữ khóa hàng khi chạm file."""

from contextlib import ExitStack, contextmanager

from sqlalchemy import select

from aegisflow.admin.owner import BAD_INPUT, OwnerError
from aegisflow.db.tables import repository_binding
from aegisflow.delivery.locks import repository_lock


@contextmanager
def profile_lock(engine, project, ref, *, wait: bool = False):
    with ExitStack() as stack:
        if not stack.enter_context(repository_lock(engine, "github-token:" + project + ":" + ref, wait=wait)):
            raise OwnerError(BAD_INPUT, "profile_busy")
        with engine.connect() as conn:
            ids = conn.scalars(
                select(repository_binding.c.id)
                .where(
                    repository_binding.c.project_id == project,
                    repository_binding.c.profile_ref == ref,
                    repository_binding.c.archived_at.is_(None),
                )
                .order_by(repository_binding.c.id)
            ).all()
        for identity in ids:
            if not stack.enter_context(repository_lock(engine, identity, wait=wait)):
                raise OwnerError(BAD_INPUT, "profile_busy")
        yield
