"""Dọn bản đồ mã khi không có lượt dựng hoặc tra cứu đang dùng tệp."""

import os
import re
import stat
from contextlib import ExitStack
from pathlib import Path

from sqlalchemy import delete, func, or_, select, tuple_
from sqlalchemy.engine import Engine

from aegisflow.db import tables as t
from aegisflow.orchestration.code_graph import graph_identity, graph_ref_access, live_request_reference
from aegisflow.runtime.code_graph import GraphStore, graph_access


def _remove_files(
    root: Path, kept: set[tuple[str, str]], protected: set[str] | None = None, only: set[str] | None = None
) -> None:
    try:
        root_fd = os.open(root, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    except FileNotFoundError:
        return
    try:
        if only is None:
            with os.scandir(root_fd) as entries:
                names = [entry.name for entry in entries if re.fullmatch(r"[a-f0-9]{64}", entry.name)]
        else:
            names = list(only)
        for name in names:
            if protected is not None and name in protected:
                continue
            if only is not None and name not in only:
                continue
            try:
                directory = os.open(name, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=root_fd)
            except OSError:
                continue
            try:
                with os.scandir(directory) as entries:
                    for entry in entries:
                        temporary = re.fullmatch(r"\.graph-[A-Za-z0-9_]{8}\.tmp", entry.name) is not None
                        if not temporary and not re.fullmatch(r"[a-f0-9]{40}\.graph", entry.name):
                            continue
                        if not temporary and (name, entry.name[:-6]) in kept:
                            continue
                        info = entry.stat(follow_symlinks=False)
                        if stat.S_ISREG(info.st_mode) or stat.S_ISLNK(info.st_mode):
                            os.unlink(entry.name, dir_fd=directory)
            finally:
                os.close(directory)
    finally:
        os.close(root_fd)


def collect_graphs(
    engine: Engine, data_dir: Path, *, archived_only: bool = False, target: tuple[str, str] | None = None
) -> int:
    """Bỏ qua lượt dọn nếu có người đang đọc hoặc dựng bản đồ."""
    collect_graph_refs(engine, data_dir, target=target)
    store = GraphStore(data_dir)
    try:
        with graph_access(data_dir, exclusive=True, wait=False):
            return _collect_locked(engine, store, archived_only=archived_only, target=target)
    except BlockingIOError:
        return 0


def _collect_locked(
    engine: Engine, store: GraphStore, *, archived_only: bool, target: tuple[str, str] | None
) -> int:
    graph = t.code_graph
    binding = t.repository_binding
    request = t.request
    with engine.begin() as conn:
        ranked = (
            select(
                graph.c.project_id,
                graph.c.repository_id,
                graph.c.commit_sha,
                func.row_number()
                .over(
                    partition_by=(graph.c.project_id, graph.c.repository_id),
                    order_by=(graph.c.default_seen_at.desc(), graph.c.commit_sha.desc()),
                )
                .label("position"),
            )
            .where(graph.c.default_seen_at.is_not(None))
            .subquery()
        )
        recent = select(ranked.c.project_id, ranked.c.repository_id, ranked.c.commit_sha).where(
            ranked.c.position <= 3
        )
        old = (
            (graph.c.state.not_in(("queued", "building")))
            & or_(binding.c.remote_sha.is_(None), graph.c.commit_sha != binding.c.remote_sha)
            & ~tuple_(graph.c.project_id, graph.c.repository_id, graph.c.commit_sha).in_(recent)
            & ~live_request_reference()
        )
        predicate = binding.c.archived_at.is_not(None)
        if not archived_only:
            predicate = or_(predicate, old)
        if target is not None:
            predicate &= (binding.c.project_id == target[0]) & (binding.c.id == target[1])
        candidates = conn.execute(
            select(graph.c.project_id, graph.c.repository_id, graph.c.commit_sha)
            .join(
                binding,
                (binding.c.project_id == graph.c.project_id) & (binding.c.id == graph.c.repository_id),
            )
            .where(predicate)
            .with_for_update(of=graph, skip_locked=True)
        ).all()
        if candidates:
            conn.execute(
                delete(graph).where(
                    tuple_(graph.c.project_id, graph.c.repository_id, graph.c.commit_sha).in_(candidates)
                )
            )
        retained = select(graph.c.project_id, graph.c.repository_id, graph.c.commit_sha)
        if target is not None:
            retained = retained.where(graph.c.project_id == target[0], graph.c.repository_id == target[1])
        rows = conn.execute(retained).all()
        kept = {
            (
                store.path(graph_identity(row.project_id, row.repository_id), row.commit_sha).parent.name,
                row.commit_sha,
            )
            for row in rows
        }
        if target is None and not archived_only:
            live = conn.execute(
                select(binding.c.project_id, binding.c.id, binding.c.remote_sha).where(
                    binding.c.archived_at.is_(None)
                )
            ).all()
            for row in live:
                if row.remote_sha and re.fullmatch(r"[a-f0-9]{40}", row.remote_sha):
                    name = store.path(graph_identity(row.project_id, row.id), row.remote_sha).parent.name
                    kept.add((name, row.remote_sha))
            bases = conn.execute(
                select(binding.c.project_id, binding.c.id, request.c.base_sha, request.c.head_sha)
                .join(request, request.c.project_id == binding.c.project_id)
                .where(binding.c.archived_at.is_(None), request.c.status.not_in(("merged", "cancelled")))
            ).all()
            for row in bases:
                for commit in (row.base_sha, row.head_sha):
                    if commit and re.fullmatch(r"[a-f0-9]{40}", commit):
                        name = store.path(graph_identity(row.project_id, row.id), commit).parent.name
                        kept.add((name, commit))
        protected = None
        only = None
        if target is not None:
            only = {store.path(graph_identity(*target), "0" * 40).parent.name}
        elif archived_only:
            live = conn.execute(
                select(binding.c.project_id, binding.c.id).where(binding.c.archived_at.is_(None))
            ).all()
            protected = {
                store.path(graph_identity(row.project_id, row.id), "0" * 40).parent.name for row in live
            }
    collect_graph_refs(engine, store.root.parent, target=target)
    _remove_files(store.root, kept, protected, only)
    return len(candidates)


def collect_graph_refs(engine: Engine, data_dir: Path, *, target: tuple[str, str] | None = None) -> None:
    from aegisflow.delivery.git import GitFailed, run_git

    binding, graph = t.repository_binding, t.code_graph
    with engine.connect() as conn:
        query = select(
            binding.c.clone_path,
            binding.c.code_map,
            binding.c.archived_at,
            graph.c.commit_sha,
            graph.c.state,
        ).outerjoin(
            graph, (graph.c.project_id == binding.c.project_id) & (graph.c.repository_id == binding.c.id)
        )
        if target is not None:
            query = query.where(binding.c.project_id == target[0], binding.c.id == target[1])
        rows = conn.execute(query).all()
    clones: dict[Path, set[str]] = {}
    root = data_dir.resolve()
    for row in rows:
        if not row.clone_path:
            continue
        clone = Path(row.clone_path)
        if not clone.is_absolute():
            clone = (root / clone).resolve()
            if not clone.is_relative_to(root):
                continue
        kept = clones.setdefault(clone, set())
        if row.code_map and row.archived_at is None and row.state in ("queued", "building", "ready"):
            kept.add(row.commit_sha)
    if target is None:
        folder = root / "clones"
        if folder.is_dir() and not folder.is_symlink():
            for clone in folder.iterdir():
                if clone.is_dir() and not clone.is_symlink():
                    clones.setdefault(clone, set())
    with ExitStack() as locks:
        locked = {}
        for clone in sorted(clones):
            try:
                locks.enter_context(graph_ref_access(clone, wait=False))
                locked[clone] = set()
            except (GitFailed, OSError):
                continue
        # Đọc lại sau khóa tệp, luôn đóng giao dịch trước khi xóa ref.
        with engine.connect() as conn:
            rows = conn.execute(query).all()
        for row in rows:
            if (
                row.clone_path
                and row.code_map
                and row.archived_at is None
                and row.state in ("queued", "building", "ready")
            ):
                clone = Path(row.clone_path)
                if not clone.is_absolute():
                    clone = (root / clone).resolve()
                if clone in locked:
                    locked[clone].add(row.commit_sha)
        for clone, kept in locked.items():
            try:
                refs = run_git(
                    clone,
                    "for-each-ref",
                    "--format=%(refname) %(objectname)",
                    "refs/aegisflow/code-graphs/",
                    timeout=2,
                    max_bytes=1024 * 1024,
                )
            except GitFailed:
                continue
            for line in refs.decode("ascii", errors="replace").splitlines():
                match = re.fullmatch(r"refs/aegisflow/code-graphs/([a-f0-9]{40}) ([a-f0-9]{40})", line)
                if match is None or match[1] in kept:
                    continue
                try:
                    run_git(
                        clone,
                        "update-ref",
                        "-d",
                        f"refs/aegisflow/code-graphs/{match[1]}",
                        match[2],
                        timeout=2,
                    )
                except GitFailed:
                    continue
