"""Kiểm tra dung lượng dành cho runtime."""

import json
import logging
import shutil
from collections.abc import Callable
from datetime import datetime, timedelta
from pathlib import Path
from time import monotonic

from sqlalchemy import Engine, exists, select

from aegisflow.db import tables as t
from aegisflow.orchestration.claim import _time
from aegisflow.runtime.docker import Docker, DockerError

log = logging.getLogger("aegisflow.runtime")
_KINDS = (
    ("container", ("ps", "-a", "--no-trunc"), "{{.ID}}", ("rm", "-f", "-v")),
    ("network", ("network", "ls"), "{{.ID}}", ("network", "rm")),
    ("volume", ("volume", "ls"), "{{.Name}}", ("volume", "rm")),
)


def disk_low(path: Path, *, threshold: int = 20 * 10**9, free: Callable[[Path], int] | None = None) -> bool:
    """Đo ở thư mục gần nhất đang có: bản cài mới chưa tạo thư mục dữ liệu không phải là hết chỗ."""
    try:
        path = next(place for place in (path.absolute(), *path.absolute().parents) if place.exists())
        available = free(path) if free is not None else shutil.disk_usage(path).free
        return available < threshold
    except OSError:
        return True


def _objects(docker: Docker) -> list[tuple[tuple[str, ...], str, str, str]]:
    """Tài nguyên runtime của bản cài: lệnh xóa, id, nhãn request, nhãn attempt."""
    found = []
    for kind, listing, key, remove in _KINDS:
        template = key + '\t{{.Label "aegisflow.request"}}\t{{.Label "aegisflow.attempt"}}'
        template += '\t{{.Label "aegisflow.role"}}'
        output = docker.run(
            *listing, "--filter", f"label=aegisflow.install={docker.install_id}", "--format", template
        )
        for line in output.stdout.decode().splitlines():
            identifier, request, attempt, role = line.split("\t")
            if kind == "container" and role == "worker":
                continue
            if request or attempt:
                found.append((remove, identifier, request, attempt))
    return found


def _directories(root: Path) -> dict[str, Path]:
    if root.is_symlink() or not root.is_dir():
        return {}
    return {path.name: path for path in root.iterdir() if path.is_dir() and not path.is_symlink()}


def marked_runs(data_dir: Path) -> set[str]:
    accounts = _directories(data_dir / "runtime" / "accounts")
    marked = set()
    for account in accounts.values():
        runs = account / "login.runs"
        if runs.is_dir() and not runs.is_symlink():
            marked.update(p.name for p in runs.iterdir() if p.is_file() and not p.is_symlink())
        try:
            marker = account / "login.run"
            if not marker.is_symlink():
                marked.add(marker.read_text(encoding="ascii"))
        except (OSError, UnicodeError):
            continue
    return marked


_marked_runs = marked_runs


def _sweep_role_only(docker: Docker, now: datetime, deadline: float) -> None:
    """Hộp phụ không thuộc yêu cầu hay lượt nào: đã dừng quá một giờ thì không còn ai dùng."""
    identifiers = (
        docker.run(
            "ps",
            "-a",
            "--no-trunc",
            "--filter",
            f"label=aegisflow.install={docker.install_id}",
            "--format",
            '{{.ID}}\t{{.Label "aegisflow.role"}}\t'
            '{{.Label "aegisflow.request"}}\t{{.Label "aegisflow.attempt"}}',
        )
        .stdout.decode()
        .splitlines()
    )
    for line in identifiers:
        if monotonic() >= deadline:
            return
        fields = line.split("\t")
        if len(fields) != 4:
            continue
        identifier, role, request, attempt = fields
        if not role or request or attempt:
            continue
        try:
            item = json.loads(docker.run("inspect", identifier).stdout)[0]
            created = datetime.fromisoformat(item["Created"].replace("Z", "+00:00"))
            if item["State"]["Status"] in ("created", "exited") and created <= now - timedelta(hours=1):
                docker.run("rm", "-f", "-v", identifier)
        except (DockerError, KeyError, IndexError, TypeError, ValueError, UnicodeError):
            continue


def sweep_runtime(
    engine: Engine,
    docker: Docker | None,
    data_dir: Path,
    *,
    now: datetime | None = None,
    keep_h: int = 24,
    budget_s: float = 30,
) -> int:
    """Dọn request đã kết thúc đủ lâu, khi mọi lượt đã dừng hẳn và quỹ đã đối soát.

    Bắt đầu từ những gì còn trên máy, không từ danh sách request, nên không chậm dần theo lịch sử.
    """
    if docker is None:
        return 0
    deadline = monotonic() + budget_s
    objects, directories = _objects(docker), _directories(data_dir / "runtime")
    with engine.connect() as conn:
        at = _time(conn, now)
    _sweep_role_only(docker, at, deadline)
    if not objects and not directories:
        return 0
    attempt, runtime = t.attempt, t.runtime_attempt
    same = (attempt.c.project_id == t.request.c.project_id) & (attempt.c.request_id == t.request.c.id)
    unfinished = exists().where(
        same,
        runtime.c.project_id == attempt.c.project_id,
        runtime.c.attempt_id == attempt.c.id,
        runtime.c.closed_at.is_(None),
    )
    unsettled = exists().where(
        same,
        t.reservation.c.project_id == attempt.c.project_id,
        t.reservation.c.attempt_id == attempt.c.id,
        t.reservation.c.status.in_(("held", "pending")),
    )
    present = select(attempt.c.request_id).outerjoin(
        runtime, (runtime.c.project_id == attempt.c.project_id) & (runtime.c.attempt_id == attempt.c.id)
    )
    with engine.connect() as conn:
        due = conn.scalars(
            select(t.request.c.id).where(
                t.request.c.id.in_({item[2] for item in objects if item[2]})
                | t.request.c.id.in_(
                    present.where(
                        attempt.c.id.in_({item[3] for item in objects if item[3]})
                        | runtime.c.container_name.in_(directories)
                    )
                ),
                t.request.c.status.in_(("cancelled", "failed", "merged")),
                t.request.c.updated_at <= at - timedelta(hours=keep_h),
                ~unfinished,
                ~unsettled,
            )
        ).all()
        rows = conn.execute(
            select(attempt.c.request_id, attempt.c.id, runtime.c.container_name)
            .outerjoin(
                runtime,
                (runtime.c.project_id == attempt.c.project_id) & (runtime.c.attempt_id == attempt.c.id),
            )
            .where(attempt.c.request_id.in_(due))
        ).all()
    count = 0
    for request in due:
        if monotonic() >= deadline:
            break
        attempts = {row.id for row in rows if row.request_id == request}
        try:
            for remove, identifier, owner, run in objects:
                if owner == request or (not owner and run in attempts):
                    docker.run(*remove, identifier)
            for row in rows:
                if (
                    row.request_id == request
                    and row.container_name in directories
                    and row.container_name not in marked_runs(data_dir)
                ):
                    shutil.rmtree(directories[row.container_name])
            count += 1
        except (DockerError, OSError) as error:
            log.warning("runtime_sweep %s", type(error).__name__)
    return count
