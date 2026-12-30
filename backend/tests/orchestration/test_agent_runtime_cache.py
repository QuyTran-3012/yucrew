from concurrent.futures import ThreadPoolExecutor
from threading import Barrier

from sqlalchemy import select

from aegisflow.context import agent_versions as av
from aegisflow.db import tables as t
from aegisflow.execution.fake_adapter import FakeAdapter
from aegisflow.orchestration.agent_runtime import AgentRuntime
from aegisflow.orchestration.policy import EnginePolicy
from tests.context.test_agent_versions import product as product


def test_variants_are_atomic_and_hold_loaded_version(engine, db, product):
    bundle = av.installed_bundle(*product)
    with engine.begin() as conn:
        av.save(conn, bundle, "installed", bundle.version)
    loaded = []

    def build(version):
        loaded.append(version)
        return FakeAdapter(version.registry)

    registry = av.materialize(bundle).registry
    runtime = AgentRuntime(engine, FakeAdapter(registry), registry, EnginePolicy(), factory=build)
    barrier = Barrier(3, timeout=10)

    def get():
        barrier.wait()
        return runtime.variant(bundle.version)

    with ThreadPoolExecutor(max_workers=3) as pool:
        variants = tuple(pool.map(lambda _: get(), range(3)))
    assert len(loaded) == 1
    assert all(item is variants[0] for item in variants)
    variant = variants[0]
    assert variant.loaded is loaded[0]
    assert variant.version == variant.policy.subject_version == bundle.version
    assert variant.config is loaded[0].config
    assert variant.skill_roots == loaded[0].skill_roots
    assert variant.knowledge == loaded[0].knowledge
    assert variant.policy.model_defaults == tuple(
        (m.cli, m.tier, m.model) for m in loaded[0].model_defaults if m.model is not None
    )
    assert variant.loaded is not None
    assert variant.loaded.root.is_dir()
    with engine.connect() as conn:
        assert conn.scalar(select(t.attempt.c.id)) is None


def test_lessons_receive_skills_and_roles_from_loaded_snapshot(
    engine, db, product, make_project, make_request, tmp_path
):
    from aegisflow.knowledge.lessons import read_repository

    loaded = av.materialize(av.installed_bundle(*product))
    project = make_project("lessons")
    request = make_request(project)
    skills = frozenset(skill.id for skill in loaded.config.skills)
    roles = {key: stage.role for key, stage in loaded.registry.stages.items() if stage.kind == "llm"}
    repository = read_repository(engine, tmp_path, project, request, skills=skills, registry_roles=roles)
    assert repository.skills == skills == frozenset({"sample"})
    assert repository.registry_roles == roles
    assert not repository.read
