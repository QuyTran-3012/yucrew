"""Đóng PR theo ý chủ dự án và ghi nhận PR được merge bên ngoài."""

import logging
import re
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path
from time import monotonic

from sqlalchemy import and_, func, select, update

from aegisflow.api.controls import _cancel_remaining
from aegisflow.db import tables as t
from aegisflow.delivery.credentials import CredentialRejected
from aegisflow.delivery.github_api import GitHubClient, GitHubFailed
from aegisflow.delivery.locks import repository_lock
from aegisflow.delivery.merge import tree_matches
from aegisflow.delivery.merge_state import open_merge, record_merged
from aegisflow.delivery.transport import Remote, Transport, TransportFailed
from aegisflow.events import append_event
from aegisflow.orchestration.pull_watch import PullWatch

log = logging.getLogger(__name__)


class CloseCycle(PullWatch):
    def __init__(
        self,
        engine,
        settings,
        *,
        data_dir=None,
        clock=monotonic,
        github_for: Callable[[Path], GitHubClient] = GitHubClient,
        transport_for: Callable[[Path], Transport] = Transport,
    ):
        super().__init__(
            engine,
            data_dir=Path(data_dir or settings.data_dir),
            clock=clock,
            github_for=github_for,
            transport_for=transport_for,
        )

    def candidates(self):
        with self.engine.connect() as conn:
            pending = conn.execute(
                select(t.external_operation)
                .where(
                    t.external_operation.c.kind == "close_pr",
                    t.external_operation.c.status.in_(("intended", "unknown")),
                )
                .order_by(t.external_operation.c.created_at, t.external_operation.c.id)
            ).all()
            pulls = conn.execute(
                select(t.external_operation)
                .join(
                    t.request,
                    and_(
                        t.request.c.project_id == t.external_operation.c.project_id,
                        t.request.c.id == t.external_operation.c.request_id,
                        # Sau một lần sửa PR còn bản ghi của head cũ; chỉ bản hiện tại mới đối chiếu được.
                        t.request.c.head_sha == t.external_operation.c.head_sha,
                    ),
                )
                .where(
                    t.request.c.status == "pr_open",
                    t.external_operation.c.kind == "pull_request",
                    t.external_operation.c.status == "confirmed",
                )
                .order_by(t.external_operation.c.created_at, t.external_operation.c.id)
            ).all()
        return (*pending, *pulls)

    def __call__(self) -> bool:
        for row in self.candidates():
            receipt = row.receipt if isinstance(row.receipt, dict) else {}
            repository_id = receipt.get("repository_id")
            if not isinstance(repository_id, str) or not re.fullmatch(r"[A-Za-z0-9_-]+", repository_id):
                continue
            # Khóa riêng: vừa quan sát PR xong thì lệnh đóng vẫn được làm ngay.
            key = (row.project_id, f"{row.kind}:{row.request_id}")
            repo_key = (row.project_id, repository_id)
            if self.clock() < self.checked.get(key, float("-inf")) + 60:
                continue
            if self.clock() < self.waiting.get(repo_key, (0, 0))[0]:
                continue
            with repository_lock(self.engine, repository_id) as acquired:
                if not acquired:
                    continue
                self.checked[key] = self.clock()
                try:
                    github, transport, clone = self.resources(row, repository_id)
                    remote = Remote(owner=receipt["owner"], name=receipt["name"])
                    if row.kind == "close_pr":
                        self.close(row, github, transport, clone, remote)
                    else:
                        self.observe_external(row, github, transport, clone, remote)
                except Exception as exc:
                    self.defer(repo_key, exc)
                    code = (
                        exc.code
                        if isinstance(exc, (GitHubFailed, TransportFailed, CredentialRejected))
                        else "close_cycle_failed"
                    )
                    log.warning("close_cycle %s", code)
                return True
        return False

    def close(self, row, github, transport, clone, remote):
        with self.engine.connect() as conn:
            current = conn.execute(
                select(t.external_operation).where(
                    t.external_operation.c.project_id == row.project_id,
                    t.external_operation.c.id == row.id,
                )
            ).one()
        if current.status not in ("intended", "unknown"):
            return
        pull = github.get_pull(remote, current.receipt["number"])
        if pull.merged:
            self._external_merge(row, pull, transport, clone, remote)
            self.settle(row, "failed", "pull_merged")
            return
        if pull.state == "closed":
            self.confirm_close(row)
            return
        try:
            result = github.close_pull(remote, current.receipt["number"])
        except GitHubFailed as exc:
            if exc.code == "unknown_outcome":
                self.settle(row, "unknown")
            else:
                self.settle(row, "failed", exc.code)
            return
        if result.merged:
            self._external_merge(row, result, transport, clone, remote)
            self.settle(row, "failed", "pull_merged")
            return
        if result.state == "closed":
            self.confirm_close(row)
        else:
            self.settle(row, "unknown")

    def observe_external(self, row, github, transport, clone, remote):
        with self.engine.connect() as conn:
            request = conn.execute(
                select(t.request).where(
                    t.request.c.project_id == row.project_id, t.request.c.id == row.request_id
                )
            ).first()
        if request is None or request.status != "pr_open":
            return
        pull = github.get_pull(remote, row.receipt["number"])
        if pull.merged:
            self._external_merge(row, pull, transport, clone, remote)

    def _external_merge(self, row, pull, transport, clone, remote):
        if not pull.merge_commit_sha:
            return
        with self.engine.begin() as conn:
            request = conn.execute(
                select(t.request)
                .where(t.request.c.project_id == row.project_id, t.request.c.id == row.request_id)
                .with_for_update()
            ).first()
            if request is None or request.status != "pr_open":
                return
            if open_merge(conn, row.project_id) is not None:
                return
        receipt = row.receipt
        tuple_matches = (
            pull.head_repo_id == receipt.get("github_repo_id")
            and pull.base_ref == receipt.get("base_branch")
            and pull.head_ref == receipt.get("branch")
            and pull.head_sha == row.head_sha
            and pull.head_sha == request.head_sha
        )
        verified = False
        if tuple_matches and transport is not None and clone is not None:
            verified = tree_matches(
                clone,
                transport,
                remote,
                base_branch=receipt["base_branch"],
                merge_sha=pull.merge_commit_sha,
                head_sha=request.head_sha,
            )
        with self.engine.begin() as conn:
            from aegisflow.delivery.merge_state import lock_scaffold_repository

            lock_scaffold_repository(conn, row.project_id, row.request_id)
            locked = conn.execute(
                select(t.request)
                .where(t.request.c.project_id == row.project_id, t.request.c.id == row.request_id)
                .with_for_update()
            ).first()
            if locked is None or locked.status != "pr_open" or open_merge(conn, row.project_id) is not None:
                return
            record_merged(
                conn,
                locked,
                sha=pull.merge_commit_sha,
                source="external",
                verification="verified" if verified else "external_unverified",
                at=datetime.now(UTC),
                actor_id=None,
            )

    def settle(self, row, status, code=None):
        """Mã lỗi nằm trong biên nhận của lệnh đóng; `request.merge` chỉ nói về việc merge."""
        with self.engine.begin() as conn:
            conn.execute(
                update(t.external_operation)
                .where(
                    t.external_operation.c.project_id == row.project_id,
                    t.external_operation.c.id == row.id,
                    t.external_operation.c.status.in_(("intended", "unknown")),
                )
                .values(
                    status=status,
                    settled_at=func.now() if status == "failed" else None,
                    receipt=row.receipt | {"code": code} if code else row.receipt,
                )
            )

    def confirm_close(self, row):
        with self.engine.begin() as conn:
            current = conn.execute(
                select(t.request)
                .where(t.request.c.project_id == row.project_id, t.request.c.id == row.request_id)
                .with_for_update()
            ).first()
            if current is None:
                return
            if current.status == "pr_open":
                now = datetime.now(UTC)
                _cancel_remaining(conn, current, now, closed_reason="pr_closed")
                conn.execute(
                    update(t.request)
                    .where(t.request.c.project_id == row.project_id, t.request.c.id == row.request_id)
                    .values(
                        status="cancelled",
                        current_stage_id=None,
                        policy_epoch=current.policy_epoch + 1,
                        revision=current.revision + 1,
                        updated_at=now,
                    )
                )
            conn.execute(
                update(t.external_operation)
                .where(
                    t.external_operation.c.project_id == row.project_id,
                    t.external_operation.c.id == row.id,
                    t.external_operation.c.status.in_(("intended", "unknown")),
                )
                .values(status="confirmed", settled_at=func.now())
            )
            if current.status == "pr_open":
                append_event(
                    conn,
                    row.project_id,
                    "request.pr_closed",
                    {"requestId": row.request_id},
                    actor_id=row.receipt.get("actor_id"),
                )
