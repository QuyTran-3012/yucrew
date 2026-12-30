"""Biến thể thực thi giữ snapshot sống; chuẩn bị trước mọi khóa request."""

from collections import OrderedDict
from collections.abc import Callable
from pathlib import Path
from threading import RLock
from typing import Any

from sqlalchemy import Engine, func, select

from aegisflow.context import agent_versions
from aegisflow.context.agent_bundle import AgentVersionError, LoadedVersion
from aegisflow.context.config import ContextConfig
from aegisflow.contracts.base import Contract, FrozenMap
from aegisflow.db import tables as t
from aegisflow.orchestration.policy import EnginePolicy
from aegisflow.orchestration.registry import Registry
from aegisflow.orchestration.schedule import block_request

RegistryResolver = Callable[[str | None], Registry]


class Variant(Contract):
    adapter: Any
    registry: Registry
    policy: EnginePolicy
    loaded: LoadedVersion | None = None

    @property
    def version(self) -> str | None:
        return self.policy.subject_version

    @property
    def config(self) -> ContextConfig | None:
        return self.loaded.config if self.loaded else None

    @property
    def skill_roots(self) -> FrozenMap[str, Path]:
        return self.loaded.skill_roots if self.loaded else {}

    @property
    def knowledge(self) -> str | None:
        return self.loaded.knowledge if self.loaded else None


class AgentRuntime:
    def __init__(self, engine, adapter, registry, policy, *, factory=None):
        self.engine = engine
        self._installed_args = dict(adapter=adapter, registry=registry, policy=policy)
        self._installed: Variant | None = None
        self.factory = factory
        self._cache: OrderedDict[str, Variant] = OrderedDict()
        self._lock = RLock()

    @property
    def installed(self) -> Variant:
        if self._installed is None:
            policy = self._installed_args["policy"]
            self._installed = (
                self.variant(policy.subject_version)
                if self.factory is not None and policy.subject_version is not None
                else Variant(**self._installed_args)
            )
        return self._installed

    def variant(self, version: str | None) -> Variant:
        if version is None:
            return self.installed
        # Không có khóa DB; không công bố biến thể đang dựng dở.
        with self._lock:
            if version in self._cache:
                self._cache.move_to_end(version)
                return self._cache[version]
            with self.engine.connect() as conn:
                row = conn.execute(
                    select(t.agent_snapshot).where(t.agent_snapshot.c.version == version)
                ).first()
            loaded = agent_versions.load(row)
            if self.factory is None:
                from aegisflow.execution.fake_adapter import FakeAdapter

                adapter = FakeAdapter(loaded.registry)
            else:
                adapter = self.factory(loaded)
            policy = self._installed_args["policy"].model_copy(
                update={
                    "subject_version": loaded.version,
                    "model_defaults": tuple(
                        (m.cli, m.tier, m.model) for m in loaded.model_defaults if m.model is not None
                    ),
                }
            )
            result = Variant(adapter=adapter, registry=loaded.registry, policy=policy, loaded=loaded)
            self._cache[version] = result
            while len(self._cache) > 8:
                self._cache.popitem(last=False)
            return result

    def policy(self, version: str | None) -> EnginePolicy:
        return self.variant(version).policy

    def registry(self, version: str | None) -> Registry:
        return self.variant(version).registry

    def run(self, engine, store, project_id, run_id, worker_id, **kwargs) -> str:
        from aegisflow.orchestration.execute import run_stage

        with engine.connect() as conn:
            request_id = conn.scalar(
                select(t.stage_run.c.request_id).where(
                    t.stage_run.c.project_id == project_id, t.stage_run.c.id == run_id
                )
            )
        if request_id is None:
            return "missing"
        # Claim có thể nhận pin cho request cũ; giao lại ngay với snapshot đúng.
        for _ in range(2):
            prepared = prepare_registry(
                engine, project_id, request_id, self._installed_args["registry"], self.registry
            )
            if prepared is None:
                return "snapshot_unavailable"
            version, _registry = prepared
            variant = self.variant(version)
            outcome = run_stage(
                engine,
                store,
                variant.adapter,
                variant.registry,
                variant.policy,
                project_id,
                run_id,
                worker_id,
                context_config=variant.config,
                **kwargs,
            )
            if outcome != "version_not_loaded":
                return outcome
        return "version_not_loaded"


def prepare_registry(
    engine: Engine,
    project_id: str,
    request_id: str,
    installed: Registry | None,
    resolver: RegistryResolver | None,
    *,
    observed=None,
    fallback: bool = False,
) -> tuple[str | None, Registry] | None:
    """`fallback`: bản hỏng vẫn chặn request, nhưng bên gọi nhận registry đang cài để thu hồi lượt chạy."""
    row = observed
    if row is None:
        with engine.connect() as conn:
            row = conn.execute(
                select(t.request.c.agent_version, t.request.c.status).where(
                    t.request.c.project_id == project_id, t.request.c.id == request_id
                )
            ).first()
    if row is None:
        return None
    version, status = row
    try:
        selected = resolver(version) if resolver else installed
        assert selected is not None
        return version, selected
    except OSError:
        return None
    except AgentVersionError as error:
        with engine.begin() as conn:
            current = conn.execute(
                select(t.request)
                .where(t.request.c.project_id == project_id, t.request.c.id == request_id)
                .with_for_update()
            ).first()
            if (
                current is not None
                and current.agent_version == version
                and current.status == status
                and status in ("planning", "running", "waiting_approval", "waiting_quota", "pr_open")
            ):
                block_request(
                    conn, current, error.code, conn.execute(select(func.clock_timestamp())).scalar_one()
                )
        return (version, installed) if fallback and installed is not None else None
