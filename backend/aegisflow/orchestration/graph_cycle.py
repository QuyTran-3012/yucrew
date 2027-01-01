"""Dựng bản đồ ngoài luồng xử lý stage."""

import fcntl
import os
import re
import subprocess
import time
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from pathlib import Path
from threading import Event, Thread
from uuid import uuid4

from sqlalchemy import Engine, case, delete, func, literal, or_, select, text, tuple_, update

from aegisflow.db import tables as t
from aegisflow.delivery.git import GitFailed, run_git
from aegisflow.orchestration.code_graph import (
    graph_identity,
    live_request_reference,
    live_task_reference,
    requeue_corrupt,
)
from aegisflow.runtime.code_graph import (
    TOOL_VERSION,
    GraphError,
    GraphMetadata,
    GraphStore,
    build,
    graph_access,
)

LEASE = 30
HEARTBEAT = 5
PAUSE = 30


def _unused_task_graph():
    graph, binding = t.code_graph, t.repository_binding
    return (
        graph.c.reason == "task",
        graph.c.sha256.is_(None),
        ~live_request_reference(),
        ~select(binding.c.id)
        .where(
            binding.c.project_id == graph.c.project_id,
            binding.c.id == graph.c.repository_id,
            binding.c.remote_sha == graph.c.commit_sha,
        )
        .exists(),
    )


def image_digest(image: str | None) -> str:
    if image is None or not re.fullmatch(r"sha256:[a-f0-9]{64}", image):
        raise GraphError("image_unavailable")
    try:
        result = subprocess.run(
            ["docker", "image", "inspect", "--format", "{{.Id}}", image],
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            timeout=10,
            check=False,
        )
        value = result.stdout.decode("ascii").strip()
        if result.returncode or value != image:
            raise ValueError
        return value
    except (OSError, ValueError, UnicodeDecodeError, subprocess.TimeoutExpired):
        raise GraphError("image_unavailable") from None


def reconcile_boxes(install: str) -> None:
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,99}", install):
        raise GraphError("cleanup_failed")
    try:
        found = subprocess.run(
            [
                "docker",
                "ps",
                "-a",
                "--filter",
                f"label=aegisflow.install={install}",
                "--filter",
                "label=aegisflow.graph=build",
                "--format",
                "{{.ID}}",
            ],
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            timeout=10,
            check=False,
        )
        if found.returncode or len(found.stdout) > 65536:
            raise GraphError("cleanup_failed")
        ids = found.stdout.decode("ascii").splitlines()
        if any(not re.fullmatch(r"[a-f0-9]{12,64}", box) for box in ids):
            raise GraphError("cleanup_failed")
        for box in ids:
            removed = subprocess.run(
                ["docker", "rm", "-f", box],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                timeout=10,
                check=False,
            )
            if removed.returncode:
                raise GraphError("cleanup_failed")
    except (OSError, UnicodeDecodeError, subprocess.TimeoutExpired):
        raise GraphError("cleanup_failed") from None


class GraphCycle:
    def __init__(
        self, engine: Engine, data_dir: Path, install: str, builder=build, *, image: str | None = None
    ):
        self.engine = engine
        self.data_dir = data_dir
        self.install = install
        self.builder = builder
        self.image = image

    def _reuse_tree(
        self, row, clone: Path, image: str, owner: str, fence: int, stop: Callable[[], bool]
    ) -> GraphMetadata | None:
        graph = t.code_graph
        tree = row.tree_sha
        if tree is None:
            try:
                tree = (
                    run_git(clone, "rev-parse", "--verify", row.commit_sha + "^{tree}", timeout=10)
                    .decode("ascii")
                    .strip()
                )
            except (GitFailed, UnicodeDecodeError):
                return None
            if re.fullmatch(r"[a-f0-9]{40}", tree) is None:
                return None
        with self.engine.begin() as conn:
            changed = conn.execute(
                update(graph)
                .where(
                    graph.c.project_id == row.project_id,
                    graph.c.repository_id == row.repository_id,
                    graph.c.commit_sha == row.commit_sha,
                    graph.c.state == "building",
                    graph.c.lease_owner == owner,
                    graph.c.fence == fence,
                    graph.c.lease_expires_at > datetime.now(UTC),
                )
                .values(tree_sha=tree)
            )
            if changed.rowcount != 1:
                raise GraphError("build_stopped")
            if row.reason == "manual":
                return None
            twins = conn.execute(
                select(graph)
                .where(
                    graph.c.project_id == row.project_id,
                    graph.c.repository_id == row.repository_id,
                    graph.c.commit_sha != row.commit_sha,
                    graph.c.tree_sha == tree,
                    graph.c.state.in_(("ready", "building")),
                )
                .order_by((graph.c.state == "ready").desc(), graph.c.commit_sha)
            ).all()
        store = GraphStore(self.data_dir)
        identity = graph_identity(row.project_id, row.repository_id)
        started = time.monotonic()
        for twin in twins:
            if twin.state == "building":
                if twin.lease_expires_at is not None and twin.lease_expires_at > datetime.now(UTC):
                    raise GraphError("tree_building")
                continue
            try:
                stored = store.read(identity, twin.commit_sha)
            except GraphError as exc:
                if exc.code != "graph_corrupt":
                    raise
                with self.engine.begin() as conn:
                    requeue_corrupt(conn, row.project_id, row.repository_id, twin.commit_sha)
                continue
            if stored is None:
                continue
            metadata, raw = stored
            if (
                metadata.image_digest != image
                or metadata.tool_version != TOOL_VERSION
                or metadata.omitted is None
                or metadata.sha256 != twin.sha256
                or metadata.size_bytes != twin.size_bytes
            ):
                continue
            if stop():
                raise GraphError("build_stopped")
            return store.publish(
                identity,
                row.commit_sha,
                raw,
                image=image,
                files=metadata.code_files,
                omitted=metadata.omitted,
                duration=time.monotonic() - started,
            )
        return None

    def run(self, stop: Callable[[], bool]) -> bool:
        if stop():
            return False
        # Không có việc thì không giữ kết nối thứ hai: worker có pool nhỏ sẽ nghẽn nhịp tim.
        with self.engine.connect() as conn:
            waiting = select(t.code_graph.c.commit_sha).where(
                t.code_graph.c.state.in_(("queued", "building"))
            )
            if conn.scalar(waiting.limit(1)) is None:
                return False
        runtime = self.data_dir / "runtime"
        runtime.mkdir(parents=True, exist_ok=True)
        fd = os.open(runtime / "graph-build.lock", os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
        try:
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                return False
            with graph_access(self.data_dir):
                return self._run(stop)
        finally:
            os.close(fd)

    def _run(self, stop: Callable[[], bool]) -> bool:
        if stop():
            return False
        row = None
        discarded = False
        slot = self.engine.connect().execution_options(isolation_level="AUTOCOMMIT")
        try:
            if not slot.scalar(
                text("SELECT pg_try_advisory_lock(hashtext('aegisflow.code_graph'), hashtext(:install))"),
                {"install": self.install},
            ):
                return False
            now = datetime.now(UTC)
            owner = uuid4().hex
            graph = t.code_graph
            binding = t.repository_binding
            task_priority = live_task_reference()
            recent = (
                select(graph.c.project_id, func.max(graph.c.updated_at).label("last"))
                .where(graph.c.state.in_(("building", "ready", "failed")))
                .group_by(graph.c.project_id)
                .subquery()
            )
            with self.engine.begin() as conn:
                unused = (
                    select(graph.c.project_id, graph.c.repository_id, graph.c.commit_sha)
                    .where(
                        graph.c.state == "queued",
                        *_unused_task_graph(),
                        or_(graph.c.error_code.is_(None), graph.c.error_code != "cleanup_failed"),
                    )
                    .order_by(graph.c.project_id, graph.c.repository_id, graph.c.commit_sha)
                    .with_for_update(of=graph, skip_locked=True)
                    .cte("unused_task_graphs")
                )
                discarded = (
                    conn.execute(
                        delete(graph)
                        .where(
                            tuple_(graph.c.project_id, graph.c.repository_id, graph.c.commit_sha).in_(
                                select(unused)
                            )
                        )
                        .returning(graph.c.commit_sha)
                    ).first()
                    is not None
                )
                row = conn.execute(
                    select(graph, binding.c.clone_path)
                    .join(
                        binding,
                        (binding.c.project_id == graph.c.project_id)
                        & (binding.c.id == graph.c.repository_id),
                    )
                    .outerjoin(recent, recent.c.project_id == graph.c.project_id)
                    .where(
                        binding.c.code_map.is_(True),
                        binding.c.archived_at.is_(None),
                        or_(
                            (graph.c.state == "queued")
                            & or_(graph.c.retry_at.is_(None), graph.c.retry_at <= now),
                            (graph.c.state == "building") & (graph.c.lease_expires_at <= now),
                        ),
                    )
                    .order_by(
                        case(
                            (or_(graph.c.reason == "task", task_priority), 0),
                            (graph.c.commit_sha == binding.c.remote_sha, 1),
                            else_=2,
                        ),
                        recent.c.last.asc().nulls_first(),
                        graph.c.created_at,
                        graph.c.project_id,
                    )
                    .limit(1)
                    .with_for_update(of=graph, skip_locked=True)
                ).first()
                if row is None:
                    return False
                key = (
                    graph.c.project_id == row.project_id,
                    graph.c.repository_id == row.repository_id,
                    graph.c.commit_sha == row.commit_sha,
                )
                if (
                    row.tree_sha is not None
                    and row.reason != "manual"
                    and row.state == "queued"
                    and row.attempts < 2
                    and row.error_code != "cleanup_failed"
                ):
                    twin = graph.alias("tree_twin")
                    twin_state = conn.scalar(
                        select(twin.c.state)
                        .where(
                            twin.c.project_id == row.project_id,
                            twin.c.repository_id == row.repository_id,
                            twin.c.commit_sha != row.commit_sha,
                            twin.c.tree_sha == row.tree_sha,
                            or_(
                                twin.c.state == "ready",
                                (twin.c.state == "building") & (twin.c.lease_expires_at > now),
                            ),
                        )
                        .order_by((twin.c.state == "ready").desc())
                        .limit(1)
                    )
                    if twin_state == "building":
                        conn.execute(
                            update(graph).where(*key).values(retry_at=now + timedelta(seconds=PAUSE))
                        )
                        return True
                expired_final = row.attempts >= 2
                fence = row.fence + 1
                conn.execute(
                    update(graph)
                    .where(*key)
                    .values(
                        state="building",
                        lease_owner=owner,
                        lease_expires_at=now + timedelta(seconds=LEASE),
                        fence=fence,
                        attempts=row.attempts if expired_final else row.attempts + 1,
                        updated_at=now,
                    )
                )
            ended = Event()
            lost = Event()

            def heartbeat() -> None:
                while not ended.wait(HEARTBEAT):
                    try:
                        slot.execute(text("SELECT 1"))
                        with self.engine.begin() as conn:
                            conn.execute(text("SET LOCAL lock_timeout = '1s'"))
                            changed = conn.execute(
                                update(graph)
                                .where(
                                    *key,
                                    graph.c.state == "building",
                                    graph.c.lease_owner == owner,
                                    graph.c.fence == fence,
                                    graph.c.lease_expires_at > datetime.now(UTC),
                                    select(binding.c.id)
                                    .where(
                                        binding.c.project_id == row.project_id,
                                        binding.c.id == row.repository_id,
                                        binding.c.code_map.is_(True),
                                        binding.c.archived_at.is_(None),
                                    )
                                    .exists(),
                                )
                                .values(lease_expires_at=datetime.now(UTC) + timedelta(seconds=LEASE))
                            )
                            if changed.rowcount != 1:
                                lost.set()
                                return
                    except Exception:
                        lost.set()
                        return

            thread = Thread(target=heartbeat, daemon=True)
            thread.start()
            result: GraphMetadata | None = None
            error: str | None = None
            reconciliation_failed = False
            try:
                if row.state == "building" or row.error_code == "cleanup_failed":
                    try:
                        reconcile_boxes(self.install)
                    except GraphError:
                        reconciliation_failed = True
                        raise
                    with self.engine.begin() as conn:
                        removed = conn.execute(
                            delete(graph).where(
                                *key,
                                *_unused_task_graph(),
                                graph.c.state == "building",
                                graph.c.lease_owner == owner,
                                graph.c.fence == fence,
                                graph.c.lease_expires_at > datetime.now(UTC),
                            )
                        )
                        if removed.rowcount == 1:
                            return True
                if expired_final:
                    if row.reason == "manual":
                        raise GraphError("build_interrupted")
                    stored = GraphStore(self.data_dir).read(
                        graph_identity(row.project_id, row.repository_id), row.commit_sha
                    )
                    image = image_digest(self.image)
                    if (
                        stored is None
                        or stored[0].image_digest != image
                        or stored[0].tool_version != TOOL_VERSION
                        or stored[0].omitted is None
                    ):
                        raise GraphError("build_interrupted")
                    result = stored[0]
                else:
                    image = image_digest(self.image)
                    if not row.clone_path:
                        raise GraphError("clone_missing")
                    clone = Path(row.clone_path)
                    if not clone.is_absolute():
                        root = self.data_dir.resolve()
                        clone = (root / clone).resolve()
                        if not clone.is_relative_to(root):
                            raise GraphError("clone_missing")
                    result = self._reuse_tree(
                        row, clone, image, owner, fence, lambda: stop() or lost.is_set()
                    )
                    if result is None:
                        result = self.builder(
                            clone,
                            self.data_dir,
                            graph_identity(row.project_id, row.repository_id),
                            row.commit_sha,
                            install=self.install,
                            image=image,
                            stop=lambda: stop() or lost.is_set(),
                            **({"force": True} if row.reason == "manual" else {}),
                        )
            except GraphError as exc:
                error = exc.code if re.fullmatch(r"[a-z][a-z0-9_]{0,63}", exc.code) else "build_failed"
            except Exception:
                error = "build_failed"
            finally:
                ended.set()
                thread.join()

            def settle_disabled(conn):
                disabled = (
                    select(binding.c.id)
                    .where(
                        binding.c.project_id == row.project_id,
                        binding.c.id == row.repository_id,
                        or_(binding.c.code_map.is_(False), binding.c.archived_at.is_not(None)),
                    )
                    .exists()
                )
                off = (
                    select(binding.c.id)
                    .where(
                        binding.c.project_id == row.project_id,
                        binding.c.id == row.repository_id,
                        binding.c.code_map.is_(False),
                        binding.c.archived_at.is_(None),
                    )
                    .exists()
                )
                owned = (
                    *key,
                    graph.c.state == "building",
                    graph.c.lease_owner == owner,
                    graph.c.fence == fence,
                )
                kept: dict = {
                    "state": "failed",
                    "error_code": "code_map_disabled",
                    "lease_owner": None,
                    "lease_expires_at": None,
                    "retry_at": None,
                    "updated_at": datetime.now(UTC),
                }
                if result is not None:
                    kept.update(
                        code_files=result.code_files,
                        omitted=result.omitted.model_dump() if result.omitted else None,
                        inferred_links=result.inferred_links,
                        duration_seconds=result.duration_seconds,
                        size_bytes=result.size_bytes,
                        sha256=result.sha256,
                        tool_version=result.tool_version,
                        image_digest=result.image_digest,
                    )
                conn.execute(
                    update(graph)
                    .where(
                        *owned,
                        off,
                        or_(
                            graph.c.sha256.is_not(None), live_request_reference(), literal(result is not None)
                        ),
                    )
                    .values(**kept)
                )
                conn.execute(delete(graph).where(*owned, disabled))
                return owned

            if stop() or lost.is_set():
                if error != "cleanup_failed":
                    with self.engine.begin() as conn:
                        owned = settle_disabled(conn)
                        conn.execute(
                            update(graph)
                            .where(*owned)
                            .values(
                                state="queued",
                                lease_owner=None,
                                lease_expires_at=None,
                                attempts=row.attempts,
                                retry_at=None,
                                updated_at=datetime.now(UTC),
                            )
                        )
                return True
            now = datetime.now(UTC)
            with self.engine.begin() as conn:
                values: dict = {"lease_owner": None, "lease_expires_at": None, "updated_at": now}
                if result is not None:
                    values.update(
                        state="ready",
                        error_code=None,
                        ready_at=now,
                        retry_at=None,
                        code_files=result.code_files,
                        omitted=result.omitted.model_dump() if result.omitted else None,
                        inferred_links=result.inferred_links,
                        duration_seconds=result.duration_seconds,
                        size_bytes=result.size_bytes,
                        sha256=result.sha256,
                        tool_version=result.tool_version,
                        image_digest=result.image_digest,
                    )
                elif error == "tree_building":
                    values.update(
                        state="queued",
                        error_code=None,
                        attempts=row.attempts,
                        retry_at=now + timedelta(seconds=PAUSE),
                    )
                elif error == "image_unavailable" or reconciliation_failed:
                    values.update(
                        state="queued",
                        error_code=error,
                        attempts=row.attempts,
                        retry_at=now + timedelta(seconds=PAUSE),
                    )
                elif error == "commit_missing":
                    values.update(state="failed", error_code=error, retry_at=None)
                else:
                    values.update(
                        state="failed" if row.attempts + 1 >= 2 else "queued",
                        error_code=error or "build_failed",
                        retry_at=now + timedelta(seconds=PAUSE) if row.attempts + 1 < 2 else None,
                    )
                finished = conn.execute(
                    update(graph)
                    .where(
                        *key,
                        graph.c.state == "building",
                        graph.c.lease_owner == owner,
                        graph.c.fence == fence,
                        graph.c.lease_expires_at > now,
                        select(binding.c.id)
                        .where(
                            binding.c.project_id == row.project_id,
                            binding.c.id == row.repository_id,
                            binding.c.code_map.is_(True),
                            binding.c.archived_at.is_(None),
                        )
                        .exists(),
                    )
                    .values(**values)
                )
                if finished.rowcount != 1 and error != "cleanup_failed":
                    settle_disabled(conn)
            return True
        finally:
            slot.invalidate()
            slot.close()
            if discarded or row is not None:
                from aegisflow.admin.graph_retention import collect_graph_refs

                target = (row.project_id, row.repository_id) if row is not None and not discarded else None
                collect_graph_refs(self.engine, self.data_dir, target=target)
