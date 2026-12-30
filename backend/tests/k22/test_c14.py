"""Kiểm tra đóng bao và hiệu lực thu hồi."""

import pytest
from sqlalchemy import select

from aegisflow.contracts.library import LibraryReference
from aegisflow.db import tables as t
from aegisflow.library import lifecycle, use, withdrawal
from aegisflow.orchestration import commit
from tests.k22.library_support import prove
from tests.k22.test_c08 import root  # noqa: F401
from tests.orchestration.conftest import *  # noqa: F403
from tests.orchestration.conftest import REGISTRY


def test_closure_handles_cycle_diamond_and_unrelated_source():
    pairs = (("a", "b"), ("a", "c"), ("b", "d"), ("c", "d"), ("d", "a"), ("x", "y"))
    assert withdrawal.closure({"a"}, pairs) == {"a", "b", "c", "d"}


def test_rights_withdraws_attempt_and_rejects_live_use(engine, owner, root, commit_case):  # noqa: F811
    prove(root, cases=False)
    candidate = lifecycle.prepare(root)
    with engine.begin() as conn:
        release = lifecycle.import_release(conn, candidate, owner)
        lifecycle.approve(conn, release.digest, release.revision, owner)
    item = candidate.references[0]
    ref = LibraryReference(
        release_digest=release.digest, item_id=item.id, item_digest=item.digest, kind=item.kind
    )
    case = commit_case()
    with engine.begin() as conn:
        use.give(conn, case.lease, (ref,), now=case.at)
    prepared = withdrawal.prepare(engine)
    with engine.begin() as conn:
        result = withdrawal.revoke(conn, prepared, item.source_digests[0], reason="rights", actor_id=owner)
        assert result.attempts == 1
    outputs = commit.prepare_outputs(case.store, case.scope, case.stage, "feature", case.output)
    with engine.begin() as conn:
        with pytest.raises(commit.LeaseLost):
            commit.accept(conn, case.lease, outputs, registry=REGISTRY, now=case.at)
    with engine.begin() as conn:
        with pytest.raises(use.UseError, match="library_revoked"):
            use.verify_live(conn, case.lease, now=case.at)
        assert (
            conn.scalar(
                select(t.request.c.policy_epoch).where(
                    t.request.c.project_id == case.p, t.request.c.id == case.r
                )
            )
            == 1
        )
        with pytest.raises(withdrawal.WithdrawalError, match="stale"):
            withdrawal.revoke(conn, prepared, item.source_digests[0], reason="rights", actor_id=owner)


def test_outdated_keeps_existing_attempt_and_rights_upgrade_fences_it(engine, owner, root, commit_case):  # noqa: F811
    prove(root, cases=False)
    candidate = lifecycle.prepare(root)
    with engine.begin() as conn:
        release = lifecycle.import_release(conn, candidate, owner)
        lifecycle.approve(conn, release.digest, release.revision, owner)
    item = next(ref for ref in candidate.references if ref.kind == "case")
    ref = LibraryReference(
        release_digest=release.digest, item_id=item.id, item_digest=item.digest, kind=item.kind
    )
    case = commit_case()
    with engine.begin() as conn:
        use.give(conn, case.lease, (ref,), now=case.at)
    prepared = withdrawal.prepare(engine)
    with engine.begin() as conn:
        result = withdrawal.revoke(conn, prepared, item.source_digests[0], reason="outdated", actor_id=owner)
        assert result.attempts == 0
        assert (
            conn.scalar(
                select(t.request.c.policy_epoch).where(
                    t.request.c.project_id == case.p, t.request.c.id == case.r
                )
            )
            == 0
        )
        assert item.id in use.withheld(conn, case.p, case.r, case.lease.attempt_id, release.digest).lagging
        use.verify_live(conn, case.lease, now=case.at)
    with engine.begin() as conn:
        result = withdrawal.revoke(
            conn, prepared, item.source_digests[0], reason="rights", actor_id=owner, expected_revision=1
        )
        assert result.revision == 2 and result.attempts == 1
        with pytest.raises(use.UseError, match="library_revoked"):
            use.verify_live(conn, case.lease, now=case.at)


def test_decision_time_is_after_waiting_for_lock(engine, owner, tmp_path, commit_case):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Barrier

    from sqlalchemy import text

    from tests.k22.library_support import small_library

    candidate = lifecycle.prepare(small_library(tmp_path / "small", (("a" * 64, None),)))
    with engine.begin() as conn:
        release = lifecycle.import_release(conn, candidate, owner)
        lifecycle.approve(conn, release.digest, release.revision, owner)
    prepared = withdrawal.prepare(engine)
    barrier = Barrier(2, timeout=10)

    def revoke_after_start():
        with engine.begin() as conn:
            conn.execute(text("SET LOCAL application_name='c14-decision-clock'"))
            barrier.wait()
            return withdrawal.revoke(conn, prepared, "a" * 64, reason="outdated", actor_id=owner)

    with ThreadPoolExecutor(1) as pool, engine.begin() as holder:
        lifecycle._lock(holder)
        future = pool.submit(revoke_after_start)
        barrier.wait()
        with engine.connect() as watcher:
            for _ in range(1000):
                if watcher.scalar(
                    text(
                        "SELECT count(*) FROM pg_stat_activity "
                        "WHERE application_name='c14-decision-clock' AND wait_event='advisory'"
                    )
                ):
                    break
                if future.done():
                    pytest.fail("withdrawal did not wait for the lock")
            else:
                pytest.fail("withdrawal did not reach the lock")
        case = commit_case()
        holder.commit()
        future.result(10)
    ref = candidate.references[0]
    with engine.begin() as conn:
        decision = conn.execute(
            select(t.library_revocation).where(t.library_revocation.c.source_digest == "a" * 64)
        ).one()
        request = conn.execute(
            select(t.request).where(t.request.c.project_id == case.p, t.request.c.id == case.r)
        ).one()
        assert request.created_at <= decision.created_at
        assert ref.id in use.withheld(conn, case.p, case.r, case.lease.attempt_id, release.digest).lagging


def test_import_new_parent_fences_use_of_old_copy(engine, owner, tmp_path, commit_case):
    from tests.k22.library_support import small_library

    a, b = "a" * 64, "b" * 64
    first = lifecycle.prepare(small_library(tmp_path / "first", ((a, None), (b, None))))
    second = lifecycle.prepare(small_library(tmp_path / "second", ((a, None), (b, a))))
    with engine.begin() as conn:
        release = lifecycle.import_release(conn, first, owner)
        lifecycle.approve(conn, release.digest, release.revision, owner)
    item = next(ref for ref in first.references if b in ref.source_digests)
    ref = LibraryReference(
        release_digest=release.digest, item_id=item.id, item_digest=item.digest, kind=item.kind
    )
    case = commit_case()
    with engine.begin() as conn:
        use.give(conn, case.lease, (ref,), now=case.at)
    prepared = withdrawal.prepare(engine)
    with engine.begin() as conn:
        withdrawal.revoke(conn, prepared, a, reason="rights", actor_id=owner)
    with engine.begin() as conn:
        lifecycle.import_release(conn, second, owner)
    with engine.begin() as conn:
        assert (
            conn.scalar(
                select(t.request.c.policy_epoch).where(
                    t.request.c.project_id == case.p, t.request.c.id == case.r
                )
            )
            == 1
        )
        with pytest.raises(use.UseError, match="library_revoked"):
            use.verify_live(conn, case.lease, now=case.at)


def test_import_reveals_the_root_of_an_older_copy(engine, owner, tmp_path):
    from tests.k22.library_support import small_library

    a, b, c = "a" * 64, "b" * 64, "c" * 64
    old = lifecycle.prepare(small_library(tmp_path / "old", ((a, None), (c, b))))
    new = lifecycle.prepare(small_library(tmp_path / "new", ((b, a),)))
    with engine.begin() as conn:
        lifecycle.import_release(conn, old, owner)
    prepared = withdrawal.prepare(engine)
    with engine.begin() as conn:
        withdrawal.revoke(conn, prepared, a, reason="rights", actor_id=owner)
        assert set(conn.scalars(select(t.library_revocation.c.source_digest))) == {a}
        lifecycle.import_release(conn, new, owner)
        assert set(conn.scalars(select(t.library_revocation.c.source_digest))) == {a, b, c}


@pytest.mark.parametrize(
    "kind", ["rule", "review", "check", "syntax", "structure", "file_template", "test_template", "case"]
)
def test_outdated_matrix_for_each_kind(engine, owner, tmp_path, commit_case, run_seed, kind):
    from aegisflow.orchestration.claim import Lease, claim
    from aegisflow.orchestration.policy import EnginePolicy
    from tests.k22.library_support import small_library

    candidate = lifecycle.prepare(small_library(tmp_path / "small", (("a" * 64, None),)))
    with engine.begin() as conn:
        release = lifecycle.import_release(conn, candidate, owner)
        lifecycle.approve(conn, release.digest, release.revision, owner)
    item = next(ref for ref in candidate.references if ref.kind == kind)
    ref = LibraryReference(
        release_digest=release.digest, item_id=item.id, item_digest=item.digest, kind=item.kind
    )
    first, same_attempt = commit_case(), commit_case()
    project, request, run = run_seed()
    with engine.begin() as conn:
        use.give(conn, first.lease, (ref,), now=first.at)
    prepared = withdrawal.prepare(engine)
    with engine.begin() as conn:
        withdrawal.revoke(conn, prepared, item.source_digests[0], reason="outdated", actor_id=owner)
    with engine.begin() as conn:
        later = claim(conn, project, run, "worker", policy=EnginePolicy())
        assert isinstance(later, Lease)
    newer = commit_case()
    with engine.begin() as conn:
        use.give(conn, first.lease, (ref,), now=first.at)
        use.give(conn, same_attempt.lease, (ref,), now=same_attempt.at)
        assert item.id in use.withheld(conn, first.p, first.r, first.lease.attempt_id, release.digest).lagging
        if kind == "case":
            with pytest.raises(use.UseError, match="library_revoked"):
                use.give(conn, later, (ref,))
        else:
            use.give(conn, later, (ref,))
        with pytest.raises(use.UseError, match="library_revoked"):
            use.give(conn, newer.lease, (ref,), now=newer.at)
        assert (
            conn.scalar(
                select(t.request.c.policy_epoch).where(
                    t.request.c.project_id == project, t.request.c.id == request
                )
            )
            == 0
        )
        for case in (first, same_attempt, newer):
            assert (
                conn.scalar(
                    select(t.request.c.policy_epoch).where(
                        t.request.c.project_id == case.p, t.request.c.id == case.r
                    )
                )
                == 0
            )


def test_closure_across_releases_mixed_sources_and_late_copy(engine, owner, tmp_path, commit_case):
    from tests.k22.library_support import small_library

    a, b, c, d, e = (letter * 64 for letter in "abcde")
    candidates = [
        lifecycle.prepare(small_library(tmp_path / "one", ((a, None), (d, None)))),
        lifecycle.prepare(small_library(tmp_path / "two", ((b, a), (d, None)), mixed={0: d})),
        lifecycle.prepare(small_library(tmp_path / "three", ((c, b), (d, None)))),
        lifecycle.prepare(small_library(tmp_path / "cycle", ((a, c), (c, a)))),
    ]
    with engine.begin() as conn:
        releases = []
        for candidate in candidates:
            release = lifecycle.import_release(conn, candidate, owner)
            lifecycle.approve(conn, release.digest, release.revision, owner)
            releases.append(release)
    mixed_item, only_d = candidates[1].references[:2]
    assert set(mixed_item.source_digests) == {b, d}
    mixed_case, d_case = commit_case(), commit_case()
    with engine.begin() as conn:
        for case, item in ((mixed_case, mixed_item), (d_case, only_d)):
            ref = LibraryReference(
                release_digest=releases[1].digest, item_id=item.id, item_digest=item.digest, kind=item.kind
            )
            use.give(conn, case.lease, (ref,), now=case.at)
    prepared = withdrawal.prepare(engine)
    with engine.begin() as conn:
        withdrawal.revoke(conn, prepared, a, reason="outdated", actor_id=owner)
        assert (
            conn.scalar(
                select(t.library_revocation.c.reason).where(t.library_revocation.c.source_digest == b)
            )
            is None
        )
        assert (
            conn.scalar(
                select(t.request.c.policy_epoch).where(
                    t.request.c.project_id == mixed_case.p, t.request.c.id == mixed_case.r
                )
            )
            == 0
        )
    with engine.begin() as conn:
        result = withdrawal.revoke(conn, prepared, a, reason="rights", actor_id=owner, expected_revision=1)
        assert (result.revision, result.copies, result.attempts) == (2, 2, 1)
        decisions = dict(
            conn.execute(select(t.library_revocation.c.source_digest, t.library_revocation.c.reason)).all()
        )
        assert all(decisions[x] == "rights" for x in (a, b, c)) and d not in decisions
        assert (
            conn.scalar(
                select(t.request.c.policy_epoch).where(
                    t.request.c.project_id == mixed_case.p, t.request.c.id == mixed_case.r
                )
            )
            == 1
        )
        assert (
            conn.scalar(
                select(t.request.c.policy_epoch).where(
                    t.request.c.project_id == d_case.p, t.request.c.id == d_case.r
                )
            )
            == 0
        )
        use.verify_live(conn, d_case.lease, now=d_case.at)
    late = lifecycle.prepare(small_library(tmp_path / "late", ((e, c), (d, None))))
    with engine.begin() as conn:
        lifecycle.import_release(conn, late, owner)
        assert (
            conn.scalar(
                select(t.library_revocation.c.reason).where(t.library_revocation.c.source_digest == e)
            )
            == "rights"
        )
        assert (
            conn.scalar(
                select(t.library_revocation.c.reason).where(t.library_revocation.c.source_digest == d)
            )
            is None
        )


def test_decision_validation_and_stale_preparation(engine, owner, tmp_path):
    from sqlalchemy import insert

    from aegisflow.knowledge.catalog import KnowledgeRefused
    from tests.k22.library_support import small_library

    candidate = lifecycle.prepare(small_library(tmp_path / "one", (("a" * 64, None),)))
    second = lifecycle.prepare(small_library(tmp_path / "two", (("b" * 64, None),)))
    with engine.begin() as conn:
        lifecycle.import_release(conn, candidate, owner)
        conn.execute(insert(t.actor).values(id="member-c14", kind="manager", name="member"))
    prepared = withdrawal.prepare(engine)
    with engine.begin() as conn:
        with pytest.raises(KnowledgeRefused, match="not_owner"):
            withdrawal.revoke(conn, prepared, "a" * 64, reason="rights", actor_id="member-c14")
        with pytest.raises(withdrawal.WithdrawalError, match="missing"):
            withdrawal.revoke(conn, prepared, "f" * 64, reason="rights", actor_id=owner)
        with pytest.raises(withdrawal.WithdrawalError, match="stale"):
            withdrawal.revoke(conn, prepared, "a" * 64, reason="rights", actor_id=owner, expected_revision=1)
        withdrawal.revoke(conn, prepared, "a" * 64, reason="outdated", actor_id=owner)
        with pytest.raises(withdrawal.WithdrawalError, match="revoked"):
            withdrawal.revoke(
                conn, prepared, "a" * 64, reason="outdated", actor_id=owner, expected_revision=1
            )
        with pytest.raises(withdrawal.WithdrawalError, match="stale"):
            withdrawal.revoke(conn, prepared, "a" * 64, reason="rights", actor_id=owner, expected_revision=2)
        withdrawal.revoke(conn, prepared, "a" * 64, reason="rights", actor_id=owner, expected_revision=1)
        with pytest.raises(withdrawal.WithdrawalError, match="revoked"):
            withdrawal.revoke(conn, prepared, "a" * 64, reason="rights", actor_id=owner, expected_revision=2)
        with pytest.raises(withdrawal.WithdrawalError, match="revoked"):
            withdrawal.revoke(
                conn, prepared, "a" * 64, reason="outdated", actor_id=owner, expected_revision=2
            )
    with engine.begin() as conn:
        lifecycle.import_release(conn, second, owner)
        with pytest.raises(withdrawal.WithdrawalError, match="stale"):
            withdrawal.revoke(conn, prepared, "a" * 64, reason="rights", actor_id=owner, expected_revision=2)


def test_rights_fences_running_attempts_in_both_projects(engine, owner, tmp_path, commit_case):
    from tests.k22.library_support import small_library

    candidate = lifecycle.prepare(small_library(tmp_path / "small", (("a" * 64, None),)))
    with engine.begin() as conn:
        release = lifecycle.import_release(conn, candidate, owner)
        lifecycle.approve(conn, release.digest, release.revision, owner)
    item = candidate.references[0]
    ref = LibraryReference(
        release_digest=release.digest, item_id=item.id, item_digest=item.digest, kind=item.kind
    )
    first, second = commit_case(), commit_case()
    for case in (first, second):
        with engine.begin() as conn:
            use.give(conn, case.lease, (ref,), now=case.at)
    prepared = withdrawal.prepare(engine)
    with engine.begin() as conn:
        result = withdrawal.revoke(conn, prepared, "a" * 64, reason="rights", actor_id=owner)
        assert result.attempts == 2
        for case in (first, second):
            assert (
                conn.scalar(
                    select(t.request.c.policy_epoch).where(
                        t.request.c.project_id == case.p, t.request.c.id == case.r
                    )
                )
                == 1
            )
            with pytest.raises(use.UseError, match="library_revoked"):
                use.verify_live(conn, case.lease, now=case.at)


@pytest.mark.parametrize("operation", ["import", "approve", "present"])
def test_revoke_concurrent_with_library_operations(engine, owner, tmp_path, operation):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Barrier

    from sqlalchemy import text

    from aegisflow.library import registry
    from aegisflow.library.loader import LibraryError
    from tests.k22.library_support import small_library

    first = lifecycle.prepare(small_library(tmp_path / "one", (("a" * 64, None),)))
    second = lifecycle.prepare(small_library(tmp_path / "two", (("a" * 64, None), ("b" * 64, None))))
    with engine.begin() as conn:
        approved = lifecycle.import_release(conn, first, owner)
        lifecycle.approve(conn, approved.digest, approved.revision, owner)
        verified = lifecycle.import_release(conn, second, owner) if operation == "approve" else None
    prepared = withdrawal.prepare(engine)
    barrier = Barrier(2, timeout=10)

    def do_revoke():
        with engine.begin() as conn:
            conn.execute(text("SET LOCAL lock_timeout = '5s'"))
            barrier.wait()
            try:
                withdrawal.revoke(conn, prepared, "a" * 64, reason="rights", actor_id=owner)
            except withdrawal.WithdrawalError as error:
                return error.code
            return "done"

    def do_operation():
        with engine.begin() as conn:
            conn.execute(text("SET LOCAL lock_timeout = '5s'"))
            barrier.wait()
            try:
                if operation == "import":
                    lifecycle.import_release(conn, second, owner)
                elif operation == "approve":
                    assert verified is not None
                    lifecycle.approve(conn, verified.digest, verified.revision, owner)
                else:
                    registry.present(conn, approved.digest, 2)
            except LibraryError as error:
                return error.code
            return "done"

    with ThreadPoolExecutor(2) as pool:
        futures = [pool.submit(do_revoke), pool.submit(do_operation)]
        results = [future.result(20) for future in futures]
    assert results[0] in ("done", "stale")
    assert results[1] in ("done", "library_revoked")
