"""Vòng merge: giữ ý định trước khi gọi ngoài, đối soát trước khi thử lại."""

import copy
import logging
import re
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from pathlib import Path
from time import monotonic

from sqlalchemy import and_, func, select, update

from aegisflow.db import tables as t
from aegisflow.delivery.credentials import CredentialRejected
from aegisflow.delivery.github_api import GitHubClient, GitHubFailed
from aegisflow.delivery.locks import repository_lock
from aegisflow.delivery.merge import perform_merge, tree_matches
from aegisflow.delivery.merge_state import (
    MergeState,
    intend_merge,
    intent_blockers,
    open_close,
    open_merge,
    record_merged,
)
from aegisflow.delivery.pr_text import _redact_finished, _title
from aegisflow.delivery.pr_watch import observe, record_observation
from aegisflow.delivery.transport import Remote, Transport, TransportFailed
from aegisflow.orchestration.pull_watch import PullWatch

log = logging.getLogger(__name__)


class MergeCycle(PullWatch):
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
        self.settings = settings

    def candidates(self):
        with self.engine.connect() as conn:
            pending = conn.execute(
                select(t.external_operation)
                .where(
                    t.external_operation.c.kind == "merge",
                    t.external_operation.c.status.in_(("intended", "unknown")),
                )
                .order_by(t.external_operation.c.created_at, t.external_operation.c.id)
            ).all()
            ready = []
            if self.settings.merge == "on" and self.settings.github == "real":
                ready = conn.execute(
                    select(t.external_operation)
                    .join(
                        t.request,
                        and_(
                            t.request.c.project_id == t.external_operation.c.project_id,
                            t.request.c.id == t.external_operation.c.request_id,
                            t.request.c.head_sha == t.external_operation.c.head_sha,
                        ),
                    )
                    .where(
                        t.request.c.status == "pr_open",
                        t.request.c.merge["state"].astext == "waiting_github",
                        t.external_operation.c.kind == "pull_request",
                        t.external_operation.c.status == "confirmed",
                    )
                    .order_by(t.external_operation.c.created_at, t.external_operation.c.id)
                ).all()
        return (*pending, *ready)

    def __call__(self) -> bool:
        for row in self.candidates():
            receipt = row.receipt or {}
            repo = receipt.get("repository_id")
            if not isinstance(repo, str) or not re.fullmatch(r"[A-Za-z0-9_-]+", repo):
                continue
            key, repo_key = (row.project_id, row.request_id), (row.project_id, repo)
            if (
                self.clock() < self.checked.get(key, float("-inf")) + 60
                or self.clock() < self.waiting.get(repo_key, (0, 0))[0]
            ):
                continue
            with repository_lock(self.engine, repo) as acquired:
                if not acquired:
                    continue
                self.checked[key] = self.clock()
                try:
                    github, transport, clone = self.resources(row, repo)
                    remote = Remote(owner=receipt["owner"], name=receipt["name"])
                    if row.kind == "merge":
                        self.reconcile(row, github, transport, clone, remote)
                    else:
                        self.start(row, github, transport, clone, remote)
                except Exception as exc:
                    if row.kind == "merge":
                        self.settle(row, "unknown")
                    self.defer(repo_key, exc)
                    code = (
                        exc.code
                        if isinstance(exc, (GitHubFailed, TransportFailed, CredentialRejected))
                        else "merge_failed"
                    )
                    log.warning("merge_cycle %s", code)
                return True
        return False

    def locked_request(self, conn, row):
        return conn.execute(
            select(t.request)
            .where(t.request.c.project_id == row.project_id, t.request.c.id == row.request_id)
            .with_for_update()
        ).one()

    def reasons(self, conn, request, reasons):
        if (
            request.merge
            and request.merge.get("state") == "waiting_github"
            and request.merge.get("reasons", []) != list(reasons)
        ):
            state = MergeState(
                state="waiting_github", reasons=tuple(reasons), checked_at=datetime.now(UTC).isoformat()
            )
            conn.execute(
                update(t.request)
                .where(t.request.c.project_id == request.project_id, t.request.c.id == request.id)
                .values(merge=state.to_row())
            )

    def settle(self, row, status, reasons=()):
        with self.engine.begin() as conn:
            request = self.locked_request(conn, row)
            conn.execute(
                update(t.external_operation)
                .where(
                    t.external_operation.c.project_id == row.project_id,
                    t.external_operation.c.id == row.id,
                    t.external_operation.c.status.in_(("intended", "unknown")),
                )
                .values(status=status, settled_at=func.now() if status in ("failed", "confirmed") else None)
            )
            if reasons:
                self.reasons(conn, request, reasons)

    def reconcile(self, row, github, transport, clone, remote):
        # Ý định có thể đã được worker khác hoàn tất khi ta đang chờ khóa phiên.
        with self.engine.connect() as conn:
            current = conn.execute(
                select(t.external_operation).where(
                    t.external_operation.c.project_id == row.project_id, t.external_operation.c.id == row.id
                )
            ).one()
        if current.status not in ("intended", "unknown"):
            return
        pull = github.get_pull(remote, row.receipt["number"])
        if pull.merged:
            if pull.head_sha == row.head_sha and pull.merge_commit_sha:
                self.finish(row, pull.merge_commit_sha, transport, clone, remote)
            else:
                self.settle(row, "unknown")
        else:
            with self.engine.connect() as conn:
                now = conn.scalar(select(func.clock_timestamp()))
            self.settle(row, "failed" if now - current.created_at > timedelta(seconds=60) else "unknown")
            self.defer((row.project_id, row.receipt["repository_id"]))

    def start(self, row, github, transport, clone, remote):
        with self.engine.connect() as conn:
            request = conn.execute(
                select(t.request).where(
                    t.request.c.project_id == row.project_id, t.request.c.id == row.request_id
                )
            ).one()
            if open_merge(conn, row.project_id) is not None:
                return
            failed = conn.execute(
                select(t.external_operation.c.settled_at).where(
                    t.external_operation.c.project_id == row.project_id,
                    t.external_operation.c.request_id == row.request_id,
                    t.external_operation.c.kind == "merge",
                    t.external_operation.c.status == "failed",
                    t.external_operation.c.settled_at > func.now() - timedelta(seconds=60),
                )
            ).first()
        if failed or request.status != "pr_open" or request.head_sha != row.head_sha:
            return
        info = github.repository(remote)
        if info.id != row.receipt["github_repo_id"] or info.archived or not (info.can_read and info.can_push):
            with self.engine.begin() as conn:
                self.reasons(conn, self.locked_request(conn, row), ("repository_unavailable",))
            return
        observation = observe(
            github, transport, clone, operation=row, head_sha=request.head_sha, base_sha=request.base_sha
        )
        with self.engine.begin() as conn:
            record_observation(
                conn,
                project_id=row.project_id,
                request_id=row.request_id,
                head_sha=row.head_sha,
                observation=observation,
                at=datetime.now(UTC),
            )
        if observation.reasons:
            with self.engine.begin() as conn:
                self.reasons(conn, self.locked_request(conn, row), observation.reasons)
            return
        with self.engine.begin() as conn:
            binding = conn.execute(
                select(t.repository_binding)
                .where(
                    t.repository_binding.c.project_id == row.project_id,
                    t.repository_binding.c.id == row.receipt["repository_id"],
                )
                .with_for_update()
            ).one()
            request = self.locked_request(conn, row)
            reasons = self.validate(conn, request, row, binding)
            if reasons:
                self.reasons(conn, request, reasons)
                return
            if open_close(conn, row.project_id, row.request_id) is not None:
                return
            self.reasons(conn, request, ())
            operation = intend_merge(
                conn,
                project_id=row.project_id,
                request_id=row.request_id,
                base_sha=request.base_sha,
                head_sha=request.head_sha,
                receipt=row.receipt,
            )
        if operation is None or operation.status != "intended":
            return
        github = self.checked_client(operation, github)
        outcome = perform_merge(
            github,
            remote,
            number=row.receipt["number"],
            head_sha=row.head_sha,
            title=_title(request.key, request.title),
            body=_redact_finished(f"Base: {request.base_sha}\nHead: {request.head_sha}"),
        )
        if outcome.state == "merged":
            try:
                self.finish(operation, outcome.sha, transport, clone, remote)
            except Exception:
                self.settle(operation, "unknown")
                raise
        else:
            self.settle(
                operation,
                "failed" if outcome.state == "refused" else "unknown",
                (outcome.code or "unknown_outcome",),
            )
            self.defer(
                (row.project_id, row.receipt["repository_id"]),
                GitHubFailed(outcome.code or "unknown_outcome", outcome.retry_after),
            )

    def validate(self, conn, request, row, binding):
        return intent_blockers(conn, request, row, binding, self.settings)

    def checked_client(self, row, github):
        """Mỗi lần đọc lại PR đều so nhánh nguồn, nhánh đích và repo với biên nhận."""
        client = copy.copy(github)

        def get_pull(remote, number):
            pull = github.get_pull(remote, number)
            if (
                pull.base_ref != row.receipt["base_branch"]
                or pull.head_ref != row.receipt["branch"]
                or pull.head_repo_id != row.receipt["github_repo_id"]
            ):
                raise GitHubFailed("unknown_outcome" if pull.merged else "pull_changed")
            return pull

        client.get_pull = get_pull

        return client

    def finish(self, row, sha, transport, clone, remote):
        verified = tree_matches(
            clone,
            transport,
            remote,
            base_branch=row.receipt["base_branch"],
            merge_sha=sha,
            head_sha=row.head_sha,
        )
        with self.engine.begin() as conn:
            from aegisflow.delivery.merge_state import lock_scaffold_repository

            lock_scaffold_repository(conn, row.project_id, row.request_id)
            request = self.locked_request(conn, row)
            conn.execute(
                update(t.external_operation)
                .where(
                    t.external_operation.c.project_id == row.project_id, t.external_operation.c.id == row.id
                )
                .values(status="confirmed", settled_at=func.now(), receipt=row.receipt | {"sha": sha})
            )
            record_merged(
                conn,
                request,
                sha=sha,
                source="aegisflow",
                verification="verified" if verified else "external_unverified",
                at=datetime.now(UTC),
                actor_id=None,
            )
