"""Kiểm ảnh hưởng trong verify; không cấp quyền hay vòng sửa mới."""

import time
from collections.abc import Callable
from pathlib import Path

from sqlalchemy import Engine, select

from aegisflow.contracts.artifacts import Plan
from aegisflow.contracts.impact import ImpactCounts, ImpactResult
from aegisflow.db import tables as t
from aegisflow.execution.adapter import StageInput
from aegisflow.orchestration.code_graph import graph_identity, state
from aegisflow.orchestration.graph_cycle import image_digest
from aegisflow.quality.impact import (
    _ImpactDeadline,
    check_impact,
    compare_import_cycles,
)
from aegisflow.runtime.code_graph import GraphError, QueryResult, parse_sources, query_many
from aegisflow.settings import Settings


class VerifyImpact:
    def __init__(
        self,
        engine: Engine,
        settings: Settings,
        stage_input: StageInput,
        plan: Plan,
        clone: Path,
        install: str,
        stop: Callable[[], bool],
    ):
        self.engine, self.settings, self.input = engine, settings, stage_input
        self.plan, self.clone, self.install, self.stop = plan, clone, install, stop
        self.repository: str | None = None
        self.before: str | None = None
        self.after: str | None = None
        self.budget = 60.0

    def _ask(self, repo, data_dir, repository, commit, questions, **kwargs):
        if self.repository is None:
            return tuple(QueryResult(state="failed", code="graph_unavailable") for _ in questions)
        try:
            with self.engine.connect() as conn:
                ready = (
                    state(conn, data_dir, self.input.project_id, self.repository, commit)["state"] == "ready"
                )
        except Exception:
            return tuple(QueryResult(state="failed", code="graph_unavailable") for _ in questions)
        if not ready:
            return tuple(QueryResult(state="failed", code="graph_not_ready") for _ in questions)
        return query_many(repo, data_dir, repository, commit, questions, **kwargs)

    def __call__(self, before: str, after: str) -> ImpactResult:
        started = time.monotonic()
        self.before, self.after = before, after
        try:
            with self.engine.connect() as conn:
                binding = conn.execute(
                    select(t.repository_binding.c.id, t.repository_binding.c.code_map).where(
                        t.repository_binding.c.project_id == self.input.project_id,
                        t.repository_binding.c.archived_at.is_(None),
                    )
                ).first()
        except Exception:
            binding = None
        self.repository = binding.id if binding is not None and binding.code_map else None
        identity = (
            graph_identity(self.input.project_id, self.repository) if self.repository else "unavailable"
        )
        image = None
        resolved = False

        def remaining():
            seconds = 60.0 - (time.monotonic() - started)
            if seconds <= 0 or self.stop():
                raise _ImpactDeadline
            return seconds

        def parser(sources):
            nonlocal image, resolved
            if not resolved:
                resolved = True
                # Resolver dùng cùng quy tắc GraphCycle; chừa đủ hạn inspect tối đa 10 giây.
                if remaining() > 10:
                    try:
                        image = image_digest(self.settings.graph_image)
                    except GraphError:
                        pass
            if image is None:
                return (None,) * len(sources)
            return parse_sources(
                sources, install=self.install, image=image, stop=self.stop, deadline_s=remaining()
            )

        allowed = tuple(
            p
            for task in self.plan.tasks
            if self.input.task_key is None or task.key == self.input.task_key
            for p in task.allowed_files
        )
        try:
            return check_impact(
                self.clone,
                self.settings.data_dir,
                identity,
                before,
                after,
                install=self.install,
                allowed_files=allowed,
                ask=self._ask,
                syntax_parser=parser,
                stop=self.stop,
                deadline_s=remaining(),
                defer_cycles=True,
            )
        except _ImpactDeadline:
            return ImpactResult(
                state="not_checked",
                mode="without_map",
                counts=ImpactCounts(not_checked=1),
                reasons=("deadline",),
            )
        finally:
            self.budget = max(0.0, 60.0 - (time.monotonic() - started))

    def finish(self, result: ImpactResult) -> ImpactResult:
        if "cycles_not_checked" not in result.reasons or "deadline" in result.reasons:
            return result
        if self.before is None or self.after is None:
            return result
        deadline = time.monotonic() + self.budget

        def remaining():
            seconds = deadline - time.monotonic()
            if seconds <= 0 or self.stop():
                raise _ImpactDeadline
            return seconds

        try:
            cycles = compare_import_cycles(
                self.clone,
                self.settings.data_dir,
                graph_identity(self.input.project_id, self.repository) if self.repository else "unavailable",
                self.before,
                self.after,
                install=self.install,
                ask=self._ask,
                remaining=remaining,
                stop=self.stop,
            )
        except (_ImpactDeadline, TimeoutError):
            return result.model_copy(
                update={
                    "state": "not_checked",
                    "code": None,
                    "reasons": tuple(sorted({*result.reasons, "deadline"})),
                }
            )
        cycles, complete_cycles = cycles
        cycles = tuple(sorted({*result.new_cycles, *cycles}))[:100]
        try:
            remaining()
        except _ImpactDeadline:
            return result.model_copy(
                update={
                    "new_cycles": cycles,
                    "state": "not_checked",
                    "code": None,
                    "reasons": tuple(sorted({*result.reasons, "deadline"})),
                }
            )
        if not complete_cycles:
            return result.model_copy(update={"new_cycles": cycles})
        reasons = tuple(r for r in result.reasons if r != "cycles_not_checked")
        counts = result.counts.model_copy(update={"not_checked": max(0, result.counts.not_checked - 1)})
        checked = not (counts.not_checked or counts.unknown)
        return result.model_copy(
            update={
                "new_cycles": cycles,
                "reasons": reasons,
                "counts": counts,
                "state": "broken" if result.code else "ok" if checked else "not_checked",
            }
        )
