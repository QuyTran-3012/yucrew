# ruff: noqa: F811
from datetime import UTC, datetime

from aegisflow.api.blobs import BlobStore
from aegisflow.skills_import import store
from tests.api.conftest import database_url, db, engine  # noqa: F401


def test_cycle_records_failure(engine, db, tmp_path):
    from aegisflow.skills_import.cycle import SkillSearchCycle

    with engine.begin() as conn:
        store.create(conn, "search", {"kind": "link", "url": "invalid"}, "owner", datetime.now(UTC))
    assert SkillSearchCycle(engine, "worker", BlobStore(tmp_path)).run()
    with engine.begin() as conn:
        row = store.get(conn, "search")
        assert row and row["state"] == "failed" and row["code"] == "link_not_supported"


def test_ready_and_failure_codes(engine, db, tmp_path, monkeypatch):
    import hashlib

    from aegisflow.skills_import import cycle
    from aegisflow.skills_import.find import Result
    from aegisflow.skills_import.kinds import Candidate, Source
    from aegisflow.skills_import.links import ImportFailure

    source = Source(
        url="https://github.com/a/b", owner="a", repo="b", path="", commit="a" * 40, official=False
    )
    candidate = Candidate(
        id="one",
        kind="skill",
        name="name",
        summary="text",
        source=source,
        stars=None,
        license=None,
        updated_at=None,
        bytes=1,
    )
    result = Result(
        candidate=candidate,
        archive=b"bytes",
        digest=hashlib.sha256(b"bytes").hexdigest(),
        findings=(),
        parts=(),
    )
    code = None

    async def find(remote, url):
        if code:
            raise ImportFailure(code)
        return (result,)

    monkeypatch.setattr(cycle, "find_link", find)
    runner = cycle.SkillSearchCycle(engine, "worker", BlobStore(tmp_path))
    for n, code in enumerate(
        (
            None,
            "link_not_supported",
            "not_found",
            "private_repository",
            "too_large",
            "rate_limited",
            "network_error",
            "nothing_found",
            "unsafe_archive",
        )
    ):
        with engine.begin() as conn:
            store.create(conn, str(n), {"kind": "link", "url": "x"}, "owner", datetime.now(UTC))
        assert runner.run()
        with engine.begin() as conn:
            row = store.get(conn, str(n))
            assert row and row["state"] == ("failed" if code else "ready")
            assert row["code"] == code
            if not code:
                assert row["candidates"][0]["digest"] == result.digest
                assert runner.blobs.verify(result.digest)
    assert not runner.run()


def test_crash_retry_and_fencing(engine, db, tmp_path, monkeypatch):
    import time
    from datetime import timedelta

    import pytest

    from aegisflow.skills_import import cycle
    from aegisflow.skills_import.links import ImportFailure

    async def crash(remote, url):
        raise RuntimeError()

    monkeypatch.setattr(cycle, "find_link", crash)
    runner = cycle.SkillSearchCycle(engine, "worker", BlobStore(tmp_path), lease=timedelta(milliseconds=60))
    with engine.begin() as conn:
        store.create(conn, "crash", {"kind": "link", "url": "x"}, "owner", datetime.now(UTC))
    with pytest.raises(RuntimeError):
        runner.run()
    time.sleep(0.1)
    with pytest.raises(RuntimeError):
        runner.run()
    time.sleep(0.1)
    assert not runner.run()
    with engine.begin() as conn:
        row = store.get(conn, "crash")
        assert row and row["state"] == "failed" and row["code"] == "network_error"

    with engine.begin() as conn:
        store.create(conn, "retry", {"kind": "link", "url": "x"}, "owner", datetime.now(UTC))
    with pytest.raises(RuntimeError):
        runner.run()
    time.sleep(0.1)

    async def failure(remote, url):
        raise ImportFailure("nothing_found")

    monkeypatch.setattr(cycle, "find_link", failure)
    assert runner.run()
    with engine.begin() as conn:
        row = store.get(conn, "retry")
        assert row and row["claim_count"] == 2 and row["code"] == "nothing_found"


def test_lease_renewed_and_two_workers(engine, db, tmp_path, monkeypatch):
    import threading
    from datetime import timedelta

    from aegisflow.skills_import import cycle
    from aegisflow.skills_import.links import ImportFailure

    started, release = threading.Event(), threading.Event()

    async def slow(remote, url):
        started.set()
        assert release.wait(2)
        raise ImportFailure("nothing_found")

    monkeypatch.setattr(cycle, "find_link", slow)
    one = cycle.SkillSearchCycle(engine, "one", BlobStore(tmp_path), lease=timedelta(milliseconds=150))
    two = cycle.SkillSearchCycle(engine, "two", BlobStore(tmp_path), lease=timedelta(milliseconds=150))
    with engine.begin() as conn:
        store.create(conn, "slow", {"kind": "link", "url": "x"}, "owner", datetime.now(UTC))
    thread = threading.Thread(target=one.run)
    thread.start()
    assert started.wait(2)
    assert not release.wait(0.35)
    assert not two.run()
    release.set()
    thread.join(2)
    assert not thread.is_alive()
    with engine.begin() as conn:
        row = store.get(conn, "slow")
        assert row and row["state"] == "failed" and row["claim_count"] == 1


def test_cancel_between_calls(engine, db, tmp_path, monkeypatch):
    from aegisflow.skills_import import cycle

    async def fetch(remote, url):
        with engine.begin() as conn:
            row = store.get(conn, "cancel")
            assert row and store.cancel(conn, "cancel", row["revision"], datetime.now(UTC))
        await remote.json("https://skills.sh/api/search")
        raise AssertionError("second call ran")

    monkeypatch.setattr(cycle, "find_link", fetch)
    with engine.begin() as conn:
        store.create(conn, "cancel", {"kind": "link", "url": "x"}, "owner", datetime.now(UTC))
    assert cycle.SkillSearchCycle(engine, "worker", BlobStore(tmp_path)).run()
    with engine.begin() as conn:
        row = store.get(conn, "cancel")
        assert row and row["state"] == "cancelled"


def test_crash_once_then_ready(engine, db, tmp_path, monkeypatch):
    import time
    from datetime import timedelta

    import pytest

    from aegisflow.skills_import import cycle

    calls = 0

    async def fetch(remote, url):
        nonlocal calls
        calls += 1
        if calls == 1:
            raise RuntimeError()
        return ()

    monkeypatch.setattr(cycle, "find_link", fetch)
    runner = cycle.SkillSearchCycle(engine, "worker", BlobStore(tmp_path), lease=timedelta(milliseconds=100))
    with engine.begin() as conn:
        store.create(conn, "retry-ready", {"kind": "link", "url": "x"}, "owner", datetime.now(UTC))
    with pytest.raises(RuntimeError):
        runner.run()
    time.sleep(0.15)
    assert runner.run()
    with engine.begin() as conn:
        row = store.get(conn, "retry-ready")
        assert row and row["state"] == "ready" and row["claim_count"] == 2


def test_lost_fence_during_publication_does_not_save_candidates(engine, db, tmp_path, monkeypatch):
    import hashlib

    from aegisflow.skills_import import cycle
    from aegisflow.skills_import.find import Result
    from aegisflow.skills_import.kinds import Candidate, Source

    candidate = Candidate(
        id="one",
        kind="skill",
        name="name",
        summary="text",
        source=Source(
            url="https://github.com/a/b", owner="a", repo="b", path="", commit="a" * 40, official=False
        ),
        stars=None,
        license=None,
        updated_at=None,
        bytes=1,
    )
    result = Result(
        candidate=candidate,
        archive=b"bytes",
        digest=hashlib.sha256(b"bytes").hexdigest(),
        findings=(),
        parts=(),
    )

    async def find(remote, url):
        return (result,)

    monkeypatch.setattr(cycle, "find_link", find)
    monkeypatch.setattr(store, "finish", lambda *args: False)
    with engine.begin() as conn:
        store.create(conn, "lost", {"kind": "link", "url": "x"}, "owner", datetime.now(UTC))
    assert cycle.SkillSearchCycle(engine, "worker", BlobStore(tmp_path)).run()
    with engine.begin() as conn:
        row = store.get(conn, "lost")
        assert row and row["candidates"] == []
