"""Kiểm tra cấp mục cho attempt trong cơ sở dữ liệu."""

import pytest
from sqlalchemy import func, select

from aegisflow.contracts.library import LibraryReference
from aegisflow.db import tables as t
from aegisflow.library import lifecycle, use
from tests.k22.library_support import prove
from tests.k22.test_c08 import root  # noqa: F401
from tests.orchestration.conftest import *  # noqa: F403


def test_give_is_idempotent_and_stale_batch_is_atomic(engine, owner, root, commit_case):  # noqa: F811
    prove(root, cases=False)
    candidate = lifecycle.prepare(root)
    with engine.begin() as conn:
        release = lifecycle.import_release(conn, candidate, owner)
        lifecycle.approve(conn, release.digest, release.revision, owner)
    case = commit_case()
    refs = [
        LibraryReference(release_digest=release.digest, item_id=r.id, item_digest=r.digest, kind=r.kind)
        for r in candidate.references[:2]
    ]
    bad = refs[1].model_copy(update={"item_digest": "f" * 64})
    with engine.begin() as conn:
        with pytest.raises(use.UseError, match="stale_digest"):
            use.give(conn, case.lease, (refs[0], bad), now=case.at)
        assert conn.scalar(select(func.count()).select_from(t.library_use)) == 0
        with pytest.raises(use.UseError, match="missing"):
            use.give(conn, case.lease, (refs[0].model_copy(update={"item_id": "absent"}),), now=case.at)
        with pytest.raises(use.UseError, match="lease_lost"):
            use.give(conn, case.lease.model_copy(update={"generation": 999}), refs, now=case.at)
        use.give(conn, case.lease, refs, now=case.at)
        use.give(conn, case.lease, refs, now=case.at)
        use.verify_live(conn, case.lease, now=case.at)
        assert conn.scalar(select(func.count()).select_from(t.library_use)) == 2


def test_independent_attempts_share_the_library_lock(engine, owner, root, commit_case):  # noqa: F811
    from concurrent.futures import ThreadPoolExecutor
    from threading import Barrier

    prove(root, cases=False)
    candidate = lifecycle.prepare(root)
    with engine.begin() as conn:
        release = lifecycle.import_release(conn, candidate, owner)
        lifecycle.approve(conn, release.digest, release.revision, owner)
    item = candidate.references[0]
    ref = LibraryReference(
        release_digest=release.digest, item_id=item.id, item_digest=item.digest, kind=item.kind
    )
    first, second = commit_case(), commit_case()
    barrier = Barrier(2, timeout=10)

    def other():
        with engine.begin() as conn:
            barrier.wait()
            use.give(conn, second.lease, (ref,), now=second.at)

    with ThreadPoolExecutor(max_workers=1) as pool, engine.begin() as conn:
        use.give(conn, first.lease, (ref,), now=first.at)
        future = pool.submit(other)
        barrier.wait()
        future.result(timeout=10)


@pytest.fixture
def library(engine, owner, tmp_path):
    from tests.k22.library_support import small_library

    candidate = lifecycle.prepare(small_library(tmp_path / "small", (("a" * 64, None),)))
    with engine.begin() as conn:
        release = lifecycle.import_release(conn, candidate, owner)
        lifecycle.approve(conn, release.digest, release.revision, owner)
    return candidate, release


def ref_for(release, item):
    return LibraryReference(
        release_digest=release.digest, item_id=item.id, item_digest=item.digest, kind=item.kind
    )


def test_give_acquires_shared_lock_before_validating(engine, owner):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Barrier

    from sqlalchemy import text

    from aegisflow.library.lifecycle import _lock

    barrier = Barrier(2, timeout=10)

    def attempt():
        from datetime import UTC, datetime

        from aegisflow.orchestration.claim import Lease

        lease = Lease(
            project_id="p",
            request_id="r",
            run_id="x",
            attempt_id="y",
            generation=1,
            policy_epoch=0,
            expires_at=datetime.now(UTC),
        )
        ref = LibraryReference(release_digest="f" * 64, item_id="x", item_digest="e" * 64, kind="rule")
        with engine.begin() as conn:
            conn.execute(text("SET LOCAL application_name='c13-lock-test'"))
            barrier.wait()
            with pytest.raises(use.UseError, match="missing"):
                use.give(conn, lease, (ref,))

    with ThreadPoolExecutor(1) as pool, engine.begin() as holder:
        _lock(holder)
        future = pool.submit(attempt)
        barrier.wait()
        with engine.connect() as watcher:
            for _ in range(1000):
                if watcher.scalar(
                    text(
                        "SELECT count(*) FROM pg_stat_activity "
                        "WHERE application_name='c13-lock-test' AND wait_event='advisory'"
                    )
                ):
                    break
                if future.done():
                    pytest.fail("give did not wait for the shared lock")
            else:
                pytest.fail("give did not reach the lock")
        holder.commit()
        future.result(10)


def test_reference_validation_and_cross_project_access(engine, owner, library, tmp_path, commit_case):
    from tests.k22.library_support import small_library

    candidate, release = library
    other_candidate = lifecycle.prepare(small_library(tmp_path / "second", (("b" * 64, None),)))
    with engine.begin() as conn:
        second = lifecycle.import_release(conn, other_candidate, owner)
    case, other = commit_case(), commit_case()
    ref = ref_for(release, candidate.references[0])
    with engine.begin() as conn:
        with pytest.raises(use.UseError, match="missing"):
            use.give(conn, case.lease, (ref_for(second, other_candidate.references[0]),), now=case.at)
        with pytest.raises(use.UseError, match="missing"):
            use.give(conn, case.lease, (ref, ref_for(second, other_candidate.references[0])), now=case.at)
        with pytest.raises(use.UseError, match="missing"):
            use.give(conn, case.lease, (ref.model_copy(update={"kind": "case"}),), now=case.at)
        use.give(conn, case.lease, (ref,), now=case.at)
        forged = case.lease.model_copy(update={"project_id": other.p})
        with pytest.raises(use.UseError, match="lease_lost"):
            use.give(conn, forged, (ref,), now=case.at)
        with pytest.raises(use.UseError, match="missing"):
            use.withheld(conn, other.p, case.r, case.lease.attempt_id, release.digest)
        assert conn.scalar(select(func.count()).select_from(t.library_use)) == 1


def test_restart_preserves_use_and_live_decisions(engine, owner, library, commit_case):
    from sqlalchemy import create_engine

    from aegisflow.library import withdrawal

    candidate, release = library
    case = commit_case()
    item = candidate.references[0]
    ref = ref_for(release, item)
    with engine.begin() as conn:
        use.give(conn, case.lease, (ref,), now=case.at)
        before = use.withheld(conn, case.p, case.r, case.lease.attempt_id, release.digest)
    replacement = create_engine(engine.url)
    try:
        with replacement.begin() as conn:
            assert use.withheld(conn, case.p, case.r, case.lease.attempt_id, release.digest) == before
            use.give(conn, case.lease, (ref,), now=case.at)
            use.verify_live(conn, case.lease, now=case.at)
            assert conn.scalar(select(func.count()).select_from(t.library_use)) == 1
        prepared = withdrawal.prepare(replacement)
        with replacement.begin() as conn:
            withdrawal.revoke(conn, prepared, item.source_digests[0], reason="rights", actor_id=owner)
        with engine.begin() as conn:
            after = use.withheld(conn, case.p, case.r, case.lease.attempt_id, release.digest)
        assert item.id in after.rights
        for current in (engine, replacement):
            with current.begin() as conn:
                assert use.withheld(conn, case.p, case.r, case.lease.attempt_id, release.digest) == after
                with pytest.raises(use.UseError, match="library_revoked"):
                    use.give(conn, case.lease, (ref,), now=case.at)
                with pytest.raises(use.UseError, match="library_revoked"):
                    use.verify_live(conn, case.lease, now=case.at)
                assert conn.scalar(select(func.count()).select_from(t.library_use)) == 1
    finally:
        replacement.dispose()


@pytest.mark.parametrize("first", ["give", "revoke"])
def test_give_revoke_forced_orders_and_usage(engine, owner, library, commit_case, first):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Barrier

    from aegisflow.contracts.usage import UsageRecord
    from aegisflow.library import withdrawal
    from aegisflow.orchestration import commit
    from aegisflow.usage.funds import CallScope, lock_funds
    from aegisflow.usage.policy import BudgetPolicy
    from aegisflow.usage.reserve import reserve, settle
    from tests.orchestration.conftest import REGISTRY

    candidate, release = library
    item = candidate.references[0]
    ref = ref_for(release, item)
    case = commit_case()
    prepared = withdrawal.prepare(engine)
    with engine.begin() as conn:
        funds = lock_funds(
            conn,
            CallScope(
                project_id=case.p,
                request_id=case.r,
                request_limit=100000,
                call_key=case.lease.attempt_id,
                call_limit=100000,
            ),
            defaults=BudgetPolicy(),
            now=case.at,
        )
        reserve(
            conn,
            "call",
            funds,
            1000,
            project_id=case.p,
            request_id=case.r,
            attempt_id=case.lease.attempt_id,
            now=case.at,
        )
    barrier = Barrier(2, timeout=10)

    def competing():
        with engine.begin() as conn:
            barrier.wait()
            if first == "give":
                withdrawal.revoke(conn, prepared, item.source_digests[0], reason="rights", actor_id=owner)
                return "revoked"
            try:
                use.give(conn, case.lease, (ref,), now=case.at)
            except use.UseError as error:
                return error.code
            return "given"

    with ThreadPoolExecutor(1) as pool, engine.begin() as holder:
        if first == "give":
            use.give(holder, case.lease, (ref,), now=case.at)
        else:
            withdrawal.revoke(holder, prepared, item.source_digests[0], reason="rights", actor_id=owner)
        future = pool.submit(competing)
        barrier.wait()
        holder.commit()
        outcome = future.result(10)
    if first == "give":
        assert outcome == "revoked"
        outputs = commit.prepare_outputs(case.store, case.scope, case.stage, "feature", case.output)
        with engine.begin() as conn:
            with pytest.raises(commit.LeaseLost):
                commit.accept(conn, case.lease, outputs, registry=REGISTRY, now=case.at)
        receipt = UsageRecord(
            provider="fake",
            adapter_namespace="test",
            adapter_call_key="call",
            input_total=100,
            output_total=16,
        )
        with engine.begin() as conn:
            result = settle(conn, case.p, "call", (receipt,), final=True, now=case.at)
            assert result.spent == 116
            assert (
                conn.scalar(
                    select(func.count())
                    .select_from(t.usage_record)
                    .where(t.usage_record.c.attempt_id == case.lease.attempt_id)
                )
                == 1
            )
    else:
        assert outcome == "library_revoked"
        with engine.begin() as conn:
            assert conn.scalar(select(func.count()).select_from(t.library_use)) == 0
