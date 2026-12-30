"""Kiểm tra chọn nội dung thư viện cho stage."""

import pytest
from sqlalchemy import select

from aegisflow.context.manifests import load_manifest
from aegisflow.contracts.library import LibraryBinding, LibraryPolicy, LibraryScope, LibraryStagePolicy
from aegisflow.db import tables as t
from aegisflow.execution.stage_context import StageBlocked, prepare_stage
from aegisflow.library import lifecycle, use
from aegisflow.library.loader import _digest, parse
from aegisflow.library.registry import default_policy
from aegisflow.library.resolver import resolve
from aegisflow.library.serve import StageLibrary
from aegisflow.orchestration.commit import LeaseLost
from tests.k22.library_support import small_library
from tests.k22.test_c05 import Release, bind, rule
from tests.knowledge.conftest import kb  # noqa: F401
from tests.orchestration.conftest import *  # noqa: F403
from tests.orchestration.test_routed_adapter import CERTIFIED
from tests.orchestration.test_stage_context import prepared


def test_withheld_rule_does_not_conflict():
    release = Release().stack(
        "a", rules=rule("one", key="quote", value="single") + rule("two", key="quote", value="double")
    )
    digest = _digest(release.files)
    policy = LibraryPolicy(
        library_digest=digest, stages=(LibraryStagePolicy(stage_id="plan", kinds=("rule",)),)
    )
    result = resolve(
        parse(dict(release.files), digest),
        digest,
        bind({("w", "a"): {"a": "1.0.0"}}),
        policy,
        "plan",
        (),
        withheld={"one": "rights"},
    )
    assert {item.reference.item_id for item in result.items} == {"two"}
    assert any(item.id == "one" and item.reason == "revoked_rights" for item in result.omitted)


@pytest.fixture
def setup_library(engine, owner, tmp_path):
    candidate = lifecycle.prepare(
        small_library(tmp_path / "library", (("a" * 64, None), ("b" * 64, None), ("c" * 64, None)))
    )
    with engine.begin() as conn:
        release = lifecycle.import_release(conn, candidate, owner)
        lifecycle.approve(conn, release.digest, release.revision, owner)
    return StageLibrary(parse(candidate.files, candidate.digest), default_policy(candidate.digest))


def stage(engine, item, library=None, *, window_tokens=100000, **kwargs):
    return prepare_stage(
        engine,
        clone=item["root"],
        config=item["config"],
        registry=item["registry"],
        stage_input=item["data"],
        certified=CERTIFIED,
        window_tokens=window_tokens,
        library=library,
        **kwargs,
    )


def bound_seed(run_seed, make_project, make_request):
    from datetime import UTC, datetime

    binding = LibraryBinding(
        scopes=(LibraryScope(path="src", stack_id="typescript", versions={"typescript": "5.9.3"}),),
        revision=1,
        confirmed_by="owner",
        confirmed_at=datetime.now(UTC),
    )
    project = make_project("library")
    request = make_request(project, status="running", library_binding=binding.model_dump(mode="json"))
    return lambda: run_seed(project=project, request=request)


def manifest(engine, item):
    with engine.connect() as conn:
        return load_manifest(conn, item["project"], item["data"].attempt_id)


def test_no_binding_preserves_packet_and_manifest(
    engine, db, run_seed, tmp_path, setup_library, make_project, make_request, owner
):
    from aegisflow.library import bindings

    other, _, _ = bound_seed(run_seed, make_project, make_request)()
    with engine.begin() as conn:
        bindings.confirm(
            conn,
            other,
            (LibraryScope(path="src", stack_id="typescript", versions={"typescript": "5.9.3"}),),
            stacks=tuple(stack.metadata for stack in setup_library.content.stacks),
            expected_revision=0,
            actor_id=owner,
        )
    item = prepared("implement", run_seed, db, tmp_path)
    before = stage(engine, item)
    row = manifest(engine, item)
    after = stage(engine, item, setup_library)
    assert before.packet.text == after.packet.text
    assert row == manifest(engine, item)
    with engine.connect() as conn:
        assert not conn.execute(
            select(t.library_use).where(t.library_use.c.attempt_id == item["data"].attempt_id)
        ).first()


def test_given_items_match_manifest_and_packet(
    engine, db, run_seed, tmp_path, setup_library, make_project, make_request
):
    item = prepared("implement", bound_seed(run_seed, make_project, make_request), db, tmp_path)
    result = stage(engine, item, setup_library, knowledge=True)
    row = manifest(engine, item)
    assert row is not None and row.manifest.library
    with engine.connect() as conn:
        used = set(
            conn.scalars(
                select(t.library_use.c.item_id).where(t.library_use.c.attempt_id == item["data"].attempt_id)
            )
        )
    assert used == {ref.item_id for ref in row.manifest.library}
    assert all(ref.item_id in result.packet.text for ref in row.manifest.library)
    assert "library/" in result.packet.text


@pytest.mark.parametrize("code", ["missing", "stale_digest", "library_revoked", "lease_lost"])
def test_use_failures(
    engine, db, run_seed, tmp_path, setup_library, monkeypatch, code, make_project, make_request
):
    item = prepared("implement", bound_seed(run_seed, make_project, make_request), db, tmp_path)
    calls = []

    def fail(conn, lease, references):
        calls.append(references)
        raise use.UseError(code, ("item",))

    monkeypatch.setattr(use, "give", fail)
    expected = LeaseLost if code == "lease_lost" else StageBlocked
    with pytest.raises(expected) as exc:
        stage(engine, item, setup_library)
    assert len(calls) == (3 if code == "library_revoked" else 1)
    row = manifest(engine, item)
    if code == "lease_lost":
        assert row is None
    else:
        reason = code if code == "library_revoked" else "library_" + code
        assert isinstance(exc.value, StageBlocked)
        assert exc.value.reason == reason
        assert row is not None and row.status == "blocked" and row.reason == reason
    with engine.connect() as conn:
        assert not conn.execute(
            select(t.library_use).where(t.library_use.c.attempt_id == item["data"].attempt_id)
        ).first()


def test_retry_records_only_final_choice(
    engine, db, run_seed, tmp_path, setup_library, monkeypatch, make_project, make_request
):
    item = prepared("implement", bound_seed(run_seed, make_project, make_request), db, tmp_path)
    original = use.give
    attempts = []

    def first_revoked(conn, lease, references):
        attempts.append(references)
        if len(attempts) == 1:
            raise use.UseError("library_revoked", (references[0].item_id,))
        return original(conn, lease, references)

    monkeypatch.setattr(use, "give", first_revoked)
    stage(engine, item, setup_library)
    assert len(attempts) == 2
    row = manifest(engine, item)
    assert row is not None
    with engine.connect() as conn:
        used = set(
            conn.scalars(
                select(t.library_use.c.item_id).where(t.library_use.c.attempt_id == item["data"].attempt_id)
            )
        )
    assert used == {ref.item_id for ref in row.manifest.library}


def test_rights_revoked_between_choice_and_give(
    engine, db, run_seed, tmp_path, setup_library, monkeypatch, make_project, make_request, owner
):
    from aegisflow.library import withdrawal

    item = prepared("implement", bound_seed(run_seed, make_project, make_request), db, tmp_path)
    original = use.give
    source = "a" * 64
    decision = withdrawal.prepare(engine)
    calls = []

    def revoke_first(conn, lease, references):
        calls.append(references)
        if len(calls) == 1:
            with engine.begin() as other:
                withdrawal.revoke(other, decision, source, reason="rights", actor_id=owner)
        return original(conn, lease, references)

    monkeypatch.setattr(use, "give", revoke_first)
    result = stage(engine, item, setup_library)
    row = manifest(engine, item)
    assert len(calls) == 2 and row is not None
    removed = {o.id for o in row.manifest.library_omitted if o.reason == "revoked_rights"}
    assert removed and removed <= {r.item_id for r in calls[0]}
    assert removed.isdisjoint({r.item_id for r in row.manifest.library})
    assert all(id not in result.packet.text for id in removed)


def test_plan_task_templates_constraints_and_legacy_bytes():
    from pydantic import ValidationError

    from tests.context.test_compiler import full_input

    _, _, _, inputs = full_input("implement")
    task = inputs.task
    assert task is not None
    assert "file_templates" not in task.model_dump(mode="json")
    data = task.model_dump(mode="json")
    assert task.model_validate(data | {"file_templates": ["one"]}).file_templates == ("one",)
    with pytest.raises(ValidationError):
        task.model_validate(data | {"file_templates": ["one", "one"]})
    with pytest.raises(ValidationError):
        task.model_validate(data | {"file_templates": [f"item-{i}" for i in range(9)]})


@pytest.mark.parametrize("stage_id", ["plan", "reproduce", "implement", "review"])
def test_stages_use_only_policy_kinds(
    engine, db, run_seed, tmp_path, setup_library, make_project, make_request, stage_id
):
    item = prepared(stage_id, bound_seed(run_seed, make_project, make_request), db, tmp_path)
    stage(engine, item, setup_library)
    row = manifest(engine, item)
    assert row is not None and row.manifest.library
    policy = next(p for p in setup_library.policy.stages if p.stage_id == stage_id)
    assert {entry.kind for entry in row.manifest.library} <= set(policy.kinds)
    assert all(scope.path == "src" for entry in row.manifest.library for scope in entry.scopes)


def test_outdated_pinned_and_later_request(
    engine, db, run_seed, tmp_path, setup_library, make_project, make_request, owner
):
    from aegisflow.library import withdrawal

    first = prepared("implement", bound_seed(run_seed, make_project, make_request), db, tmp_path / "first")
    decision = withdrawal.prepare(engine)
    with engine.begin() as conn:
        withdrawal.revoke(conn, decision, "a" * 64, reason="outdated", actor_id=owner)
    stage(engine, first, setup_library)
    row = manifest(engine, first)
    assert row is not None
    outdated = {ref.item_id for ref in row.manifest.library if ref.outdated}
    assert outdated
    later = prepared("implement", bound_seed(run_seed, make_project, make_request), db, tmp_path / "later")
    stage(engine, later, setup_library)
    after = manifest(engine, later)
    assert after is not None
    assert outdated <= {o.id for o in after.manifest.library_omitted if o.reason == "revoked_outdated"}
    assert outdated.isdisjoint({ref.item_id for ref in after.manifest.library})


@pytest.mark.parametrize("refused", [False, True])
def test_knowledge_and_library_together(
    engine,
    db,
    run_seed,
    tmp_path,
    setup_library,
    make_project,
    make_request,
    kb,  # noqa: F811
    monkeypatch,
    refused,
):
    from aegisflow.knowledge import serve
    from aegisflow.knowledge.catalog import KnowledgeRefused

    item = prepared(
        "implement", bound_seed(run_seed, make_project, make_request), db, tmp_path, {"tsconfig.json": "{}"}
    )
    item["data"] = item["data"].model_copy(update={"title": "Retry payment after a timeout"})
    kb.live(item["project"], "Retry payment only with an idempotency key", stacks=("typescript",))
    if refused:

        def deny(conn, lease, refs):
            raise KnowledgeRefused("revoked")

        monkeypatch.setattr(serve, "give", deny)
    result = stage(engine, item, setup_library, knowledge=True)
    row = manifest(engine, item)
    assert row is not None and row.manifest.library and row.manifest.knowledge
    assert any(ref.skipped is None for ref in row.manifest.knowledge) != refused
    assert "library/" in result.packet.text
    with engine.connect() as conn:
        used = set(
            conn.scalars(
                select(t.library_use.c.item_id).where(t.library_use.c.attempt_id == item["data"].attempt_id)
            )
        )
    assert used == {ref.item_id for ref in row.manifest.library}


def test_plan_template_names_reach_resolver(
    engine, db, run_seed, tmp_path, setup_library, make_project, make_request
):
    import hashlib
    import json

    from aegisflow.execution.adapter import StageArtifact

    item = prepared("implement", bound_seed(run_seed, make_project, make_request), db, tmp_path)
    artifacts = dict(item["data"].artifacts)
    value = json.loads(artifacts["plan"].content)
    value["tasks"][-1]["file_templates"] = ["unavailable-template"]
    content = json.dumps(value).encode()
    artifacts["plan"] = StageArtifact(id="plan", content=content, sha256=hashlib.sha256(content).hexdigest())
    item["data"] = item["data"].model_copy(update={"artifacts": artifacts})
    stage(engine, item, setup_library)
    row = manifest(engine, item)
    assert row is not None
    assert any(
        o.id == "unavailable-template" and o.reason == "template_unavailable"
        for o in row.manifest.library_omitted
    )


def test_resolution_error_is_recorded(
    engine, db, run_seed, tmp_path, setup_library, make_project, make_request, monkeypatch
):
    from aegisflow.library import serve
    from aegisflow.library.resolver import ResolutionError

    item = prepared("implement", bound_seed(run_seed, make_project, make_request), db, tmp_path)

    def fail(*args, **kwargs):
        raise ResolutionError("conflict", ids=("one", "two"))

    monkeypatch.setattr(serve, "resolve", fail)
    with pytest.raises(StageBlocked) as exc:
        stage(engine, item, setup_library)
    assert (exc.value.reason, exc.value.items) == ("library_conflict", ("one", "two"))
    row = manifest(engine, item)
    assert row is not None and row.reason == "library_conflict"
    assert row.manifest.blocked_items == ("one", "two")


def test_library_content_is_not_in_object_repr(setup_library):
    content = setup_library.content
    item = content.foundation_rules[0].prose
    safe = all(repr(item.content) not in repr(value) for value in (item, content, setup_library))
    assert safe


def test_scoped_paths_select_only_the_matching_stack():
    release = Release().stack("a").stack("b")
    scopes = {("apps/a", "a"): {"a": "1.0.0"}, ("apps/b", "b"): {"b": "1.0.0"}}
    result = release.resolve(scopes, paths=("apps/a/src/index.ts",))
    assert {scope.stack_id for item in result.items for scope in item.scopes} == {"a"}
    assert all(scope.path == "apps/a" for item in result.items for scope in item.scopes)


def test_withheld_unproven_check_reports_revocation():
    from tests.k22.test_c05 import check

    release = Release().stack("a", checks=(check("unproven", None),))
    digest = _digest(release.files)
    policy = LibraryPolicy(
        library_digest=digest, stages=(LibraryStagePolicy(stage_id="plan", kinds=("check",)),)
    )
    result = resolve(
        parse(dict(release.files), digest),
        digest,
        bind({("w", "a"): {"a": "1.0.0"}}),
        policy,
        "plan",
        (),
        withheld={"unproven": "rights"},
    )
    assert any(o.id == "unproven" and o.reason == "revoked_rights" for o in result.omitted)


def test_library_window_block_writes_manifest(
    engine, db, run_seed, tmp_path, setup_library, make_project, make_request
):
    item = prepared("implement", bound_seed(run_seed, make_project, make_request), db, tmp_path)
    with pytest.raises(StageBlocked) as exc:
        stage(engine, item, setup_library, window_tokens=1)
    assert exc.value.reason == "context_too_large"
    row = manifest(engine, item)
    assert row is not None and row.reason == "context_too_large"
    with engine.connect() as conn:
        assert not conn.execute(
            select(t.library_use).where(t.library_use.c.attempt_id == item["data"].attempt_id)
        ).first()


def test_second_attempt_chooses_library_again(
    engine, db, run_seed, tmp_path, setup_library, make_project, make_request, owner
):
    from sqlalchemy import func, update

    from aegisflow.library import withdrawal
    from aegisflow.orchestration.claim import Lease, claim
    from aegisflow.orchestration.policy import EnginePolicy

    item = prepared("implement", bound_seed(run_seed, make_project, make_request), db, tmp_path)
    stage(engine, item, setup_library)
    first = manifest(engine, item)
    assert first is not None
    db.execute(
        update(t.attempt)
        .where(t.attempt.c.id == item["data"].attempt_id)
        .values(ended_at=func.clock_timestamp(), holds_write=False)
    )
    first_stage = item["registry"].workflows["feature"].planning[0]
    db.execute(
        update(t.stage_run)
        .where(t.stage_run.c.id == item["run"])
        .values(status="queued", stage_id=first_stage)
    )
    db.commit()
    decision = withdrawal.prepare(engine)
    with engine.begin() as conn:
        withdrawal.revoke(conn, decision, "a" * 64, reason="rights", actor_id=owner)
    lease = claim(db, item["project"], item["run"], "test", policy=EnginePolicy(lease_ttl_s=300))
    assert isinstance(lease, Lease)
    db.execute(update(t.stage_run).where(t.stage_run.c.id == item["run"]).values(stage_id="implement"))
    db.commit()
    item["data"] = item["data"].model_copy(
        update={"attempt_id": lease.attempt_id, "generation": lease.generation}
    )
    stage(engine, item, setup_library)
    second = manifest(engine, item)
    assert second is not None
    omitted = {o.id for o in second.manifest.library_omitted if o.reason == "revoked_rights"}
    assert omitted & {ref.item_id for ref in first.manifest.library}
    assert omitted.isdisjoint({ref.item_id for ref in second.manifest.library})


def test_review_passes_changed_files_to_resolver(
    engine, db, run_seed, tmp_path, setup_library, make_project, make_request, monkeypatch
):
    from aegisflow.execution.review_source import ReviewSource
    from aegisflow.library import serve
    from tests.context.test_compiler import full_input

    item = prepared("review", bound_seed(run_seed, make_project, make_request), db, tmp_path)
    original = serve.resolve
    seen = []

    def capture(content, digest, binding, policy, stage_id, paths, templates, **kwargs):
        seen.append(paths)
        return original(content, digest, binding, policy, stage_id, paths, templates, **kwargs)

    monkeypatch.setattr(serve, "resolve", capture)
    handoff = full_input("review")[3].dependency_handoffs["TASK-1"]
    review = ReviewSource(
        head_sha=item["data"].base_sha,
        diff=b"diff",
        handoffs={"TASK-1": handoff},
        criteria=(),
        changed_files=("src/planner.ts",),
    )
    item["data"] = item["data"].model_copy(update={"task_key": None})
    stage(engine, item, setup_library, review=review)
    assert seen == [("src/planner.ts",)]


def test_three_real_revocations_block(
    engine, db, run_seed, tmp_path, setup_library, monkeypatch, make_project, make_request, owner
):
    from aegisflow.library import withdrawal

    item = prepared("implement", bound_seed(run_seed, make_project, make_request), db, tmp_path)
    original = use.give
    calls = []
    sources = iter(("a" * 64, "b" * 64, "c" * 64))

    def revoke_each(conn, lease, references):
        calls.append(references)
        decision = withdrawal.prepare(engine)
        with engine.begin() as other:
            withdrawal.revoke(other, decision, next(sources), reason="rights", actor_id=owner)
        return original(conn, lease, references)

    monkeypatch.setattr(use, "give", revoke_each)
    with pytest.raises(StageBlocked) as exc:
        stage(engine, item, setup_library)
    assert exc.value.reason == "library_revoked" and exc.value.items
    assert len(calls) == 3
    row = manifest(engine, item)
    assert row is not None and row.reason == "library_revoked"
    with engine.connect() as conn:
        assert not conn.execute(
            select(t.library_use).where(t.library_use.c.attempt_id == item["data"].attempt_id)
        ).first()
