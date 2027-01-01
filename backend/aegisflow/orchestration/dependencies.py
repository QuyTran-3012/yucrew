"""Phụ thuộc chỉ trong project; hàng chờ không giữ base hay lượt chạy."""

from collections.abc import Sequence

from sqlalchemy import Connection, Row, delete, exists, func, or_, select, text
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.exc import NoResultFound

from aegisflow.api.project_lock import lock_project
from aegisflow.db import tables as t


class DependencyError(ValueError):
    def __init__(self, code: str):
        self.code = code
        super().__init__(code)


def set_dependencies(
    conn: Connection,
    project_id: str,
    request_id: str,
    needed_ids: Sequence[str],
    actor_id: str,
) -> None:
    """Thay toàn bộ tập; khóa project rồi request theo id để chặn vòng lặp đồng thời."""
    if len(needed_ids) > 20:
        raise DependencyError("dependency_limit")
    needed = tuple(sorted(set(needed_ids)))
    try:
        lock_project(conn, project_id)
    except NoResultFound:
        raise DependencyError("dependency_unknown") from None
    rows = conn.execute(
        select(t.request)
        .where(t.request.c.project_id == project_id, t.request.c.id.in_((request_id, *needed)))
        .order_by(t.request.c.id)
        .with_for_update()
    ).all()
    by_id = {r.id: r for r in rows}
    if set(by_id) != {request_id, *needed}:
        raise DependencyError("dependency_unknown")
    if request_id in needed:
        raise DependencyError("dependency_self")
    current = by_id[request_id]
    if current.base_sha is not None or conn.scalar(
        select(exists().where(t.stage_run.c.project_id == project_id, t.stage_run.c.request_id == request_id))
    ):
        raise DependencyError("dependency_locked")
    if any(by_id[n].status == "cancelled" for n in needed):
        raise DependencyError("dependency_closed")
    if needed and conn.scalar(
        text("""WITH RECURSIVE reachable(id) AS (
          SELECT unnest(CAST(:needed AS text[]))
          UNION
          SELECT d.needs_request_id FROM request_dependency d JOIN reachable r ON d.request_id = r.id
          WHERE d.project_id = :project
        ) SELECT EXISTS(SELECT FROM reachable WHERE id = :request)"""),
        {"needed": list(needed), "project": project_id, "request": request_id},
    ):
        raise DependencyError("dependency_cycle")
    d = t.request_dependency
    conn.execute(delete(d).where(d.c.project_id == project_id, d.c.request_id == request_id))
    if needed:
        conn.execute(
            insert(d),
            [
                dict(project_id=project_id, request_id=request_id, needs_request_id=n, actor_id=actor_id)
                for n in needed
            ],
        )


def waiting_dependencies():
    """Quan hệ phụ thuộc chưa thỏa: dùng chung cho relay và tổng quan."""
    d, b = t.request_dependency, t.repository_binding
    needed, dependent = t.request.alias("needed"), t.request.alias("dependent")
    base = func.coalesce(dependent.c.base_sha, b.c.remote_sha)
    unmet = or_(
        needed.c.status != "merged",
        (b.c.check_source.is_distinct_from("simulated"))
        & or_(
            base.is_(None),
            needed.c.merge.is_(None),
            needed.c.merge == {},
            (needed.c.merge["sha"].astext.is_distinct_from(base))
            & d.c.proven_base_sha.is_distinct_from(base),
        ),
    )
    return (
        select(needed, d.c.request_id.label("dependent_id"), d.c.proven_base_sha)
        .join(d, (d.c.project_id == needed.c.project_id) & (d.c.needs_request_id == needed.c.id))
        .join(dependent, (dependent.c.project_id == d.c.project_id) & (dependent.c.id == d.c.request_id))
        .outerjoin(b, (b.c.project_id == d.c.project_id) & b.c.archived_at.is_(None))
        .where(unmet)
    )


def waiting_on(conn: Connection, request: Row) -> tuple[Row, ...]:
    """Không gọi Git hay đọc file trong khóa."""
    rows = waiting_dependencies().subquery()
    return tuple(
        conn.execute(
            select(rows)
            .where(rows.c.project_id == request.project_id, rows.c.dependent_id == request.id)
            .order_by(rows.c.id)
        )
    )


def wake_dependents(conn: Connection, project_id: str, request_id: str, outcome: str) -> None:
    """Cùng giao dịch với kết quả; khóa chứa hai request và kết quả để phát lại vô hại."""
    conn.execute(
        text("""
        INSERT INTO outbox (project_id, topic, dedupe_key, payload)
        SELECT project_id, 'request.advance',
            'dependency:' || request_id || ':' || needs_request_id || ':' || :outcome,
            jsonb_build_object('request_id', request_id)
        FROM request_dependency WHERE project_id = :project AND needs_request_id = :request
        ON CONFLICT (project_id, dedupe_key) DO NOTHING
    """),
        {"project": project_id, "request": request_id, "outcome": outcome},
    )


def sync_waiting(cycle) -> bool:
    """Kéo head và chứng minh tổ tiên ngoài giao dịch; lưu cùng head rồi đánh thức."""
    import re
    from types import SimpleNamespace

    from sqlalchemy import update

    from aegisflow.delivery.git import GitFailed, run_git
    from aegisflow.delivery.locks import repository_lock
    from aegisflow.delivery.transport import Remote

    d, b = t.request_dependency, t.repository_binding
    needed, dependent = t.request.alias("needed"), t.request.alias("dependent")
    with cycle.engine.connect() as conn:
        rows = conn.execute(
            select(b, d.c.request_id, d.c.needs_request_id, needed.c.merge)
            .join(d, d.c.project_id == b.c.project_id)
            .join(needed, (needed.c.project_id == d.c.project_id) & (needed.c.id == d.c.needs_request_id))
            .join(dependent, (dependent.c.project_id == d.c.project_id) & (dependent.c.id == d.c.request_id))
            .where(
                b.c.archived_at.is_(None),
                b.c.status == "ready",
                b.c.clone_path.is_not(None),
                b.c.check_source.is_distinct_from("simulated"),
                dependent.c.status == "planning",
                dependent.c.base_sha.is_(None),
                ~dependent.c.draft,
                needed.c.status == "merged",
            )
            .order_by(b.c.id, d.c.request_id, d.c.needs_request_id)
        ).all()
    if not rows:
        return False
    eligible = [
        r for r in rows if cycle.clock() >= cycle.checked.get(("dependencies", r.id), float("-inf")) + 60
    ]
    if not eligible:
        return False
    binding = eligible[0]
    key = ("dependencies", binding.id)
    with repository_lock(cycle.engine, binding.id) as acquired:
        if not acquired:
            return False
        cycle.checked[key] = cycle.clock()
        try:
            remote = Remote.from_identity(binding.identity)
            source = SimpleNamespace(project_id=binding.project_id)
            _, transport, clone = cycle.resources(source, binding.id)
            head = transport.fetch(clone, remote, binding.default_branch, "refs/aegisflow/remote/base")
            if not re.fullmatch(r"[0-9a-f]{40}", head):
                return True
            proofs = []
            for row in eligible:
                if row.id != binding.id:
                    continue
                sha = (row.merge or {}).get("sha")
                if not isinstance(sha, str) or not re.fullmatch(r"[0-9a-f]{40}", sha):
                    continue
                try:
                    common = (
                        head
                        if sha == head
                        else run_git(clone, "merge-base", sha, head, timeout=10, max_bytes=1024)
                        .decode()
                        .strip()
                    )
                except GitFailed:
                    continue
                if common == sha:
                    proofs.append(row)
        except Exception as error:
            cycle.defer((binding.project_id, binding.id), error)
            return True
        with cycle.engine.begin() as conn:
            locked = conn.execute(
                select(b).where(b.c.project_id == binding.project_id, b.c.id == binding.id).with_for_update()
            ).one()
            if (
                locked.epoch != binding.epoch
                or locked.remote_sha != binding.remote_sha
                or locked.status != "ready"
                or locked.archived_at is not None
            ):
                return True
            conn.execute(
                update(b)
                .where(b.c.project_id == binding.project_id, b.c.id == binding.id)
                .values(remote_sha=head, remote_fetched_at=func.clock_timestamp())
            )
            if head != binding.remote_sha:
                from aegisflow.orchestration.code_graph import queue

                queue(conn, binding.project_id, binding.id, head, "base_moved")
            for row in proofs:
                conn.execute(
                    update(d)
                    .where(
                        d.c.project_id == row.project_id,
                        d.c.request_id == row.request_id,
                        d.c.needs_request_id == row.needs_request_id,
                    )
                    .values(proven_base_sha=head)
                )
            for request_id in sorted({r.needs_request_id for r in proofs}):
                wake_dependents(conn, binding.project_id, request_id, f"merged:{head}")
    return True
