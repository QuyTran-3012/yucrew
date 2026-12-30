"""Theo dõi PR đã giao mà không giữ khóa khi gọi ngoài."""

import logging
import re
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path
from time import monotonic

from sqlalchemy import and_, select

from aegisflow.db import tables as t
from aegisflow.delivery.credentials import CredentialRejected, credential_ref, token_file
from aegisflow.delivery.github_api import GitHubClient, GitHubFailed
from aegisflow.delivery.pr_watch import observe, record_observation
from aegisflow.delivery.transport import Transport, TransportFailed

log = logging.getLogger(__name__)


class PullWatch:
    def __init__(
        self,
        engine,
        *,
        data_dir: Path,
        clock=monotonic,
        github_for: Callable[[Path], GitHubClient] = GitHubClient,
        transport_for: Callable[[Path], Transport] = Transport,
    ):
        self.engine, self.data_dir, self.clock = engine, data_dir, clock
        self.github_for, self.transport_for = github_for, transport_for
        self.checked: dict[tuple[str, str], float] = {}
        self.waiting: dict[tuple[str, str], tuple[float, int]] = {}

    def __call__(self) -> bool:
        with self.engine.connect() as conn:
            rows = conn.execute(
                select(t.external_operation, t.request.c.base_sha.label("request_base"), t.request.c.merge)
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
                    t.external_operation.c.kind == "pull_request",
                    t.external_operation.c.status == "confirmed",
                )
            ).all()
        now = self.clock()
        candidates = []
        for row in rows:
            receipt = row.receipt if isinstance(row.receipt, dict) else {}
            repo = receipt.get("repository_id")
            if not isinstance(repo, str) or not re.fullmatch(r"[A-Za-z0-9_-]+", repo):
                continue
            key, repo_key = (row.project_id, row.request_id), (row.project_id, repo)
            if isinstance(row.merge, dict) and row.merge.get("state") == "merged":
                continue
            if now < self.checked.get(key, float("-inf")) + 60 or now < self.waiting.get(repo_key, (0, 0))[0]:
                continue
            candidates.append((self.checked.get(key, float("-inf")), row, key, repo_key))
        if not candidates:
            return False
        _, row, key, repo_key = min(candidates, key=lambda item: (item[0], item[2]))
        self.checked[key] = now
        try:
            github, transport, clone = self.resources(row, repo_key[1])
            if not row.request_base or not row.head_sha:
                raise CredentialRejected("repository_unavailable")
            result = observe(
                github,
                transport,
                clone,
                operation=row,
                head_sha=row.head_sha,
                base_sha=row.request_base,
            )
            with self.engine.begin() as conn:
                record_observation(
                    conn,
                    project_id=row.project_id,
                    request_id=row.request_id,
                    head_sha=row.head_sha,
                    observation=result,
                    at=datetime.now(UTC),
                )
            self.waiting.pop(repo_key, None)
        except Exception as exc:
            self.defer(repo_key, exc)
            code = (
                exc.code
                if isinstance(exc, (GitHubFailed, TransportFailed, CredentialRejected))
                else "watch_failed"
            )
            log.warning("pull_watch %s", code)
        return True

    def resources(self, row, repository_id):
        with self.engine.connect() as conn:
            binding = conn.execute(
                select(t.repository_binding).where(
                    t.repository_binding.c.project_id == row.project_id,
                    t.repository_binding.c.id == repository_id,
                    t.repository_binding.c.archived_at.is_(None),
                    t.repository_binding.c.status == "ready",
                )
            ).first()
        if binding is None:
            raise CredentialRejected("repository_unavailable")
        token = token_file(self.data_dir, credential_ref(row.project_id, binding.profile_ref))
        return self.github_for(token), self.transport_for(token), self.data_dir / "clones" / repository_id

    def defer(self, repo_key, exc=None):
        previous = self.waiting.get(repo_key, (0, 0))[1]
        delay = min(900, previous * 2 if previous else 60)
        if isinstance(exc, GitHubFailed) and exc.retry_after is not None:
            delay = min(900, max(0, exc.retry_after))
        self.waiting[repo_key] = (self.clock() + delay, delay)
