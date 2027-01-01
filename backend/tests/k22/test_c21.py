"""Hai đường thực thi chỉ dùng thư viện đã ghim và quyền còn sống."""

import re
from hashlib import sha256
from pathlib import Path
from types import SimpleNamespace
from typing import cast

import pytest
from sqlalchemy import event, select, update

from aegisflow.api.blobs import BlobStore
from aegisflow.contracts.entities import ErrorKind
from aegisflow.db import tables as t
from aegisflow.execution.adapter import StageResult
from aegisflow.execution.routed_adapter import RoutedAdapter
from aegisflow.library import use, withdrawal
from aegisflow.orchestration.commit import LeaseLost
from aegisflow.runtime.docker import Docker
from tests.k22.test_c18 import setup_library  # noqa: F401
from tests.orchestration.conftest import *  # noqa: F403
from tests.orchestration.test_routed_adapter import CERTIFIED, StubAdapter, stage_for
from tests.orchestration.test_stage_context import prepared


def bound_seed(run_seed, make_project, make_request, *, bound=True):
    from datetime import UTC, datetime

    from aegisflow.contracts.library import LibraryBinding, LibraryScope

    project = make_project("library")
    binding = LibraryBinding(
        scopes=(
            LibraryScope(
                path="src", stack_id="typescript", versions={"typescript": "5.9.3", "node": "22.23.5"}
            ),
        ),
        revision=1,
        confirmed_by="owner",
        confirmed_at=datetime.now(UTC),
    )
    request = make_request(
        project, status="running", library_binding=binding.model_dump(mode="json") if bound else None
    )
    return lambda: run_seed(project=project, request=request)


@pytest.fixture
def lab(engine, db, run_seed, tmp_path, setup_library, make_project, make_request, bind_repository):  # noqa: F811
    item = prepared(stage_for("plan"), bound_seed(run_seed, make_project, make_request), db, tmp_path)
    item["data"] = item["data"].model_copy(update={"task_key": None})
    bind_repository(item["project"], clone_path=str(item["root"]))
    from aegisflow.settings import Settings

    settings = Settings(
        database_url="postgresql://unused",
        data_dir=tmp_path,
        execution="claude",
        codex_model_strong="fake-strong",
        codex_path=Path("/fake/codex"),
    )
    calls = []
    before_send = []
    swallow = []
    builders = []

    from aegisflow.runtime.checkout import checkout
    from aegisflow.runtime.sandbox import Grant, Snapshot

    def workspace(grant, tree, base, *, work=None):
        checkout(tree, base)
        assert (base / "src/planner.ts").is_file()
        calls.append("workspace_ready")
        return Snapshot(volume="fake", tree_digest="a" * 64)

    def build(**options):
        def run(data, output, stop):
            options["workspace"](
                data,
                Grant(
                    install_id="c21",
                    attempt_id=data.attempt_id,
                    request_id=data.request_id,
                    generation=data.generation,
                    policy_epoch=data.policy_epoch,
                    writable=False,
                ),
            )
            # Cùng thứ tự với CliAdapter dùng chung cho Claude và Codex.
            for action in before_send:
                action()
            try:
                text = options["prompt"](data)
            except Exception:
                if not swallow:
                    raise
                return StageResult(error_kind=ErrorKind.CRASH, model_called=False)
            calls.append(sha256(text.encode()).hexdigest())
            return StageResult(model_called=True)

        return StubAdapter(run)

    def for_cli(cli):
        def builder(**options):
            builders.append(cli)
            return build(**options)

        return builder

    def adapter(library):
        return RoutedAdapter(
            engine,
            settings,
            item["registry"],
            item["config"],
            store=BlobStore(tmp_path),
            fake=StubAdapter(lambda *a: pytest.fail("fake")),
            build=for_cli("claude"),
            workspace=workspace,
            builds={"claude": for_cli("claude"), "codex": for_cli("codex")},
            certified=CERTIFIED | {("codex", "read"), ("codex", "edit")},
            library=library,
        )

    output = tmp_path / "out"
    output.mkdir()
    return SimpleNamespace(
        item=item,
        adapter=adapter,
        calls=calls,
        before_send=before_send,
        swallow=swallow,
        builders=builders,
        output=output,
        library=setup_library,
    )


def run(lab):
    return lab.adapter(lab.library).run(lab.item["data"], lab.output, lambda: False)


@pytest.mark.parametrize("cli", ("claude", "codex"))
@pytest.mark.parametrize("swallowed", (False, True))
def test_revocation_between_prepare_and_send_never_calls_model(engine, owner, lab, cli, swallowed):
    lab.item["data"] = lab.item["data"].model_copy(update={"cli": cli})
    decision = withdrawal.prepare(engine)

    def revoke():
        with engine.begin() as conn:
            withdrawal.revoke(conn, decision, "a" * 64, reason="rights", actor_id=owner)

    lab.before_send.append(revoke)
    if swallowed:
        lab.swallow.append(True)
    result = run(lab)
    assert result.block_reason == "library_revoked"
    assert not result.model_called and result.receipts == ()
    assert lab.calls == ["workspace_ready"]
    assert lab.builders == [cli]


@pytest.mark.parametrize("cli", ("claude", "codex"))
def test_lease_lost_at_send(engine, lab, cli):
    lab.item["data"] = lab.item["data"].model_copy(update={"cli": cli})

    def lose():
        with engine.begin() as conn:
            conn.execute(
                update(t.request).where(t.request.c.id == lab.item["request"]).values(policy_epoch=1)
            )

    lab.before_send.append(lose)
    lab.swallow.append(True)
    with pytest.raises(LeaseLost):
        run(lab)
    assert lab.calls == ["workspace_ready"]
    assert lab.builders == [cli]


@pytest.mark.parametrize("reason", ("library_missing", "library_stale_digest", "library_conflict"))
def test_compile_block_reason_reaches_owner(lab, monkeypatch, reason):
    from aegisflow.execution import routed_adapter
    from aegisflow.execution.stage_context import StageBlocked

    def blocked(*args, **kwargs):
        raise StageBlocked(reason)

    monkeypatch.setattr(routed_adapter, "prepare_stage", blocked)
    result = run(lab)
    assert result.block_reason == reason and not result.model_called
    assert lab.calls == []


def test_legacy_has_identical_sql_and_prompt(engine, lab):
    statements = []

    def count(conn, cursor, statement, parameters, context, many):
        statements.append(statement)

    lab.adapter(None).run(lab.item["data"], lab.output, lambda: False)
    lab.calls.clear()
    event.listen(engine, "before_cursor_execute", count)
    try:
        first = lab.adapter(None).run(lab.item["data"], lab.output, lambda: False)
        before = tuple(statements)
        statements.clear()
        second = lab.adapter(None).run(lab.item["data"], lab.output, lambda: False)
        assert first == second and tuple(statements) == before
        assert len(statements) == 10  # Plan đọc thêm repository để liệt kê gói đã có.
        assert not any(re.search(r"(?:FROM|JOIN|INTO) library_", sql) for sql in statements)
        assert lab.calls[1] == lab.calls[3]
    finally:
        event.remove(engine, "before_cursor_execute", count)


def test_given_items_checked_once_at_send(engine, lab, monkeypatch):
    original = use.verify_live
    seen = []

    def check(conn, lease):
        seen.append(lease.attempt_id)
        return original(conn, lease)

    monkeypatch.setattr(use, "verify_live", check)
    result = run(lab)
    assert result.error_kind is None and result.model_called
    assert seen == [lab.item["data"].attempt_id]
    with engine.connect() as conn:
        refs = conn.execute(select(t.library_use).where(t.library_use.c.attempt_id == seen[0])).all()
    assert refs and all(ref.release_digest == lab.library.policy.library_digest for ref in refs)


@pytest.fixture
def worker_runtime(engine, db, owner, product, tmp_path, monkeypatch):
    import shutil
    import sys

    from aegisflow.context import agent_versions as av
    from aegisflow.library import lifecycle
    from aegisflow.library.registry import LibraryCandidate, LibraryChange, default_policy
    from aegisflow.orchestration import worker
    from tests.k22.library_support import small_library

    base = av.installed_bundle(*product)
    versions = []
    for index, source in enumerate(("a", "b")):
        folder = small_library(tmp_path / f"lib-{index}", ((source * 64, None),))
        text = folder / "foundation/rules.md"
        text.write_text(text.read_text().replace("Một trách nhiệm", f"Library edition {index}", 1))
        candidate = lifecycle.prepare(folder)
        with engine.begin() as conn:
            release = lifecycle.import_release(conn, candidate, owner)
            lifecycle.approve(conn, release.digest, release.revision, owner)
        bundle = av.apply_changes(
            base,
            av.Changes(library={"global": LibraryChange(library_digest=candidate.digest)}),
            LibraryCandidate(files=candidate.files, policy=default_policy(candidate.digest), revision=2),
        )
        with engine.begin() as conn:
            av.save(conn, bundle, "edited", bundle.version)
        versions.append(bundle)
    shutil.copytree(tmp_path / "lib-0", product[0] / "library")
    loaded = av.materialize(base)
    settings = product[1].model_copy(update={"execution": "claude", "data_dir": tmp_path / "data"})
    observed, actions, captured, after_send = [], [], [], []

    def build(**options):
        def run(data, output, stop):
            for action in actions:
                action(data)
            text = options["prompt"](data)
            observed.append(
                (data.request_id, data.stage_id, tuple(f"Library edition {i}" in text for i in range(2)))
            )
            for action in after_send:
                action(data)
            return worker.FakeAdapter(loaded.registry).run(data, output, stop)

        return StubAdapter(run)

    class Service:
        worker_id = "c21"

        def __init__(self, *args, **kwargs):
            captured.append(kwargs["runtime"])

        def run(self, once):
            pass

    monkeypatch.setattr(sys, "argv", ["worker", "--once"])
    monkeypatch.setattr(worker.Settings, "from_env", classmethod(lambda cls, env: settings))
    monkeypatch.setattr(worker, "make_engine", lambda _: engine)
    monkeypatch.setattr(worker, "load_registry", lambda _: loaded.registry)
    monkeypatch.setattr(worker, "load_context_config", lambda *a: loaded.config)
    monkeypatch.setattr(worker.agent_versions, "installed_bundle", lambda *a: versions[0])
    monkeypatch.setattr(worker, "builders", lambda *a: {"claude": build, "codex": build})
    monkeypatch.setattr(worker, "Docker", lambda _: SimpleNamespace(install_id="c21", owned=lambda kind: ()))
    monkeypatch.setattr(worker, "WorkerService", Service)
    monkeypatch.setattr("aegisflow.ask_manager.service.ask_cycle", lambda *a: None)

    def start():
        assert worker.main() == 0
        runtime = captured[-1]
        runtime._installed_args["policy"] = runtime._installed_args["policy"].model_copy(
            update={"select_accounts": False}
        )
        return runtime

    return SimpleNamespace(
        start=start,
        versions=versions,
        legacy=base,
        observed=observed,
        actions=actions,
        after_send=after_send,
        settings=settings,
        product=product,
        remove=shutil.rmtree,
    )


from tests.context.test_agent_versions import product as product  # noqa: E402


def test_runtime_pins_both_paths_across_activation_install_change_and_restart(
    engine,
    worker_runtime,
    make_project,
    make_request,
    bind_repository,
    tmp_path,
    owner,
):
    from datetime import UTC, datetime

    from aegisflow.context import agent_versions as av
    from aegisflow.contracts.library import LibraryBinding, LibraryScope
    from aegisflow.delivery.git import run_git
    from aegisflow.orchestration.worker import run_until_idle
    from tests.api.test_gate_scope import profile
    from tests.orchestration.test_agent_runtime import activate
    from tests.orchestration.test_stage_context import _git_repo

    w = worker_runtime
    profile(engine, "claude")
    repo, sha = _git_repo(tmp_path / "source")
    clone = tmp_path / "clone.git"
    run_git(tmp_path, "clone", "--bare", str(repo), str(clone))
    project = make_project("pinned-library")
    bind_repository(project, clone_path=str(clone), remote_sha=sha)
    binding = LibraryBinding(
        scopes=(
            LibraryScope(
                path="src", stack_id="typescript", versions={"typescript": "5.9.3", "node": "22.23.5"}
            ),
        ),
        revision=1,
        confirmed_by=owner,
        confirmed_at=datetime.now(UTC),
    )
    a = make_request(
        project,
        agent_version=w.versions[0].version,
        base_sha=sha,
        library_binding=binding.model_dump(mode="json"),
    )
    runtime = w.start()
    assert runtime._installed_args["adapter"].library.policy == w.versions[0].library_policy
    assert runtime._installed_args["adapter"].system_stages.library.policy == w.versions[0].library_policy
    store = BlobStore(w.settings.data_dir)

    def drive(active, limit):
        return run_until_idle(
            engine,
            store,
            active.installed.adapter,
            active.installed.registry,
            active.installed.policy,
            runtime=active,
            limit=limit,
        )

    assert drive(runtime, 1) == 1
    activate(engine, w.versions[1], owner, 1)
    b = make_request(
        project,
        agent_version=w.versions[1].version,
        base_sha=sha,
        library_binding=binding.model_dump(mode="json"),
    )
    w.remove(w.product[0] / "library")
    # Lần khởi động mới không dùng cache biến thể hoặc cây Library cài đặt.
    av.clear_cache()
    runtime = w.start()
    assert drive(runtime, 5) == 5
    assert {request for request, _, _ in w.observed} == {a, b}
    with engine.connect() as conn:
        rows = conn.execute(
            select(t.library_use.c.release_digest, t.attempt.c.request_id).join(
                t.attempt, t.attempt.c.id == t.library_use.c.attempt_id
            )
        ).all()
    expected = {
        a: w.versions[0].library_policy.library_digest,
        b: w.versions[1].library_policy.library_digest,
    }
    assert rows and all(row.release_digest == expected[row.request_id] for row in rows)
    for request, stage, editions in w.observed:
        if any(p.stage_id == stage for p in w.versions[0].library_policy.stages):
            assert editions[0 if request == a else 1]
            assert not editions[1 if request == a else 0]
    for version in w.versions:
        variant = runtime.variant(version.version)
        assert variant.adapter.library.content == variant.loaded.library
        assert variant.adapter.system_stages.library == variant.adapter.library


@pytest.fixture
def system_lab(
    engine,
    db,
    run_seed,
    tmp_path,
    owner,
    make_project,
    make_request,
    monkeypatch,
    request,
    product,
    bind_repository,
):
    import json

    from aegisflow.contracts.artifacts import Plan
    from aegisflow.delivery.git import apply_patch, commit_tree
    from aegisflow.execution import system_stages as module
    from aegisflow.execution.checks import run_verify
    from aegisflow.execution.task_source import TaskSource
    from aegisflow.library import lifecycle
    from aegisflow.library.loader import parse
    from aegisflow.library.registry import default_policy
    from aegisflow.library.serve import StageLibrary
    from aegisflow.settings import Settings
    from tests.k22.library_support import prove, small_library
    from tests.k22.test_c20 import receipt

    folder = small_library(tmp_path / "checks-library", (("a" * 64, None),))
    checks_path = folder / "stacks/typescript/checks.json"
    checks = json.loads(checks_path.read_text())
    checks[0]["mode"] = "blocking"
    checks_path.write_text(json.dumps(checks))
    prove(folder, cases=False)
    candidate = lifecycle.prepare(folder)
    with engine.begin() as conn:
        release = lifecycle.import_release(conn, candidate, owner)
        lifecycle.approve(conn, release.digest, release.revision, owner)
    library = StageLibrary(parse(candidate.files, candidate.digest), default_policy(candidate.digest))

    item = prepared(
        stage_for("handoff"),
        bound_seed(run_seed, make_project, make_request, bound=getattr(request, "param", True)),
        db,
        tmp_path,
    )
    from aegisflow.delivery.git import run_git

    clone = tmp_path / "verify.git"
    run_git(tmp_path, "clone", "--bare", str(item["root"]), str(clone))
    item["root"] = clone
    bind_repository(item["project"], clone_path=str(clone))
    stage = stage_for("verify")
    item["data"] = item["data"].model_copy(update={"stage_id": stage})
    patch = (
        b"diff --git a/src/planner.ts b/src/planner.ts\n"
        b"--- a/src/planner.ts\n+++ b/src/planner.ts\n@@ -1 +1 @@\n"
        b"-export const plan = 1;\n+export const plan = 2;\n"
    )
    from datetime import UTC, datetime

    tree = apply_patch(item["root"], item["data"].base_sha, patch)
    head = commit_tree(item["root"], tree, item["data"].base_sha, message="test", at=datetime.now(UTC))
    source = TaskSource(
        start_sha=item["data"].base_sha, work_sha=head, seed=None, handoffs={}, seed_dropped=False
    )
    plan = Plan.model_validate_json(item["data"].artifacts["plan"].content).model_copy(
        update={"required_suites": ("unit",)}
    )
    monkeypatch.setattr(module, "_snapshot", lambda *a: (plan, (), (), None))
    monkeypatch.setattr(module, "load_task_source", lambda *a, **k: source)
    seen = []

    def verify(**options):
        seen.append(options)
        from tests.k22.test_c20 import args

        return run_verify(**(options | {"scripts": args()["scripts"], "checks": lambda *a, **k: receipt()}))

    from aegisflow.context import agent_versions as av
    from aegisflow.execution.fake_adapter import FakeAdapter
    from aegisflow.orchestration.agent_runtime import AgentRuntime
    from aegisflow.orchestration.policy import EnginePolicy

    bundle = av.with_library(av.installed_bundle(*product), candidate.files, library.policy)
    with engine.begin() as conn:
        av.save(conn, bundle, "edited", bundle.version)
    settings = Settings(
        database_url="postgresql://unused",
        data_dir=tmp_path,
        execution="claude",
        library_tools=tmp_path / "tool-cache",
    )

    def factory(loaded):
        pinned = StageLibrary(loaded.library, loaded.library_policy)
        stages = module.SystemStages(
            engine,
            BlobStore(tmp_path),
            settings,
            root=loaded.root,
            docker=cast(Docker, SimpleNamespace(install_id="c21", owned=lambda kind: ())),
            library=pinned,
            verify=verify,
        )
        return RoutedAdapter(
            engine,
            settings,
            loaded.registry,
            loaded.config,
            store=BlobStore(tmp_path),
            fake=FakeAdapter(loaded.registry),
            build=lambda **k: pytest.fail("unexpected model"),
            certified=CERTIFIED,
            library=pinned,
            system_stages=stages,
        )

    runtime = AgentRuntime(
        engine,
        FakeAdapter(item["registry"]),
        item["registry"],
        EnginePolicy(subject_version=bundle.version),
        factory=factory,
    )
    adapter = runtime.variant(bundle.version).adapter
    stages = adapter.system_stages
    monkeypatch.setattr(module, "load_scripts", lambda *a: ())
    output = tmp_path / "out"
    output.mkdir()
    return SimpleNamespace(
        stages=stages,
        adapter=adapter,
        runtime=runtime,
        data=item["data"],
        clone=item["root"],
        output=output,
        library=library,
        seen=seen,
        source=source,
    )


def verify_system(lab):
    return lab.adapter.run(lab.data, lab.output, lambda: False)


def test_default_policy_serves_checks_to_system_verify():
    from aegisflow.library.registry import default_policy

    assert (
        "check" in next(s for s in default_policy("a" * 64).stages if s.stage_id == stage_for("verify")).kinds
    )


@pytest.mark.parametrize("mode", ("blocking", "advisory"))
def test_system_verify_uses_pinned_resolution_records_use_and_modes(engine, system_lab, monkeypatch, mode):
    from aegisflow.contracts.artifacts import Verify
    from aegisflow.execution import system_stages as module
    from aegisflow.library.checks import CheckResult, LibraryReport

    seen = []

    def checks(docker, clone, **options):
        seen.append(options)
        checks = tuple(i for i in options["resolution"].items if i.kind == "check")
        assert checks
        assert options["tools_dir"] is system_lab.stages.settings.library_tools
        assert not options["grant"].writable and not options["stop"]()
        return LibraryReport(
            checks=tuple(CheckResult(id=i.reference.item_id, mode=mode, state="failed") for i in checks)
        )

    monkeypatch.setattr(module, "run_library_checks", checks)
    result = verify_system(system_lab)
    assert result.error_kind is None and not result.model_called
    report = Verify.model_validate_json((system_lab.output / "verify.json").read_bytes())
    assert report.library and report.passed == (mode == "advisory")
    with engine.connect() as conn:
        used = conn.execute(
            select(t.library_use).where(t.library_use.c.attempt_id == system_lab.data.attempt_id)
        ).all()
    assert {r.item_id for r in used} == {c.id for c in report.library}
    assert all(r.release_digest == system_lab.library.policy.library_digest for r in used)
    assert seen and {s.path for i in seen[0]["resolution"].items for s in i.scopes} == {"src"}


@pytest.mark.parametrize("system_lab", [False], indirect=True)
def test_system_verify_without_binding_keeps_old_call(engine, system_lab):
    result = verify_system(system_lab)
    assert result.error_kind is None
    assert "library" not in system_lab.seen[0]
    assert b'"library"' not in (system_lab.output / "verify.json").read_bytes()


def test_system_verify_missing_tools_is_blocked(system_lab):
    result = verify_system(system_lab)
    assert result.error_kind == ErrorKind.ENVIRONMENT_MISSING
    assert result.block_reason == "library_tools_missing"


@pytest.mark.parametrize("reason", ("rights", "outdated"))
def test_system_verify_withdrawal_omits_rights_and_keeps_outdated(
    engine, owner, system_lab, monkeypatch, reason
):
    from aegisflow.contracts.artifacts import Verify
    from aegisflow.execution import system_stages as module
    from aegisflow.library.checks import LibraryReport

    check = next(s for s in system_lab.library.content.stacks if s.metadata.id == "typescript").checks[0]
    from aegisflow.library.loader import references

    ref = next(r for r in references(system_lab.library.content) if r.id == check.id)
    decision = withdrawal.prepare(engine)
    with engine.begin() as conn:
        withdrawal.revoke(conn, decision, ref.source_digests[0], reason=reason, actor_id=owner)
    seen = []

    def checks(*a, **options):
        seen.extend(i.reference.item_id for i in options["resolution"].items)
        return LibraryReport(checks=())

    monkeypatch.setattr(module, "run_library_checks", checks)
    result = verify_system(system_lab)
    assert result.error_kind is None
    assert (check.id in seen) == (reason == "outdated")
    report = Verify.model_validate_json((system_lab.output / "verify.json").read_bytes())
    assert any(o.id == check.id and o.reason == "revoked_rights" for o in report.library_omitted) == (
        reason == "rights"
    )


def test_agent_result_after_rights_is_fenced(engine, owner, lab):
    from aegisflow.execution.stage_context import lease_of
    from aegisflow.orchestration import commit

    assert run(lab).model_called
    decision = withdrawal.prepare(engine)
    with engine.begin() as conn:
        result = withdrawal.revoke(conn, decision, "a" * 64, reason="rights", actor_id=owner)
        assert result.attempts == 1
    with engine.begin() as conn, pytest.raises(LeaseLost):
        commit.accept(conn, lease_of(lab.item["data"]), (), registry=lab.item["registry"])


@pytest.mark.parametrize("cancelled", (True, False))
def test_verify_result_after_rights_is_fenced_and_stop_sees_epoch(
    engine, owner, system_lab, monkeypatch, cancelled
):
    from aegisflow.execution import system_stages as module
    from aegisflow.execution.stage_context import lease_of
    from aegisflow.library.checks import CheckResult, LibraryReport
    from aegisflow.library.loader import references
    from aegisflow.orchestration import commit
    from aegisflow.orchestration.claim import fence
    from tests.orchestration.conftest import REGISTRY

    seen = []
    decision = withdrawal.prepare(engine)

    def checks(*args, **options):
        items = options["resolution"].items
        assert items and all(i.kind == "check" for i in items)
        ref = next(r for r in references(system_lab.library.content) if r.id == items[0].reference.item_id)
        with engine.begin() as conn:
            result = withdrawal.revoke(conn, decision, ref.source_digests[0], reason="rights", actor_id=owner)
            assert result.attempts == 1
        seen.append(options["stop"]())
        return LibraryReport(
            checks=tuple(CheckResult(id=i.reference.item_id, mode="advisory", state="passed") for i in items)
        )

    monkeypatch.setattr(module, "run_library_checks", checks)

    def stop():
        with engine.begin() as conn:
            return cancelled and fence(conn, lease_of(system_lab.data)) is None

    from aegisflow.execution.adapter import AdapterStopped

    if cancelled:
        with pytest.raises(AdapterStopped):
            system_lab.adapter.run(system_lab.data, system_lab.output, stop)
    else:
        result = system_lab.adapter.run(system_lab.data, system_lab.output, stop)
        assert result.error_kind is None
        from aegisflow.contracts.artifacts import Verify

        report = Verify.model_validate_json((system_lab.output / "verify.json").read_bytes())
        assert report.passed and report.library
    assert seen == [cancelled]
    with engine.begin() as conn, pytest.raises(LeaseLost):
        commit.accept(conn, lease_of(system_lab.data), (), registry=REGISTRY)


def test_stage_without_library_items_does_not_verify_live(lab, monkeypatch):
    from aegisflow.library.serve import StageLibrary

    monkeypatch.setattr(use, "verify_live", lambda *a: pytest.fail("unexpected live lookup"))
    library = StageLibrary(lab.library.content, lab.library.policy.model_copy(update={"stages": ()}))
    result = lab.adapter(library).run(lab.item["data"], lab.output, lambda: False)
    assert result.model_called and result.error_kind is None


@pytest.mark.parametrize("timing", ("before_send", "lease_lost", "after_send", "compile_block"))
def test_runtime_send_boundary_and_usage(
    engine, worker_runtime, make_project, make_request, bind_repository, tmp_path, owner, timing, monkeypatch
):
    from datetime import UTC, datetime

    from aegisflow.contracts.library import LibraryBinding, LibraryScope
    from aegisflow.delivery.git import run_git
    from aegisflow.orchestration.relay import redeliver
    from aegisflow.orchestration.worker import run_until_idle
    from tests.api.test_gate_scope import profile
    from tests.orchestration.test_stage_context import _git_repo

    w = worker_runtime
    profile(engine, "claude")
    repo, sha = _git_repo(tmp_path / "source")
    clone = tmp_path / "clone.git"
    run_git(tmp_path, "clone", "--bare", str(repo), str(clone))
    project = make_project("send-boundary")
    bind_repository(project, clone_path=str(clone), remote_sha=sha)
    binding = LibraryBinding(
        scopes=(
            LibraryScope(
                path="src", stack_id="typescript", versions={"typescript": "5.9.3", "node": "22.23.5"}
            ),
        ),
        revision=1,
        confirmed_by=owner,
        confirmed_at=datetime.now(UTC),
    )
    request = make_request(
        project,
        workflow="small-change",
        base_sha=sha,
        agent_version=w.versions[0].version,
        library_binding=binding.model_dump(mode="json"),
    )
    runtime = w.start()
    store = BlobStore(w.settings.data_dir)
    assert (
        run_until_idle(
            engine,
            store,
            runtime.installed.adapter,
            runtime.installed.registry,
            runtime.installed.policy,
            runtime=runtime,
            limit=1,
        )
        == 1
    )
    redeliver(engine, runtime.installed.registry, resolver=runtime.registry)
    with engine.connect() as conn:
        run_id = conn.scalar(
            select(t.stage_run.c.id).where(
                t.stage_run.c.request_id == request, t.stage_run.c.status == "queued"
            )
        )
    decision = withdrawal.prepare(engine)

    def interrupt(data):
        with engine.begin() as conn:
            if timing == "lease_lost":
                conn.execute(update(t.request).where(t.request.c.id == request).values(policy_epoch=1))
            else:
                withdrawal.revoke(conn, decision, "a" * 64, reason="rights", actor_id=owner)

    if timing == "compile_block":
        from aegisflow.library import serve
        from aegisflow.library.resolver import ResolutionError

        def conflict(*args, **kwargs):
            raise ResolutionError("conflict")

        monkeypatch.setattr(serve, "resolve", conflict)
    else:
        (w.after_send if timing == "after_send" else w.actions).append(interrupt)
    assert runtime.run(engine, store, project, run_id, "c21") == (
        "failed" if timing == "compile_block" else "rejected"
    )
    assert bool(w.observed) == (timing == "after_send")
    with engine.connect() as conn:
        records = conn.execute(
            select(t.usage_record)
            .join(t.attempt, t.attempt.c.id == t.usage_record.c.attempt_id)
            .where(t.attempt.c.stage_run_id == run_id)
        ).all()
        artifacts = conn.execute(select(t.artifact).where(t.artifact.c.stage_run_id == run_id)).all()
    assert bool(records) == (timing == "after_send")
    assert artifacts == []
    if timing == "compile_block":
        with engine.connect() as conn:
            row = conn.execute(select(t.request).where(t.request.c.id == request)).one()
        assert row.status == "blocked" and row.blocked_reason == "library_conflict"


def test_system_legacy_none_has_one_query_and_identical_statements(engine, system_lab, monkeypatch):
    from aegisflow.execution import system_stages

    # Bản đồ mã và phần Ảnh hưởng có câu lệnh riêng, được kiểm ở bài của chúng; ở đây chỉ đếm phần Library.
    monkeypatch.setattr(system_stages, "queue_task_graph", lambda *a: None)
    monkeypatch.setattr(system_stages, "queue_dependent_graphs", lambda *a: None)
    system_lab.stages.library = None
    monkeypatch.setattr(system_stages, "VerifyImpact", lambda *a, **k: None)
    system_lab.adapter.library = None
    statements = []

    def count(conn, cursor, sql, parameters, context, many):
        statements.append(sql)

    event.listen(engine, "before_cursor_execute", count)
    try:
        first = verify_system(system_lab)
        before = tuple(statements)
        statements.clear()
        second = verify_system(system_lab)
        assert first == second and tuple(statements) == before
        assert len(statements) == 1
        assert all("library" not in options for options in system_lab.seen)
    finally:
        event.remove(engine, "before_cursor_execute", count)


@pytest.mark.parametrize("path", ("agent", "system"))
@pytest.mark.parametrize(
    "code", ("digest_mismatch", "requires", "unknown_stack", "template", "conflict", "budget")
)
def test_resolution_errors_reach_owner(request, monkeypatch, path, code):
    from aegisflow.execution import system_stages
    from aegisflow.library import serve
    from aegisflow.library.resolver import ResolutionError

    def fail(*args, **kwargs):
        raise ResolutionError(code)

    target = request.getfixturevalue("lab" if path == "agent" else "system_lab")
    monkeypatch.setattr(serve if path == "agent" else system_stages, "resolve", fail)
    result = run(target) if path == "agent" else verify_system(target)
    assert result.block_reason == "library_" + code
    assert not result.model_called


@pytest.mark.parametrize("task", (True, False))
def test_verify_resolves_actual_changed_paths(engine, system_lab, monkeypatch, task):
    from aegisflow.delivery.candidate import Candidate
    from aegisflow.execution import system_stages as module
    from aegisflow.execution.task_source import tree_sha
    from aegisflow.library.checks import LibraryReport

    seen = []
    original = module.resolve

    def resolve(content, digest, binding, policy, stage, paths, **kwargs):
        seen.append(paths)
        return original(content, digest, binding, policy, stage, paths, **kwargs)

    monkeypatch.setattr(module, "resolve", resolve)
    monkeypatch.setattr(module, "run_library_checks", lambda *a, **k: LibraryReport(checks=()))
    if not task:
        head = system_lab.source.work_sha
        candidate = Candidate(
            head_sha=head,
            tree=tree_sha(system_lab.clone, head),
            base_sha=system_lab.data.base_sha,
            order=(),
            changed_files=("src/planner.ts",),
        )
        monkeypatch.setattr(module, "load_candidate", lambda *a, **k: candidate)
        system_lab.data = system_lab.data.model_copy(update={"task_key": None})
        monkeypatch.setattr(
            module, "load_task_source", lambda *a, **k: pytest.fail("request used task source")
        )
    assert verify_system(system_lab).error_kind is None
    assert seen == [("src/planner.ts",)]


def test_runtime_legacy_version_keeps_the_same_queries_across_activation(engine, worker_runtime, lab, owner):
    from aegisflow.context import agent_versions as av
    from tests.orchestration.test_agent_runtime import activate

    w = worker_runtime
    with engine.begin() as conn:
        av.save(conn, w.legacy, "edited", w.legacy.version)
    runtime = w.start()
    variant = runtime.variant(w.legacy.version)
    assert variant.loaded.library is None
    assert variant.adapter.library is None and variant.adapter.system_stages.library is None
    statements = []

    def count(conn, cursor, sql, parameters, context, many):
        statements.append(sql)

    adapter = variant.adapter
    # Làm ấm bản kê để so hai lần chạy cùng đường đọc, không tính INSERT lần đầu.
    assert adapter.run(lab.item["data"], lab.output, lambda: False).model_called
    traces = []
    for revision in (1, 2):
        activate(engine, w.versions[revision - 1], owner, revision)
        statements.clear()
        event.listen(engine, "before_cursor_execute", count)
        try:
            same = runtime.variant(w.legacy.version).adapter
            assert same.run(lab.item["data"], lab.output, lambda: False).model_called
            traces.append(tuple(statements))
        finally:
            event.remove(engine, "before_cursor_execute", count)
    # Tám câu như bản không có Library, cộng một câu đọc repo để báo planner suite và UI state đang có.
    binding = [sql for sql in traces[0] if sql.startswith("SELECT repository_binding.id ")]
    assert traces[0] == traces[1] and len(binding) == 1 and len(traces[0]) == 10
    assert not any(re.search(r"(?:FROM|JOIN|INTO) library_", sql) for sql in traces[0])
