"""Hàng chờ và trạng thái bản đồ mã theo repository và commit."""

import fcntl
import os
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path

from sqlalchemy import Connection, case, delete, func, or_, select, update
from sqlalchemy.dialects.postgresql import insert

from aegisflow.db import tables as t
from aegisflow.runtime.code_graph import GraphError, GraphStore


def graph_identity(project: str, repository: str) -> str:
    return f"{len(project)}:{project}{repository}"


def live_task_reference():
    graph, links, request = t.code_graph, t.code_graph_request, t.request
    linked = (
        select(links.c.commit_sha)
        .join(request, (request.c.project_id == links.c.project_id) & (request.c.id == links.c.request_id))
        .where(
            links.c.project_id == graph.c.project_id,
            links.c.repository_id == graph.c.repository_id,
            links.c.commit_sha == graph.c.commit_sha,
            request.c.status.not_in(("merged", "cancelled")),
        )
        .exists()
    )
    return linked


def live_request_reference():
    graph, request = t.code_graph, t.request
    base = (
        select(request.c.id)
        .where(
            request.c.project_id == graph.c.project_id,
            request.c.status.not_in(("merged", "cancelled")),
            or_(request.c.base_sha == graph.c.commit_sha, request.c.head_sha == graph.c.commit_sha),
        )
        .exists()
    )
    return or_(live_task_reference(), base)


def queue(
    conn: Connection,
    project: str,
    repository: str,
    commit: str,
    reason: str,
    *,
    observed_default: bool = False,
    request_id: str | None = None,
    tree_sha: str | None = None,
) -> None:
    query = select(t.repository_binding).where(
        t.repository_binding.c.project_id == project, t.repository_binding.c.id == repository
    )
    binding = conn.execute(query if reason == "task" else query.with_for_update()).first()
    if binding is None or not binding.code_map or binding.archived_at is not None:
        return
    if reason in ("connected", "base_moved") and not observed_default and binding.remote_sha != commit:
        return
    if reason in ("connected", "base_moved") and conn.scalar(
        select(t.bootstrap_operation.c.intent_id)
        .join(t.bootstrap_link, t.bootstrap_link.c.intent_id == t.bootstrap_operation.c.intent_id)
        .where(
            t.bootstrap_link.c.project_id == project,
            t.bootstrap_operation.c.kind == "create_seed",
            t.bootstrap_operation.c.status == "confirmed",
            t.bootstrap_operation.c.receipt["commit_sha"].astext == commit,
        )
        .limit(1)
    ):
        return
    if reason in ("connected", "base_moved"):
        conn.execute(
            update(t.code_graph)
            .where(
                t.code_graph.c.project_id == project,
                t.code_graph.c.repository_id == repository,
                t.code_graph.c.default_seen_at.is_not(None),
                t.code_graph.c.reason == "manual",
                t.code_graph.c.state == "queued",
                t.code_graph.c.commit_sha != commit,
                t.code_graph.c.sha256.is_not(None),
                t.code_graph.c.error_code.is_(None),
                ~live_request_reference(),
            )
            .values(state="ready", updated_at=func.now())
        )
        conn.execute(
            delete(t.code_graph).where(
                t.code_graph.c.project_id == project,
                t.code_graph.c.repository_id == repository,
                t.code_graph.c.default_seen_at.is_not(None),
                t.code_graph.c.reason != "task",
                t.code_graph.c.state == "queued",
                t.code_graph.c.commit_sha != commit,
                ~live_request_reference(),
            )
        )
    default_seen = func.clock_timestamp() if reason in ("connected", "base_moved") else None
    stmt = insert(t.code_graph).values(
        project_id=project,
        repository_id=repository,
        commit_sha=commit,
        tree_sha=tree_sha,
        reason=reason,
        state="queued",
        default_seen_at=default_seen,
    )
    if reason == "manual":
        stmt = stmt.on_conflict_do_update(
            index_elements=[
                t.code_graph.c.project_id,
                t.code_graph.c.repository_id,
                t.code_graph.c.commit_sha,
            ],
            set_={
                "state": "queued",
                "reason": "manual",
                "error_code": None,
                "attempts": 0,
                "updated_at": func.now(),
                "lease_owner": None,
                "lease_expires_at": None,
                "fence": t.code_graph.c.fence + 1,
                "ready_at": None,
            },
            where=t.code_graph.c.state != "building",
        )
    elif reason == "task":
        stmt = stmt.on_conflict_do_update(
            index_elements=[
                t.code_graph.c.project_id,
                t.code_graph.c.repository_id,
                t.code_graph.c.commit_sha,
            ],
            set_={
                "reason": case((t.code_graph.c.reason == "manual", "manual"), else_="task"),
                "tree_sha": func.coalesce(t.code_graph.c.tree_sha, tree_sha),
            },
        )
    elif default_seen is not None:
        stmt = stmt.on_conflict_do_update(
            index_elements=[
                t.code_graph.c.project_id,
                t.code_graph.c.repository_id,
                t.code_graph.c.commit_sha,
            ],
            set_={"default_seen_at": func.clock_timestamp()},
        )
    else:
        stmt = stmt.on_conflict_do_nothing()
    conn.execute(stmt)
    if reason == "task" and request_id is not None:
        conn.execute(
            insert(t.code_graph_request)
            .values(project_id=project, repository_id=repository, commit_sha=commit, request_id=request_id)
            .on_conflict_do_nothing()
        )
    if reason == "task" or observed_default:
        enabled = conn.scalar(
            select(t.repository_binding.c.code_map).where(
                t.repository_binding.c.project_id == project,
                t.repository_binding.c.id == repository,
                t.repository_binding.c.archived_at.is_(None),
            )
        )
        if enabled is not True:
            conn.execute(
                delete(t.code_graph).where(
                    t.code_graph.c.project_id == project,
                    t.code_graph.c.repository_id == repository,
                    t.code_graph.c.commit_sha == commit,
                    t.code_graph.c.state == "queued",
                )
            )


def requeue_corrupt(conn: Connection, project: str, repository: str, commit: str) -> bool:
    result = conn.execute(
        update(t.code_graph)
        .where(
            t.code_graph.c.project_id == project,
            t.code_graph.c.repository_id == repository,
            t.code_graph.c.commit_sha == commit,
            t.code_graph.c.state == "ready",
        )
        .values(state="queued", error_code="graph_corrupt", attempts=0, ready_at=None, updated_at=func.now())
    )
    return result.rowcount == 1


def state(conn: Connection, data_dir: Path, project: str, repository: str, commit: str | None) -> dict:
    binding = conn.execute(
        select(t.repository_binding).where(
            t.repository_binding.c.project_id == project,
            t.repository_binding.c.id == repository,
        )
    ).first()
    if binding is None:
        raise LookupError("repository_missing")
    result = {
        "state": "off" if not binding.code_map or binding.archived_at is not None else "none",
        "commit": commit,
        "age": None,
        "builtAt": None,
        "codeFiles": None,
        "filesLeftOut": None,
        "errorCode": None,
    }
    if not binding.code_map or binding.archived_at is not None or commit is None:
        return result
    graph = conn.execute(
        select(t.code_graph).where(
            t.code_graph.c.project_id == project,
            t.code_graph.c.repository_id == repository,
            t.code_graph.c.commit_sha == commit,
        )
    ).first()
    if graph is None:
        return result
    if graph.state == "ready":
        found = None
        try:
            found = GraphStore(data_dir).check_header(
                graph_identity(project, repository), commit, graph.sha256, graph.size_bytes
            )
            code = "graph_missing" if not found else None
        except GraphError:
            code = "graph_corrupt"
        if code:
            conn.execute(
                update(t.code_graph)
                .where(
                    t.code_graph.c.project_id == project,
                    t.code_graph.c.repository_id == repository,
                    t.code_graph.c.commit_sha == commit,
                    t.code_graph.c.state == "ready",
                )
                .values(state="queued", error_code=code, attempts=0, ready_at=None, updated_at=func.now())
            )
            result.update(state="queued", errorCode=code)
            return result
        result.update(
            codeFiles=graph.code_files,
            filesLeftOut=sum(graph.omitted.values()) if graph.omitted is not None else None,
        )
    result.update(
        state=graph.state,
        errorCode=graph.error_code,
        age=max(0, int((datetime.now(UTC) - graph.ready_at).total_seconds())) if graph.ready_at else None,
        builtAt=graph.ready_at.isoformat() if graph.ready_at else None,
    )
    return result


def repository_state(
    conn: Connection, data_dir: Path, project: str, repository: str, commit: str | None
) -> dict:
    current = state(conn, data_dir, project, repository, commit)
    current["behind"] = False
    if current["state"] not in ("none", "queued") or commit is None:
        return current
    previous = conn.scalar(
        select(t.code_graph.c.commit_sha)
        .where(
            t.code_graph.c.project_id == project,
            t.code_graph.c.repository_id == repository,
            t.code_graph.c.commit_sha != commit,
            t.code_graph.c.default_seen_at.is_not(None),
            t.code_graph.c.state == "ready",
        )
        .order_by(
            t.code_graph.c.default_seen_at.desc(),
            t.code_graph.c.ready_at.desc().nulls_last(),
            t.code_graph.c.commit_sha,
        )
        .limit(1)
    )
    if previous is not None:
        old = state(conn, data_dir, project, repository, previous)
        if old["state"] == "ready":
            for key in ("commit", "age", "builtAt", "codeFiles", "filesLeftOut"):
                current[key] = old[key]
            current["behind"] = True
    return current


def task_base(conn: Connection, data_dir: Path, project: str, request: str, task: str, base_sha: str) -> dict:
    row = conn.execute(
        select(t.repository_binding.c.id)
        .select_from(t.request)
        .join(
            t.task,
            (t.task.c.project_id == t.request.c.project_id) & (t.task.c.request_id == t.request.c.id),
        )
        .join(t.repository_binding, t.repository_binding.c.project_id == t.request.c.project_id)
        .where(
            t.request.c.project_id == project,
            t.request.c.id == request,
            t.task.c.id == task,
            t.repository_binding.c.archived_at.is_(None),
        )
    ).one()
    return state(conn, data_dir, project, row.id, base_sha)


def discover(conn: Connection) -> bool:
    row = conn.execute(
        select(t.repository_binding)
        .where(
            t.repository_binding.c.status == "ready",
            t.repository_binding.c.archived_at.is_(None),
            t.repository_binding.c.code_map.is_(True),
            t.repository_binding.c.remote_sha.is_not(None),
            ~select(t.bootstrap_operation.c.intent_id)
            .join(t.bootstrap_link, t.bootstrap_link.c.intent_id == t.bootstrap_operation.c.intent_id)
            .where(
                t.bootstrap_link.c.project_id == t.repository_binding.c.project_id,
                t.bootstrap_operation.c.kind == "create_seed",
                t.bootstrap_operation.c.status == "confirmed",
                t.bootstrap_operation.c.receipt["commit_sha"].astext == t.repository_binding.c.remote_sha,
            )
            .exists(),
            ~select(t.code_graph.c.commit_sha)
            .where(
                t.code_graph.c.project_id == t.repository_binding.c.project_id,
                t.code_graph.c.repository_id == t.repository_binding.c.id,
                t.code_graph.c.commit_sha == t.repository_binding.c.remote_sha,
            )
            .exists(),
        )
        .order_by(t.repository_binding.c.project_id)
        .limit(1)
    ).first()
    if row is None:
        return False
    queue(conn, row.project_id, row.id, row.remote_sha, "connected")
    return True


@contextmanager
def graph_ref_access(clone: Path, *, wait: bool = True):
    from aegisflow.delivery.git import run_git

    directory = Path(run_git(clone, "rev-parse", "--absolute-git-dir", timeout=2).decode().strip())
    fd = os.open(directory / "aegisflow-graph-refs.lock", os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | (0 if wait else fcntl.LOCK_NB))
        yield
    finally:
        os.close(fd)
