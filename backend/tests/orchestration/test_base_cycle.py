"""Các trường hợp không được ghi khi theo dõi base."""

import pytest
from sqlalchemy import select, update

from aegisflow.db import tables as t
from aegisflow.delivery.transport import TransportFailed
from aegisflow.orchestration.base_cycle import BaseCycle
from tests.orchestration.base_fixtures import build_base_case, commit


@pytest.fixture
def case(
    engine, db, tmp_path, make_project, seed_gate, add_gate, owner, bind_repository, settings, monkeypatch
):
    item = build_base_case(engine, tmp_path, make_project, seed_gate, add_gate, owner)
    repo = bind_repository(
        item.seeded.project_id, github_repo_id=1, identity="https://github.com/example/repo"
    )
    receipt = {"repository_id": repo, "owner": "example", "name": "repo", "base_branch": "main"}
    with engine.begin() as conn:
        conn.execute(
            update(t.external_operation)
            .where(t.external_operation.c.kind == "pull_request")
            .values(receipt=receipt)
        )
    cycle = BaseCycle(engine, settings.model_copy(update={"github": "real", "data_dir": tmp_path}))

    class Remote:
        tip = item.base
        fail = False

        def ls_remote(self, clone, remote, refs):
            if self.fail:
                raise TransportFailed("remote_unavailable")
            return {refs[0]: self.tip}

        def fetch(self, clone, remote, branch, into):
            return self.tip

    remote = Remote()
    monkeypatch.setattr(cycle, "resources", lambda row, repository: (None, remote, item.repo))
    return item, cycle, remote


def snapshot(item):
    with item.engine.connect() as conn:
        return (conn.execute(select(t.request)).one(), conn.execute(select(t.repository_binding)).one())


def test_same_tip_does_not_write(case):
    item, cycle, _ = case
    before = snapshot(item)
    assert cycle()
    assert snapshot(item) == before


def test_network_failure_preserves_rows_and_waits(case):
    item, cycle, remote = case
    remote.fail = True
    before = snapshot(item)
    assert cycle()
    assert snapshot(item) == before
    assert len(cycle.waiting) == 1
    assert not cycle()


def test_missing_checkpoint_replans(case):
    item, cycle, remote = case
    remote.tip = commit(item.repo, item.base, {"outside.txt": "changed\n"})
    assert cycle()
    request, binding = snapshot(item)
    assert request.base_sha == remote.tip and request.status == "planning"
    assert binding.remote_sha == remote.tip


def test_replanned_base_uses_fresh_confirmation_not_old_refresh_warning(case):
    from datetime import UTC, datetime, timedelta

    item, cycle, remote = case
    old_time = datetime.now(UTC) - timedelta(days=1)
    with item.engine.begin() as conn:
        conn.execute(
            update(t.request)
            .where(t.request.c.id == item.seeded.request_id)
            .values(base_fetched_at=old_time, base_refresh_error="network_failed")
        )
        conn.execute(
            update(t.repository_binding).values(remote_fetched_at=old_time, refresh_error="network_failed")
        )
    remote.tip = commit(item.repo, item.base, {"outside.txt": "changed\n"})
    assert cycle()
    request, binding = snapshot(item)
    assert request.base_sha == binding.remote_sha == remote.tip
    assert binding.remote_fetched_at > old_time
    assert request.base_fetched_at == binding.remote_fetched_at
    assert request.base_refresh_error is None


def test_simulated_mode_never_reads_candidates(engine, settings, monkeypatch):
    cycle = BaseCycle(engine, settings.model_copy(update={"github": "simulated"}))

    def unexpected():
        raise AssertionError("unexpected candidate query")

    monkeypatch.setattr(cycle, "candidates", unexpected)
    assert not cycle()


def test_rewritten_history_blocks_request(case):
    item, cycle, remote = case
    remote.tip = commit(item.repo, item.initial, {"outside.txt": "rewritten\n"})
    assert cycle()
    request, binding = snapshot(item)
    assert request.base_sha == item.base
    assert request.status == "blocked"
    assert request.blocked_reason == "stale_revision"
    assert binding.remote_sha == remote.tip


def test_open_merge_does_not_contact_remote(case, monkeypatch):
    from sqlalchemy import insert

    item, cycle, remote = case
    with item.engine.begin() as conn:
        conn.execute(
            insert(t.external_operation).values(
                project_id=item.seeded.project_id,
                id="pending-merge",
                request_id=item.seeded.request_id,
                kind="merge",
                status="intended",
            )
        )

    def unexpected(*args):
        raise AssertionError("unexpected remote call")

    monkeypatch.setattr(remote, "ls_remote", unexpected)
    before = snapshot(item)
    assert cycle()
    assert snapshot(item) == before
    assert not cycle.waiting


def test_snapshot_is_prepared_before_repository_advisory_lock(case, active_transactions):
    from tests.orchestration.conftest import REGISTRY

    _, cycle, _ = case
    seen = []

    def resolve(version):
        assert not active_transactions
        seen.append(version)
        return REGISTRY

    cycle.resolver = resolve
    assert cycle()
    assert seen == [None]
