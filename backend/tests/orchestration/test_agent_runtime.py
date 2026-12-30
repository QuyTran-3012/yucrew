from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from pathlib import Path
from threading import Barrier

import pytest
from sqlalchemy import select, update

from aegisflow.context import agent_versions as av
from aegisflow.db import tables as t
from aegisflow.execution.fake_adapter import FakeAdapter
from aegisflow.orchestration.agent_runtime import AgentRuntime
from aegisflow.orchestration.policy import EnginePolicy
from tests.context.test_agent_versions import product as product


def activate(engine, bundle, owner, revision):
    with engine.begin() as conn:
        av.save(conn, bundle, "edited", bundle.version)
        conn.execute(
            t.evaluation_version.insert().values(
                scope="global",
                revision=revision,
                subject_version=bundle.version,
                subject={},
                action="activate",
                profile="linux",
                reason="test",
                actor_id=owner,
                command_key=str(revision),
            )
        )


@pytest.mark.parametrize("interruption", ("restart", "retry", "quota"))
def test_one_worker_keeps_prompts_rules_budgets_across_activation_and_restart(
    engine,
    db,
    product,
    owner,
    make_project,
    make_request,
    bind_repository,
    tmp_path,
    interruption,
):
    from aegisflow.api.blobs import BlobStore
    from aegisflow.execution.routed_adapter import RoutedAdapter
    from aegisflow.orchestration.worker import run_until_idle
    from tests.api.test_gate_scope import profile
    from tests.orchestration.test_stage_context import _git_repo

    product = (
        product[0],
        product[1].model_copy(
            update={
                "codex_path": Path("/fake/codex"),
                "codex_model_cheap": "fake-cheap",
                "codex_model_strong": "fake-strong",
            }
        ),
    )
    import yaml

    from aegisflow.orchestration.registry import load_registry

    registry = load_registry(product[0])
    planning_skill = next(
        key for key in registry.workflows["feature"].planning if registry.stages[key].kind == "llm"
    )
    skills_file = product[0] / "config/skills.yaml"
    data = yaml.safe_load(skills_file.read_text())
    data["skills"][0]["stages"] = [planning_skill]
    skills_file.write_text(yaml.safe_dump(data))
    bundle = av.installed_bundle(*product)
    original = av.materialize(bundle)
    prompts = tuple(original.config.prompts)
    planning = next(
        key
        for key in original.registry.workflows["feature"].planning
        if original.registry.stages[key].kind == "llm"
    )
    role = original.registry.stages[planning].role
    edited = av.apply_changes(
        bundle,
        av.Changes(
            prompts={key: original.config.prompts[key] + "\nVersion two instruction.\n" for key in prompts},
            token_limit={key: 1234 for key in prompts},
            skills={key: () for key in prompts},
            model_tier={role: "cheap"},
            cli_order={role: ("codex", "claude")},
        ),
    )
    with engine.begin() as conn:
        av.save(conn, bundle, "installed", bundle.version)
    profile(engine, "claude")
    profile(engine, "codex")
    project = make_project("pinned")
    clone, head = _git_repo(tmp_path / "repo")
    bind_repository(project, clone_path=str(clone), remote_sha=head)
    a = make_request(project, agent_version=bundle.version, base_sha=head)
    store = BlobStore(tmp_path / "data")
    observed = []
    rendezvous = Barrier(2, timeout=10)
    concurrent = False
    interrupt_enabled, interrupted = False, False

    def add_account(cli):
        from tests.orchestration.test_claim_route import account

        with engine.begin() as conn:
            identity = account(conn, cli=cli)
            for model in {item.model for item in bundle.subject.models if item.cli == cli and item.model}:
                conn.execute(
                    t.runtime_account_model.insert().values(
                        allowed=True,
                        account_id=identity,
                        model=model,
                        status="available",
                        source="fake",
                        checked_at=datetime.now(UTC),
                    )
                )

    if interruption == "quota":
        for cli in ("claude", "codex"):
            add_account(cli)

    def factory(loaded):
        fake = FakeAdapter(loaded.registry)

        def build(**options):
            class Receiver:
                def run(self, stage_input, output_dir, stop):
                    nonlocal interrupted
                    data, output = stage_input, output_dir
                    text = options["prompt"](data)
                    stage = loaded.registry.stages[data.stage_id]
                    with engine.connect() as conn:
                        reserved = conn.scalar(
                            select(t.reservation.c.reserved_tokens).where(
                                t.reservation.c.attempt_id == data.attempt_id
                            )
                        )
                    assert reserved == stage.budget.max_tokens
                    observed.append(
                        (
                            data.request_id,
                            data.stage_id,
                            text,
                            stage.budget.max_tokens,
                            loaded.registry.route_rules.roles[stage.role].cli,
                            tuple(options["skills"]),
                        )
                    )
                    if concurrent:
                        rendezvous.wait()
                    if interrupt_enabled and data.request_id == a and not interrupted:
                        interrupted = True
                        if interruption == "quota":
                            from tests.orchestration.test_quota_wait import Adapter

                            return Adapter(engine).run(data, output, stop)
                        from aegisflow.contracts.entities import ErrorKind
                        from aegisflow.execution.adapter import StageResult

                        return StageResult(error_kind=ErrorKind.CRASH)
                    return fake.run(data, output, stop)

            return Receiver()

        settings = product[1].model_copy(update={"execution": "claude", "data_dir": store.root})
        return RoutedAdapter(
            engine,
            settings,
            loaded.registry,
            loaded.config,
            store=store,
            fake=fake,
            build=build,
            builds={"claude": build, "codex": build},
            certified=frozenset({("claude", "read"), ("codex", "read")}),
            skill_roots=loaded.skill_roots,
        )

    policy = EnginePolicy(subject_version=bundle.version, select_accounts=interruption == "quota")

    def runtime():
        return AgentRuntime(
            engine, FakeAdapter(original.registry), original.registry, policy, factory=factory
        )

    active = runtime()
    # Chỉ bước máy đầu tiên: A đã bắt đầu trước khi đổi active.
    assert (
        run_until_idle(
            engine, store, active.installed.adapter, original.registry, policy, runtime=active, limit=1
        )
        == 1
    )
    activate(engine, edited, owner, 1)
    b = make_request(project, agent_version=edited.version, base_sha=head)
    # Bước máy của B được chuẩn bị trước khi hai bước model chạy song song.
    from aegisflow.orchestration.relay import redeliver

    redeliver(engine, original.registry, resolver=active.registry)
    with engine.connect() as conn:
        b_run = conn.execute(
            select(t.stage_run).where(t.stage_run.c.request_id == b, t.stage_run.c.status == "queued")
        ).one()
    assert active.run(engine, store, project, b_run.id, "worker") == "accepted"
    redeliver(engine, original.registry, resolver=active.registry)
    with engine.connect() as conn:
        jobs = conn.execute(select(t.stage_run.c.id).where(t.stage_run.c.status == "queued")).all()
    concurrent = True
    with ThreadPoolExecutor(max_workers=2) as pool:
        results = tuple(pool.map(lambda row: active.run(engine, store, project, row.id, "worker"), jobs))
    concurrent = False
    with engine.connect() as conn:
        metadata = conn.execute(
            select(t.attempt.c.error_kind, t.stage_run.c.reason).join(
                t.stage_run, t.stage_run.c.id == t.attempt.c.stage_run_id
            )
        ).all()
    assert results == ("accepted", "accepted"), (metadata, len(observed))
    if interruption != "restart":
        interrupt_enabled = True
        with engine.connect() as conn:
            next_run = conn.execute(
                select(t.stage_run).where(t.stage_run.c.request_id == a, t.stage_run.c.status == "queued")
            ).one()
        assert active.run(engine, store, project, next_run.id, "worker") == "failed"
        assert interrupted
        if interruption == "quota":
            # Claim lần nữa thực sự chuyển sang chờ quota vì chỉ có một account.
            with engine.begin() as conn:
                conn.execute(
                    update(t.stage_run)
                    .where(t.stage_run.c.id == next_run.id)
                    .values(not_before=datetime.now(UTC) - timedelta(seconds=1))
                )
            assert active.run(engine, store, project, next_run.id, "worker") == "quota"
            with engine.connect() as conn:
                waiting = conn.execute(select(t.stage_run).where(t.stage_run.c.id == next_run.id)).one()
                assert waiting.reason == "quota" and waiting.not_before > datetime.now(UTC)
    # Đổi bản cài và restart: các bước còn lại vẫn từ snapshot đã ghim.
    for path in (product[0] / "prompts/stages").glob("*.md"):
        path.write_text("Installed release changed.\n")
    installed_release = av.installed_bundle(*product)
    assert installed_release.version not in (bundle.version, edited.version)
    with engine.begin() as conn:
        av.save(conn, installed_release, "installed", installed_release.version)
    policy = policy.model_copy(update={"subject_version": installed_release.version})
    activate(engine, bundle, owner, 2)
    c = make_request(project, agent_version=bundle.version, base_sha=head)
    av.clear_cache()
    active = runtime()
    if interruption == "quota":
        from aegisflow.orchestration.quota_wait import wake_ready

        add_account("claude")
        assert (
            wake_ready(
                engine, original.registry, policy, resolver=active.registry, policy_resolver=active.policy
            )
            == 1
        )
    elif interruption == "retry":
        with engine.begin() as conn:
            conn.execute(
                update(t.stage_run)
                .where(t.stage_run.c.request_id == a, t.stage_run.c.status == "queued")
                .values(not_before=datetime.now(UTC) - timedelta(seconds=1))
            )
    assert (
        run_until_idle(engine, store, active.installed.adapter, original.registry, policy, runtime=active) > 0
    )
    for request_id, stage_id, prompt, budget, order, skills in observed:
        expected = active.variant(edited.version).loaded if request_id == b else original
        assert expected is not None
        stage = expected.registry.stages[stage_id]
        assert stage.budget is not None and expected.registry.route_rules is not None
        matches = expected.config.prompts[stage_id] in prompt
        assert matches
        matches_version = "Version two instruction." in prompt
        assert matches_version == (request_id == b)
        assert budget == stage.budget.max_tokens
        assert order == expected.registry.route_rules.roles[expected.registry.stages[stage_id].role].cli
        assert skills == tuple(skill.id for skill in expected.config.skills if stage_id in skill.stages)
    assert {row[0] for row in observed} == {a, b, c}
    with engine.connect() as conn:
        attempts = conn.execute(select(t.attempt.c.request_id, t.attempt.c.subject_version)).all()
        gates = conn.execute(select(t.gate)).all()
    assert all(
        version == (edited.version if request_id == b else bundle.version) for request_id, version in attempts
    )
    assert len(gates) == 3
    assert {g.request_id: g.config_version for g in gates} == {
        a: bundle.version,
        b: edited.version,
        c: bundle.version,
    }
