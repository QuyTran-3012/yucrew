"""Kiểm hợp đồng cấp Library cho Registry."""

import shutil
import threading
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest
from pydantic import ValidationError
from sqlalchemy import insert, text

from aegisflow.context import agent_versions
from aegisflow.db import tables as t
from aegisflow.library import lifecycle
from aegisflow.library.registry import LibraryChange, candidate, default_policy, present
from aegisflow.orchestration.registry import load_registry
from tests.api import conftest as api_fixtures
from tests.k22.library_support import copy_unproven, prove

database_url = api_fixtures.database_url
db = api_fixtures.db
engine = api_fixtures.engine
settings = api_fixtures.settings

ROOT = Path(__file__).resolve().parents[3]


def test_default_policy_and_budget_boundaries() -> None:
    policy = default_policy("a" * 64)
    assert not policy.cases_stacks
    kinds = {s.stage_id: s.kinds for s in policy.stages}
    registry = load_registry(ROOT)
    roles = {"planner", "tester", "developer", "reviewer"}
    assert set(kinds) == {
        key
        for key, stage in registry.stages.items()
        if (stage.kind == "llm" and stage.role in roles)
        or (stage.kind == "deterministic" and any(o.name == "verify" for o in stage.outputs))
    }
    for key, stage in registry.stages.items():
        if stage.kind == "llm" and stage.role == "planner":
            assert set(kinds[key]) == {"rule", "structure", "check", "test_template", "file_template"}
        if stage.kind == "llm" and stage.role == "reviewer":
            assert set(kinds[key]) == {"rule", "review", "check"}
    assert set(kinds["verify"]) == {"check"}
    assert "syntax" in kinds["implement"] and "structure" in kinds["plan"] and "review" in kinds["review"]
    assert "file_template" not in kinds["reproduce"] and not any("case" in k for k in kinds.values())
    stage = policy.stages[0]
    limits = {
        "stage_id": stage.stage_id,
        "foundation_tokens": 1200,
        "stack_tokens": 3000,
        "total_tokens": 10000,
    }
    assert LibraryChange.model_validate({"library_digest": "a" * 64, "stages": [limits]}).stages
    for key in ("foundation_tokens", "stack_tokens", "total_tokens"):
        with pytest.raises(ValidationError):
            LibraryChange.model_validate(
                {"library_digest": "a" * 64, "stages": [{**limits, key: limits[key] + 1}]}
            )


@pytest.fixture
def release_data(tmp_path, db):
    root = tmp_path / "library"
    copy_unproven(ROOT / "library", root)
    foundation = root / "foundation" / "rules.md"
    foundation.write_text(
        foundation.read_text().replace('"parent_digest":null', '"parent_digest":"' + "f" * 64 + '"', 1)
    )
    prove(root)
    prepared = lifecycle.prepare(root)
    with db.begin():
        db.execute(insert(t.actor).values(id="c09-owner", kind="owner", name="owner"))
        release = lifecycle.import_release(db, prepared, "c09-owner")
    return root, prepared, release


def approve_release(db, release):
    with db.begin():
        return lifecycle.approve(db, release.digest, release.revision, "c09-owner")


def expect(code, fn):
    with pytest.raises(lifecycle.LifecycleError) as error:
        fn()
    assert error.value.code == code
    assert str(error.value) == code
    return error.value


def test_draft_and_unknown_are_missing(tmp_path, db):
    root = tmp_path / "library"
    copy_unproven(ROOT / "library", root)
    prepared = lifecycle.prepare(root)
    with db.begin():
        db.execute(insert(t.actor).values(id="c09-owner", kind="owner", name="owner"))
        draft = lifecycle.import_release(db, prepared, "c09-owner")
    assert draft.state == "draft"
    for digest in (draft.digest, "0" * 64):
        expect("missing", lambda digest=digest: candidate(db, LibraryChange(library_digest=digest)))
        with db.begin():
            expect("missing", lambda digest=digest: present(db, digest, 1))


def test_only_approved_release_and_no_disk_reads(release_data, db, settings):
    root, _, release = release_data
    change = LibraryChange(library_digest=release.digest)
    expect("missing", lambda: candidate(db, change))
    approved = approve_release(db, release)
    shutil.rmtree(root)
    result = candidate(db, change)
    assert result.revision == approved.revision
    bundle = agent_versions.installed_bundle(ROOT, settings)
    assert agent_versions.with_library(bundle, result.files, result.policy).library_policy == result.policy
    # Chỉ stage được nêu đổi trần; loại nội dung của stage giữ nguyên.
    lower = LibraryChange.model_validate(
        {"library_digest": release.digest, "stages": [{"stage_id": "plan", "stack_tokens": 2500}]}
    )
    stages = {s.stage_id: s for s in candidate(db, lower).policy.stages}
    before = {s.stage_id: s for s in result.policy.stages}
    assert stages.pop("plan") == before.pop("plan").model_copy(update={"stack_tokens": 2500})
    assert stages == before
    twice = lower.model_copy(update={"stages": lower.stages * 2})
    unknown = LibraryChange.model_validate(
        {"library_digest": release.digest, "stages": [{"stage_id": "publish"}]}
    )
    for wrong in (twice, unknown):
        expect("invalid", lambda wrong=wrong: candidate(db, wrong))
    expect(
        "unknown_stack",
        lambda: candidate(db, LibraryChange(library_digest=release.digest, cases_stacks=("nonexistent",))),
    )
    stack = next(path.split("/")[1] for path in result.files if path.endswith("/stack.yaml"))
    expect(
        "cases_not_proven",
        lambda: candidate(db, LibraryChange(library_digest=release.digest, cases_stacks=(stack,))),
    )


@pytest.mark.parametrize("reason", ["rights", "outdated"])
@pytest.mark.parametrize("parent", [False, True])
def test_revoked_sources_and_parents(release_data, db, reason, parent):
    _, prepared, release = release_data
    approved = approve_release(db, release)
    ref = prepared.references[0]
    source = ref.parent_digests[0] if parent else ref.source_digests[0]
    with db.begin():
        db.execute(
            insert(t.library_revocation).values(
                source_digest=source, reason=reason, revision=1, actor_id="c09-owner"
            )
        )
    error = expect("library_revoked", lambda: candidate(db, LibraryChange(library_digest=release.digest)))
    assert ref.id in error.ids
    with db.begin():
        assert ref.id in expect("library_revoked", lambda: present(db, release.digest, approved.revision)).ids


def test_present_after_revocation_and_stale_revision(release_data, db):
    _, prepared, release = release_data
    approved = approve_release(db, release)
    result = candidate(db, LibraryChange(library_digest=release.digest))
    with db.begin():
        expect("stale", lambda: present(db, release.digest, result.revision + 1))
    with db.begin():
        db.execute(
            insert(t.library_revocation).values(
                source_digest=prepared.references[0].source_digests[0],
                reason="rights",
                revision=1,
                actor_id="c09-owner",
            )
        )
    with db.begin():
        expect("library_revoked", lambda: present(db, release.digest, approved.revision))


def test_present_waits_for_revocation(release_data, db, engine):
    _, prepared, release = release_data
    approved = approve_release(db, release)
    barrier = threading.Barrier(2, timeout=10)

    def attempt():
        with engine.begin() as conn:
            conn.execute(text("SET LOCAL application_name='c09-present'"))
            barrier.wait()
            return expect("library_revoked", lambda: present(conn, release.digest, approved.revision)).code

    with ThreadPoolExecutor(1) as pool, engine.begin() as holder:
        lifecycle._lock(holder)
        holder.execute(
            insert(t.library_revocation).values(
                source_digest=prepared.references[0].source_digests[0],
                reason="rights",
                revision=1,
                actor_id="c09-owner",
            )
        )
        future = pool.submit(attempt)
        barrier.wait()
        query = text(
            "SELECT count(*) FROM pg_stat_activity WHERE application_name='c09-present' "
            "AND wait_event='advisory'"
        )
        for _ in range(200):
            with engine.connect() as watcher:
                if watcher.scalar(query):
                    break
            threading.Event().wait(0.02)
        else:
            pytest.fail("không chờ advisory lock")
        holder.commit()
        assert future.result(20) == "library_revoked"
