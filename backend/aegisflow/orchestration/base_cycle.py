"""Theo dõi thay đổi base của các PR đang mở."""

import logging
import re
from collections.abc import Callable
from datetime import UTC, datetime
from hashlib import sha256
from pathlib import Path
from time import monotonic
from types import SimpleNamespace

from sqlalchemy import and_, exists, func, select, update

from aegisflow.api.blobs import BlobStore
from aegisflow.api.decisions import expand_tasks, request_steps
from aegisflow.contracts.artifacts import ArtifactError, Plan
from aegisflow.db import tables as t
from aegisflow.delivery.candidate import Checkpoint
from aegisflow.delivery.carryover import BaseDecision, assess_base
from aegisflow.delivery.checkpoints import accepted_diffs
from aegisflow.delivery.credentials import CredentialRejected
from aegisflow.delivery.github_api import GitHubClient, GitHubFailed
from aegisflow.delivery.locks import repository_lock
from aegisflow.delivery.merge_state import open_merge
from aegisflow.delivery.transport import Remote, Transport, TransportFailed
from aegisflow.manager.plan_approval import inherited_versions
from aegisflow.orchestration.agent_runtime import prepare_registry
from aegisflow.orchestration.base_change import apply_base_change, impact_for
from aegisflow.orchestration.dependencies import sync_waiting
from aegisflow.orchestration.pull_watch import PullWatch
from aegisflow.orchestration.registry import load_registry
from aegisflow.orchestration.schedule import first_final

log = logging.getLogger(__name__)


class BaseCycle(PullWatch):
    def __init__(
        self,
        engine,
        settings,
        *,
        data_dir=None,
        clock=monotonic,
        github_for: Callable[[Path], GitHubClient] = GitHubClient,
        transport_for: Callable[[Path], Transport] = Transport,
        resolver=None,
    ):
        super().__init__(
            engine,
            data_dir=Path(data_dir or settings.data_dir),
            clock=clock,
            github_for=github_for,
            transport_for=transport_for,
        )
        self.settings = settings
        self.resolver = resolver

    def candidates(self):
        with self.engine.connect() as conn:
            opened = conn.execute(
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
                    t.request.c.status.in_(("pr_open", "running")),
                    t.external_operation.c.kind == "pull_request",
                    t.external_operation.c.status == "confirmed",
                )
                .order_by(t.external_operation.c.created_at, t.external_operation.c.id)
            ).all()
            latest = (
                select(t.plan.c.payload)
                .where(t.plan.c.project_id == t.request.c.project_id, t.plan.c.request_id == t.request.c.id)
                .order_by(t.plan.c.version.desc())
                .limit(1)
                .scalar_subquery()
            )
            held = conn.execute(
                select(
                    t.request,
                    t.repository_binding.c.id.label("repository_id"),
                    t.repository_binding.c.identity,
                    t.repository_binding.c.default_branch,
                    latest.label("payload"),
                )
                .join(t.repository_binding, t.repository_binding.c.project_id == t.request.c.project_id)
                .where(
                    t.request.c.status == "running",
                    t.request.c.current_stage_id.is_(None),
                    t.request.c.base_sha.is_not(None),
                    t.repository_binding.c.status == "ready",
                    t.repository_binding.c.archived_at.is_(None),
                    t.repository_binding.c.remote_sha.is_not(None),
                    t.repository_binding.c.remote_sha != t.request.c.base_sha,
                    ~exists().where(
                        t.stage_run.c.project_id == t.request.c.project_id,
                        t.stage_run.c.request_id == t.request.c.id,
                        t.stage_run.c.status.in_(("queued", "running")),
                    ),
                )
            ).all()
        candidates = list(opened)
        seen = {(row.project_id, row.request_id) for row in opened}
        for row in held:
            prepared = prepare_registry(
                self.engine,
                row.project_id,
                row.id,
                load_registry(Path(__file__).resolve().parents[3]) if self.resolver is None else None,
                self.resolver,
            )
            if prepared is None:
                continue
            _, registry = prepared
            tasks = {item["key"]: item["depends_on"] for item in (row.payload or {}).get("tasks", ())}
            steps = expand_tasks(registry, row, tasks)[0]
            final = registry.workflows[row.workflow].final.stages
            first = first_final(steps, len(final))
            if row.cursor != first or (row.project_id, row.id) in seen:
                continue
            try:
                remote = Remote.from_identity(row.identity)
            except ValueError:
                continue
            candidates.append(
                SimpleNamespace(
                    project_id=row.project_id,
                    request_id=row.id,
                    head_sha=row.head_sha,
                    receipt={
                        "repository_id": row.repository_id,
                        "owner": remote.owner,
                        "name": remote.name,
                        "base_branch": row.default_branch,
                    },
                )
            )
        return candidates

    def __call__(self) -> bool:
        if self.settings.github != "real":
            return False
        if sync_waiting(self):
            return True
        for row in self.candidates():
            receipt = row.receipt if isinstance(row.receipt, dict) else {}
            repo = receipt.get("repository_id")
            if not isinstance(repo, str) or not re.fullmatch(r"[A-Za-z0-9_-]+", repo):
                continue
            key, repo_key = (row.project_id, row.request_id), (row.project_id, repo)
            if (
                self.clock() < self.checked.get(key, float("-inf")) + 60
                or self.clock() < self.waiting.get(repo_key, (0, 0))[0]
            ):
                continue
            # Đọc và giải nén bản cấu hình trước khi giữ khóa repository.
            prepared = prepare_registry(
                self.engine,
                row.project_id,
                row.request_id,
                load_registry(Path(__file__).resolve().parents[3]) if self.resolver is None else None,
                self.resolver,
            )
            if prepared is None:
                self.checked[key] = self.clock()
                continue
            with repository_lock(self.engine, repo) as acquired:
                if not acquired:
                    continue
                self.checked[key] = self.clock()
                try:
                    self.process(row, repo, prepared)
                    self.waiting.pop(repo_key, None)
                except Exception as exc:
                    self.defer(repo_key, exc)
                    code = (
                        exc.code
                        if isinstance(exc, (GitHubFailed, TransportFailed, CredentialRejected))
                        else "base_cycle_failed"
                    )
                    log.warning("base_cycle %s", code)
                return True
        return False

    def process(self, row, repo, prepared):
        pin, registry = prepared
        with self.engine.connect() as conn:
            request = conn.execute(
                select(t.request).where(
                    t.request.c.project_id == row.project_id, t.request.c.id == row.request_id
                )
            ).first()
            binding = conn.execute(
                select(t.repository_binding).where(
                    t.repository_binding.c.project_id == row.project_id,
                    t.repository_binding.c.id == repo,
                    t.repository_binding.c.status == "ready",
                    t.repository_binding.c.archived_at.is_(None),
                )
            ).first()
            if (
                request is None
                or request.status not in ("pr_open", "running")
                or request.head_sha != row.head_sha
                or binding is None
                or open_merge(conn, row.project_id) is not None
            ):
                return
            if request.agent_version != pin:
                return
            steps = request_steps(conn, registry, request)
            final = registry.workflows[request.workflow].final.stages
            if not final or request.cursor < len(steps) - len(final):
                return
        if request.base_sha is None:
            return
        _, transport, clone = self.resources(row, repo)
        receipt = row.receipt
        remote = Remote(owner=receipt["owner"], name=receipt["name"])
        branch = receipt["base_branch"]
        ref = f"refs/heads/{branch}"
        tip = transport.ls_remote(clone, remote, (ref,)).get(ref)
        if tip is None:
            raise TransportFailed("remote_invalid")
        if tip == request.base_sha:
            if request.status == "pr_open":
                return
            # Đang chờ vì binding ghi một commit khác: sửa lại để bước cuối được chạy.
            with self.engine.begin() as conn:
                updated = conn.execute(
                    update(t.repository_binding)
                    .where(
                        t.repository_binding.c.project_id == row.project_id,
                        t.repository_binding.c.id == repo,
                        t.repository_binding.c.epoch == binding.epoch,
                        t.repository_binding.c.status == "ready",
                        t.repository_binding.c.archived_at.is_(None),
                    )
                    .values(remote_sha=tip, remote_fetched_at=func.clock_timestamp())
                )
                if updated.rowcount == 1 and tip != binding.remote_sha:
                    from aegisflow.orchestration.code_graph import queue

                    queue(conn, row.project_id, repo, tip, "base_moved")
            return
        new = transport.fetch(clone, remote, branch, "refs/aegisflow/remote/base")
        with self.engine.begin() as conn:
            updated = conn.execute(
                update(t.repository_binding)
                .where(
                    t.repository_binding.c.project_id == row.project_id,
                    t.repository_binding.c.id == repo,
                    t.repository_binding.c.epoch == binding.epoch,
                    t.repository_binding.c.status == "ready",
                    t.repository_binding.c.archived_at.is_(None),
                )
                .values(remote_sha=new, remote_fetched_at=func.clock_timestamp())
            )
            if updated.rowcount != 1:
                return
            if new != binding.remote_sha:
                from aegisflow.orchestration.code_graph import queue

                queue(conn, row.project_id, repo, new, "base_moved")
        with self.engine.connect() as conn:
            assessed = conn.execute(
                select(t.request).where(
                    t.request.c.project_id == row.project_id, t.request.c.id == row.request_id
                )
            ).first()
            if (
                assessed is None
                or assessed.agent_version != pin
                or assessed.status != request.status
                or assessed.head_sha != row.head_sha
                or assessed.base_sha is None
                or assessed.base_sha == new
            ):
                return
            plan_row = conn.execute(
                select(t.plan)
                .where(t.plan.c.project_id == row.project_id, t.plan.c.request_id == row.request_id)
                .order_by(t.plan.c.version.desc())
                .limit(1)
            ).first()
            if plan_row is None:
                return
            store = BlobStore(self.data_dir)
            impact = impact_for(conn, store, clone, assessed)
            diffs = accepted_diffs(
                conn,
                row.project_id,
                row.request_id,
                plan_row.version,
                versions=inherited_versions(conn, row.project_id, row.request_id, plan_row.version),
            )
            try:
                plan = Plan.model_validate(plan_row.payload)
                if set(diffs) != {task.key for task in plan.tasks}:
                    raise ValueError("checkpoint_missing")
                checkpoints = []
                for task in plan.tasks:
                    digest = diffs[task.key].blob_sha256
                    with store.open(digest) as handle:
                        patch = handle.read()
                    if sha256(patch).hexdigest() != digest:
                        raise ValueError("checkpoint_corrupt")
                    checkpoints.append(
                        Checkpoint(
                            task_key=task.key,
                            depends_on=task.depends_on,
                            allowed_files=task.allowed_files,
                            patch=patch,
                            patch_sha256=digest,
                        )
                    )
            except (ArtifactError, OSError, ValueError):
                impact, checkpoints = None, []
        now = datetime.now(UTC)
        decision = (
            BaseDecision(
                outcome="stale",
                reason="current_state_commit_changed",
                changed_paths=(),
                overlap=(),
                patch_applies=None,
            )
            if assessed.current_state_ceiling is not None
            else assess_base(
                clone,
                assessed.base_sha,
                new,
                impact=impact,
                refactor_ui=assessed.workflow == "refactor" and assessed.touches_ui,
                checkpoints=tuple(checkpoints),
                message="AegisFlow base assessment",
                at=now,
            )
        )
        with self.engine.begin() as conn:
            apply_base_change(
                conn,
                registry,
                row.request_id,
                from_base=assessed.base_sha,
                to_base=new,
                assessed=assessed,
                plan_version=plan_row.version,
                decision=decision,
                now=now,
            )
