import pytest

from aegisflow.delivery.candidate import DeliveryRejected
from aegisflow.execution.task_source import load_candidate
from tests.delivery.test_checkpoints import patch
from tests.orchestration.test_task_source import source_fixture as source_fixture


@pytest.fixture
def candidate_fixture(source_fixture):
    return source_fixture


def test_candidate_complete_deterministic_and_changed(candidate_fixture):
    f = candidate_fixture
    f.data.title, f.data.request_key = "Title", "REQ-1"
    for i in range(1, 13):
        f.add(f"TASK-{i}", "diff", patch(f"TASK-{i}.txt", str(i)))
    first = load_candidate(f.engine, f.store, clone=f.repo, stage_input=f.data)
    assert load_candidate(f.engine, f.store, clone=f.repo, stage_input=f.data).head_sha == first.head_sha
    f.add("TASK-1", "diff", patch("TASK-1.txt", "changed"))
    assert load_candidate(f.engine, f.store, clone=f.repo, stage_input=f.data).head_sha != first.head_sha


def test_candidate_missing(candidate_fixture):
    f = candidate_fixture
    f.data.title, f.data.request_key = "Title", "REQ-1"
    with pytest.raises(DeliveryRejected, match="checkpoint_missing"):
        load_candidate(f.engine, f.store, clone=f.repo, stage_input=f.data)


def test_candidate_checks_blobs_and_releases_connection(candidate_fixture, monkeypatch):
    from aegisflow.contracts.artifacts import ArtifactError
    from aegisflow.execution import task_source

    f = candidate_fixture
    f.data.title, f.data.request_key = "Title", "REQ-1"
    digests = [f.add(f"TASK-{i}", "diff", patch(f"TASK-{i}.txt", str(i))) for i in range(1, 13)]
    digest = digests[-1]
    original = task_source.assemble
    baseline = f.engine.pool.checkedout()

    def checked(*args, **kwargs):
        assert f.engine.pool.checkedout() == baseline
        return original(*args, **kwargs)

    monkeypatch.setattr(task_source, "assemble", checked)
    load_candidate(f.engine, f.store, clone=f.repo, stage_input=f.data)
    f.store._path(digest).chmod(0o600)
    f.store._path(digest).write_bytes(b"bad")
    with pytest.raises(ArtifactError, match="artifact_corrupt"):
        load_candidate(f.engine, f.store, clone=f.repo, stage_input=f.data)


def test_candidate_refuses_unchecked_checkpoint_packages(candidate_fixture):
    from sqlalchemy import update

    from aegisflow.db import tables as t
    from aegisflow.library.packages import PackageRejected

    f = candidate_fixture
    f.data.title, f.data.request_key = "Title", "REQ-1"
    f.payload["outside_library"] = [
        {"name": "approved", "ecosystem": "npm", "purpose": "Feature", "reason": "Needed"}
    ]
    f.payload["tasks"][0]["allowed_files"] = ["TASK-1.txt", "package.json"]
    with f.engine.begin() as conn:
        conn.execute(update(t.plan).where(t.plan.c.request_id == f.data.request_id).values(payload=f.payload))
    for i in range(1, 13):
        content = patch(f"TASK-{i}.txt", str(i))
        if i == 1:
            content += patch("package.json", '{"dependencies":{"socket.io":"1"}}')
        f.add(f"TASK-{i}", "diff", content)
    with pytest.raises(PackageRejected, match="package_undeclared") as caught:
        load_candidate(f.engine, f.store, clone=f.repo, stage_input=f.data)
    assert caught.value.paths == ("socket.io in package.json",)
