import pytest

from tests.api.conftest import *  # noqa: F403


def test_project_without_repository_has_no_proposal(client, signed_in, member_project):
    project = member_project("No repository")
    response = client.get(f"/api/v1/projects/{project}/library")
    assert response.status_code == 200
    assert response.json()["proposal"] is None
    assert response.json()["proposalDiffers"] is False


def test_item_view_records_stack():
    from aegisflow.api.library import ItemView

    item = ItemView(
        id="example",
        kind="rule",
        digest="a" * 64,
        state="usable",
        sources=(),
        receiptDigest=None,
        content=None,
        stack="nextjs",
    )
    assert item.stack == "nextjs"


def test_detail_reports_foundation_and_stack(client, signed_in, engine, owner, tmp_path):
    from aegisflow.library import lifecycle
    from tests.k22.library_support import small_library

    library = small_library(tmp_path / "library", (("a" * 64, None),))
    candidate = lifecycle.prepare(library)
    with engine.begin() as conn:
        release = lifecycle.import_release(conn, candidate, owner)
    response = client.get(f"/api/v1/library/releases/{release.digest}")
    assert response.status_code == 200
    items = response.json()["items"]
    assert any(item["stack"] is None for item in items)
    assert any(item["stack"] == "typescript" for item in items)


def test_scan_migration_up_down_preserves_project(engine):
    from sqlalchemy import text

    from aegisflow.db.migrate import migrate

    with engine.connect() as conn, conn.begin():
        conn.execute(text("CREATE SCHEMA c39_upgrade"))
        conn.execute(text("SET LOCAL search_path TO c39_upgrade"))
        migrate(conn, "0020_stack_library")
        conn.execute(text("INSERT INTO project (id, name) VALUES ('c39', 'example')"))
        migrate(conn, "0021_library_scan")
        assert conn.scalar(text("SELECT count(*) FROM project_library_scan")) == 0
        migrate(conn, "0020_stack_library")
        assert conn.scalar(text("SELECT count(*) FROM project WHERE id = 'c39'")) == 1
        conn.rollback()


def test_scan_reads_commit_and_retries_missing_clone(engine, db, member_project, bind_repository, tmp_path):
    import os
    import subprocess

    from sqlalchemy import select, update

    from aegisflow.db import tables as t
    from aegisflow.library import loader, scan
    from aegisflow.library.lifecycle import prepare
    from tests.k22.library_support import small_library

    root = tmp_path / "source"
    root.mkdir()
    env = dict(os.environ, GIT_CONFIG_NOSYSTEM="1", GIT_CONFIG_GLOBAL="/dev/null")

    def git(*args):
        return (
            subprocess.run(
                ["git", "-c", "core.hooksPath=/dev/null", *args],
                cwd=root,
                env=env,
                check=True,
                capture_output=True,
                timeout=10,
            )
            .stdout.decode()
            .strip()
        )

    git("init", "-q")
    git("config", "user.name", "test")
    git("config", "user.email", "test@example.invalid")
    (root / "package.json").write_text('{"dependencies":{"react":"1.0.0"}}')
    git("add", "package.json")
    git("commit", "-qm", "initial")
    sha = git("rev-parse", "HEAD")
    bare = tmp_path / "repo.git"
    git("clone", "-q", "--bare", ".", str(bare))
    project = member_project("scan")
    repo = bind_repository(project, clone_path=str(bare), remote_sha=sha)
    candidate = prepare(small_library(tmp_path / "library", (("a" * 64, None),)))
    content = loader.parse(candidate.files, candidate.digest)
    stacks = tuple(item.metadata for item in content.stacks)
    assert scan.scan(engine, candidate.digest, stacks)
    with engine.connect() as conn:
        row = conn.execute(select(t.project_library_scan)).one()
        assert row.base_sha == sha
        assert row.proposal["packages"] == [{"ecosystem": "npm", "name": "react"}]
        assert any(e["stack_id"] == "react" for e in row.proposal["entries"])
        assert scan.next_scan(conn, candidate.digest) is None
    with engine.begin() as conn:
        conn.execute(update(t.project_library_scan).values(proposal={"entries": [], "omitted": 0}))
        assert scan.next_scan(conn, candidate.digest) is not None
    assert scan.scan(engine, candidate.digest, stacks)
    with engine.begin() as conn:
        conn.execute(
            update(t.repository_binding)
            .where(t.repository_binding.c.id == repo)
            .values(epoch=1, clone_path=str(tmp_path / "missing"))
        )
    assert scan.scan(engine, candidate.digest, stacks)
    with engine.connect() as conn:
        row = conn.execute(select(t.project_library_scan)).one()
        assert row.error_code is not None and row.retry_at is not None
        assert scan.next_scan(conn, candidate.digest) is None


def test_worker_scan_interval_tracks_work(engine, monkeypatch):
    from aegisflow.library import scan
    from aegisflow.orchestration.policy import EnginePolicy
    from aegisflow.orchestration.worker import WorkerService

    service = object.__new__(WorkerService)
    service.engine = engine
    service.data_dir = None
    service.policy = EnginePolicy()
    monkeypatch.setattr(scan, "effective", lambda conn, version: ("a" * 64, ()))
    monkeypatch.setattr(scan, "scan", lambda *args, **kwargs: True)
    service._scan_library()
    assert 4 <= service._next_scan - __import__("time").monotonic() <= 5
    monkeypatch.setattr(scan, "scan", lambda *args, **kwargs: False)
    service._scan_library()
    assert 59 <= service._next_scan - __import__("time").monotonic() <= 60


def test_proposal_diff_and_archived_repository(
    client, signed_in, member_project, bind_repository, engine, owner
):
    from sqlalchemy import insert, update

    from aegisflow.db import tables as t

    project = member_project("proposal")
    repo = bind_repository(project, remote_sha="b" * 40)
    with engine.begin() as conn:
        conn.execute(
            insert(t.project_library_scan).values(
                project_id=project,
                repository_id=repo,
                repository_epoch=0,
                base_sha="b" * 40,
                library_digest="a" * 64,
                proposal={
                    "entries": [
                        {
                            "path": ".",
                            "stack_id": "react",
                            "versions": {"react": "1.0.0"},
                            "unknown": {},
                            "reason": None,
                        },
                        {
                            "path": "other",
                            "stack_id": None,
                            "versions": {},
                            "unknown": {},
                            "reason": "unreadable_manifest",
                        },
                    ],
                    "omitted": 0,
                },
            )
        )
        conn.execute(
            insert(t.project_library_binding).values(
                project_id=project,
                revision=1,
                confirmed_by=owner,
                confirmed_at=__import__("datetime").datetime.now(__import__("datetime").UTC),
                scopes=[{"path": ".", "stack_id": "react", "versions": {"react": "1.0.0"}}],
            )
        )
    url = f"/api/v1/projects/{project}/library"
    result = client.get(url).json()
    assert result["proposal"]["baseSha"] == "b" * 40
    assert result["proposalDiffers"] is False
    with engine.begin() as conn:
        conn.execute(update(t.repository_binding).where(t.repository_binding.c.id == repo).values(epoch=1))
    assert client.get(url).json()["proposal"] is None


def test_store_rejects_stale_repository_and_old_worker(engine, db, member_project, bind_repository):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Barrier

    from sqlalchemy import select, update

    from aegisflow.db import tables as t
    from aegisflow.library import scan

    project = member_project("race")
    repo = bind_repository(project, remote_sha="c" * 40)
    with engine.connect() as conn:
        old = scan.next_scan(conn, "a" * 64)
        new = scan.next_scan(conn, "b" * 64)
    barrier = Barrier(2, timeout=10)

    def save(target, digest):
        barrier.wait()
        return scan.store(engine, target, digest, {"entries": [], "omitted": 0}, None)

    with ThreadPoolExecutor(max_workers=2) as pool:
        a = pool.submit(save, old, "a" * 64)
        b = pool.submit(save, new, "b" * 64)
        results = (a.result(timeout=15), b.result(timeout=15))
    assert sum(results) == 1
    with engine.connect() as conn:
        winner = conn.execute(select(t.project_library_scan)).one().library_digest
    assert not scan.store(engine, old, "a" * 64, {"entries": [], "omitted": 0}, None)
    assert not scan.store(engine, new, "b" * 64, {"entries": [], "omitted": 0}, None)
    with engine.connect() as conn:
        assert conn.execute(select(t.project_library_scan)).one().library_digest == winner
    with engine.begin() as conn:
        conn.execute(update(t.repository_binding).where(t.repository_binding.c.id == repo).values(epoch=1))
    assert not scan.store(engine, old, "a" * 64, {"entries": [], "omitted": 0}, None)
    with engine.connect() as conn:
        assert conn.execute(select(t.project_library_scan)).one().repository_epoch == 0


def test_failed_clone_retries_after_hour_and_changed_digest(
    engine, db, member_project, bind_repository, tmp_path
):
    from datetime import UTC, datetime, timedelta

    from sqlalchemy import select, update

    from aegisflow.db import tables as t
    from aegisflow.library import scan

    project = member_project("retry")
    bind_repository(project, remote_sha="d" * 40, clone_path=str(tmp_path / "missing"))
    assert scan.scan(engine, "a" * 64, ())
    with engine.connect() as conn:
        assert scan.next_scan(conn, "a" * 64) is None
        assert scan.next_scan(conn, "b" * 64) is not None
        assert scan.next_scan(conn, "a" * 64, now=datetime.now(UTC) + timedelta(hours=2)) is not None
    with engine.begin() as conn:
        conn.execute(update(t.project_library_scan).values(retry_at=datetime.now(UTC) - timedelta(seconds=1)))
    assert scan.scan(engine, "a" * 64, ())
    with engine.connect() as conn:
        assert conn.execute(select(t.project_library_scan)).one().error_code == "scan_failed"


def test_oversized_proposal_records_failure(
    engine, db, member_project, bind_repository, tmp_path, monkeypatch
):
    from sqlalchemy import select

    from aegisflow.db import tables as t
    from aegisflow.library import scan
    from aegisflow.library.scopes import ProposedScope, ScopeProposal

    project = member_project("large")
    bind_repository(project, remote_sha="e" * 40, clone_path=str(tmp_path))
    entries = tuple(
        ProposedScope(path=f"{'x' * 1400}/{n}", stack_id=None, versions={}, unknown={}) for n in range(200)
    )
    monkeypatch.setattr(scan, "propose_scopes", lambda *args: ScopeProposal(entries=entries, omitted=0))
    assert scan.scan(engine, "a" * 64, ())
    with engine.connect() as conn:
        row = conn.execute(select(t.project_library_scan)).one()
        assert row.proposal is None and row.error_code == "scan_failed"


def test_monorepo_commits_secrets_and_clone_recovery(
    engine, db, member_project, bind_repository, tmp_path, client, signed_in, caplog
):
    import json
    import os
    import subprocess
    from datetime import UTC, datetime, timedelta

    from sqlalchemy import select, update

    from aegisflow.db import tables as t
    from aegisflow.library import loader, scan
    from aegisflow.library.lifecycle import prepare
    from tests.k22.library_support import small_library

    root = tmp_path / "work"
    root.mkdir()
    env = dict(os.environ, GIT_CONFIG_NOSYSTEM="1", GIT_CONFIG_GLOBAL="/dev/null")

    def git(*args):
        return (
            subprocess.run(
                ["git", "-c", "core.hooksPath=/dev/null", *args],
                cwd=root,
                env=env,
                check=True,
                capture_output=True,
                timeout=10,
            )
            .stdout.decode()
            .strip()
        )

    git("init", "-q")
    git("config", "user.name", "test")
    git("config", "user.email", "test@example.invalid")
    secret = "sk-" + "live-" + "A" * 40
    for folder, version, next_version in (("one", "18.2.0", "14.1.0"), ("two", "19.0.0", "16.4.6")):
        (root / folder).mkdir()
        (root / folder / "package.json").write_text(
            json.dumps({"dependencies": {"react": version, "next": next_version}})
        )
        (root / folder / "package-lock.json").write_text(
            json.dumps(
                {
                    "lockfileVersion": 3,
                    "packages": {
                        "": {"dependencies": {"react": version, "next": next_version}},
                        "node_modules/react": {"version": version},
                        "node_modules/next": {"version": next_version},
                    },
                }
            )
        )
    (root / "private").mkdir()
    (root / "private" / "package.json").write_text(json.dumps({"secret": secret}))
    git("add", ".")
    git("commit", "-qm", "first")
    first = git("rev-parse", "HEAD")
    bare = tmp_path / "bare.git"
    git("clone", "-q", "--bare", ".", str(bare))
    project = member_project("monorepo")
    repo = bind_repository(project, clone_path=str(bare), remote_sha=first)
    candidate = prepare(small_library(tmp_path / "library", (("a" * 64, None),)))
    from pathlib import Path

    from aegisflow.contracts.library import LibraryStack

    next_stack = LibraryStack.model_validate_json(
        (Path(__file__).resolve().parents[3] / "library/stacks/nextjs/stack.yaml").read_text()
    )
    stacks = (
        *tuple(item.metadata for item in loader.parse(candidate.files, candidate.digest).stacks),
        next_stack,
    )
    assert scan.scan(engine, candidate.digest, stacks)
    with engine.connect() as conn:
        row = conn.execute(select(t.project_library_scan)).one()
        assert {
            x["path"]: x["versions"].get("next") for x in row.proposal["entries"] if x["stack_id"] == "nextjs"
        } == {"one": "14.1.0", "two": "16.4.6"}
        versions = {
            x["path"]: x["versions"].get("react") for x in row.proposal["entries"] if x["stack_id"] == "react"
        }
        assert versions == {"one": "18.2.0", "two": "19.0.0"}
        assert any(
            x["path"] == "private" and x["reason"] == "unreadable_manifest" for x in row.proposal["entries"]
        )
        assert conn.execute(select(t.project_library_binding)).first() is None
        assert secret not in str(row.proposal)
    assert secret not in caplog.text
    assert secret not in client.get(f"/api/v1/projects/{project}/library").text
    git("rm", "-qr", "one", "two", "private")
    (root / "readme.txt").write_text("empty")
    git("add", ".")
    git("commit", "-qm", "second")
    second = git("rev-parse", "HEAD")
    git("push", "-q", str(bare), "HEAD:refs/heads/master")
    with engine.begin() as conn:
        conn.execute(
            update(t.repository_binding).where(t.repository_binding.c.id == repo).values(remote_sha=second)
        )
    assert scan.scan(engine, candidate.digest, stacks)
    with engine.connect() as conn:
        assert conn.execute(select(t.project_library_scan)).one().proposal["entries"] == []
    assert scan.scan(engine, "f" * 64, stacks)
    with engine.begin() as conn:
        conn.execute(
            update(t.repository_binding)
            .where(t.repository_binding.c.id == repo)
            .values(epoch=1, clone_path=str(tmp_path / "gone"))
        )
    assert scan.scan(engine, "f" * 64, stacks)
    with engine.begin() as conn:
        conn.execute(
            update(t.repository_binding).where(t.repository_binding.c.id == repo).values(clone_path=str(bare))
        )
        conn.execute(update(t.project_library_scan).values(retry_at=datetime.now(UTC) - timedelta(seconds=1)))
    assert scan.scan(engine, "f" * 64, stacks)
    with engine.connect() as conn:
        row = conn.execute(select(t.project_library_scan)).one()
        assert row.error_code is None and row.base_sha == second


def test_other_project_cannot_read_proposal(client, signed_in, make_project):
    project = make_project("private")
    assert client.get(f"/api/v1/projects/{project}/library").status_code == 404


def test_archive_between_read_and_store(engine, db, member_project, bind_repository):
    from sqlalchemy import func, update

    from aegisflow.db import tables as t
    from aegisflow.library import scan

    project = member_project("archive")
    repo = bind_repository(project, remote_sha="a" * 40)
    with engine.connect() as conn:
        target = scan.next_scan(conn, "b" * 64)
    with engine.begin() as conn:
        conn.execute(
            update(t.repository_binding)
            .where(t.repository_binding.c.id == repo)
            .values(archived_at=func.now(), status="archived")
        )
    assert not scan.store(engine, target, "b" * 64, {"entries": [], "omitted": 0}, None)


def test_diff_detects_exact_version(client, signed_in, member_project, bind_repository, engine, owner):
    from datetime import UTC, datetime

    from sqlalchemy import insert

    from aegisflow.db import tables as t

    project = member_project("different")
    repo = bind_repository(project, remote_sha="b" * 40)
    with engine.begin() as conn:
        conn.execute(
            insert(t.project_library_scan).values(
                project_id=project,
                repository_id=repo,
                repository_epoch=0,
                base_sha="b" * 40,
                library_digest="a" * 64,
                proposal={
                    "entries": [
                        {
                            "path": ".",
                            "stack_id": "react",
                            "versions": {"react": "19.0.0"},
                            "unknown": {},
                            "reason": None,
                        }
                    ],
                    "omitted": 0,
                },
            )
        )
        conn.execute(
            insert(t.project_library_binding).values(
                project_id=project,
                revision=1,
                confirmed_by=owner,
                confirmed_at=datetime.now(UTC),
                scopes=[{"path": ".", "stack_id": "react", "versions": {"react": "18.0.0"}}],
            )
        )
    assert client.get(f"/api/v1/projects/{project}/library").json()["proposalDiffers"] is True


def test_two_workers_scan_same_bare_repository(
    engine, db, member_project, bind_repository, tmp_path, monkeypatch
):
    import os
    import subprocess
    from concurrent.futures import ThreadPoolExecutor
    from threading import Barrier

    from sqlalchemy import select

    from aegisflow.db import tables as t
    from aegisflow.library import scan

    root = tmp_path / "work"
    root.mkdir()
    env = dict(os.environ, GIT_CONFIG_NOSYSTEM="1", GIT_CONFIG_GLOBAL="/dev/null")

    def git(*args):
        return (
            subprocess.run(
                ["git", "-c", "core.hooksPath=/dev/null", *args],
                cwd=root,
                env=env,
                check=True,
                capture_output=True,
                timeout=10,
            )
            .stdout.decode()
            .strip()
        )

    git("init", "-q")
    git("config", "user.name", "test")
    git("config", "user.email", "test@example.invalid")
    git("commit", "--allow-empty", "-qm", "empty")
    sha = git("rev-parse", "HEAD")
    bare = tmp_path / "bare.git"
    git("clone", "-q", "--bare", ".", str(bare))
    project = member_project("concurrent")
    bind_repository(project, remote_sha=sha, clone_path=str(bare))
    original = scan.propose_scopes
    barrier = Barrier(2, timeout=10)

    def simultaneous(*args):
        barrier.wait()
        return original(*args)

    monkeypatch.setattr(scan, "propose_scopes", simultaneous)
    with ThreadPoolExecutor(max_workers=2) as pool:
        futures = [pool.submit(scan.scan, engine, "a" * 64, ()) for _ in range(2)]
        assert all(f.result(timeout=20) for f in futures)
    with engine.connect() as conn:
        rows = conn.execute(select(t.project_library_scan)).all()
        assert len(rows) == 1 and rows[0].base_sha == sha and rows[0].proposal["entries"] == []


def test_effective_library_uses_installed_snapshot(engine, db, settings, owner, tmp_path):
    from pathlib import Path

    from aegisflow.context import agent_versions
    from aegisflow.contracts.library import LibraryPolicy
    from aegisflow.library import lifecycle, scan
    from tests.k22.library_support import small_library

    root = Path(__file__).resolve().parents[3]
    bundle = agent_versions.installed_bundle(root, settings)
    candidate = lifecycle.prepare(small_library(tmp_path / "library", (("a" * 64, None),)))
    bundle = agent_versions.with_library(
        bundle, candidate.files, LibraryPolicy(library_digest=candidate.digest, stages=())
    )
    with engine.begin() as conn:
        agent_versions.save(conn, bundle, "installed", bundle.version)
        lifecycle.import_release(conn, candidate, owner)
    with engine.connect() as conn:
        library = scan.effective(conn, bundle.version)
        assert library is not None
        digest, stacks = library
        assert digest == candidate.digest
        assert {item.id for item in stacks} == {"react", "typescript"}
        assert scan.effective(conn, None) is None


def test_active_library_change_rejects_inflight_scan(
    engine, db, settings, owner, tmp_path, member_project, bind_repository
):
    from pathlib import Path

    from sqlalchemy import insert

    from aegisflow.context import agent_versions
    from aegisflow.contracts.library import LibraryPolicy
    from aegisflow.db import tables as t
    from aegisflow.library import lifecycle, scan
    from tests.k22.library_support import small_library

    root = Path(__file__).resolve().parents[3]
    first_dir = small_library(tmp_path / "first", (("a" * 64, None),))
    second_dir = small_library(tmp_path / "second", (("b" * 64, None),))
    first, second = lifecycle.prepare(first_dir), lifecycle.prepare(second_dir)
    base = agent_versions.installed_bundle(root, settings)
    one = agent_versions.with_library(
        base, first.files, LibraryPolicy(library_digest=first.digest, stages=())
    )
    two = agent_versions.with_library(
        base, second.files, LibraryPolicy(library_digest=second.digest, stages=())
    )
    project = member_project("switch")
    bind_repository(project, remote_sha="c" * 40)
    with engine.begin() as conn:
        agent_versions.save(conn, one, "installed", one.version)
        agent_versions.save(conn, two, "edited", one.version)
        lifecycle.import_release(conn, first, owner)
        lifecycle.import_release(conn, second, owner)
    with engine.connect() as conn:
        target = scan.next_scan(conn, first.digest)
    with engine.begin() as conn:
        conn.execute(
            insert(t.evaluation_version).values(
                scope="global",
                revision=1,
                subject_version=two.version,
                subject=two.subject.model_dump(mode="json"),
                action="activate",
                profile="test",
                reason="test",
                actor_id=owner,
                command_key="test",
            )
        )
    assert not scan.store(
        engine,
        target,
        first.digest,
        {"entries": [], "omitted": 0},
        None,
        installed_version=one.version,
        check_library=True,
    )
    with engine.connect() as conn:
        library = scan.effective(conn, one.version)
        assert library is not None and library[0] == second.digest
        assert scan.next_scan(conn, second.digest) is not None


def test_failed_repository_does_not_starve_next_project(
    engine, db, member_project, bind_repository, tmp_path
):
    from sqlalchemy import select

    from aegisflow.db import tables as t
    from aegisflow.library import scan

    projects = [member_project("first"), member_project("second")]
    for project in projects:
        bind_repository(project, remote_sha="d" * 40, clone_path=str(tmp_path / "missing"))
    assert scan.scan(engine, "a" * 64, ())
    assert scan.scan(engine, "a" * 64, ())
    with engine.connect() as conn:
        rows = conn.execute(select(t.project_library_scan)).all()
        assert {row.project_id for row in rows} == set(projects)
        assert all(row.error_code == "scan_failed" for row in rows)
        assert scan.next_scan(conn, "a" * 64) is None


def test_store_takes_the_version_lock_before_the_repository(engine, db, member_project, bind_repository):
    from sqlalchemy import event

    from aegisflow.library import scan

    project = member_project("order")
    bind_repository(project, remote_sha="a" * 40)
    with engine.connect() as conn:
        target = scan.next_scan(conn, "b" * 64)
    seen: list[str] = []

    def record(conn, cursor, statement, parameters, context, executemany):
        if "pg_advisory_xact_lock" in statement:
            seen.append("version")
        elif "repository_binding" in statement and "FOR UPDATE" in statement:
            seen.append("repository")

    event.listen(engine, "before_cursor_execute", record)
    try:
        # Digest đang dùng được giữ nguyên để đi hết đường ghi.
        original, scan._digest = scan._digest, lambda conn, version: "b" * 64
        try:
            assert scan.store(
                engine, target, "b" * 64, {"entries": [], "omitted": 0}, None, check_library=True
            )
        finally:
            scan._digest = original
    finally:
        event.remove(engine, "before_cursor_execute", record)
    assert seen == ["version", "repository"]


@pytest.mark.parametrize("change", ["epoch", "archived_at", "remote_sha", "status"])
def test_first_scan_is_dropped_when_the_repository_changed(
    engine, db, member_project, bind_repository, change
):
    """Chưa có hàng quét nào, nên chỉ phép so dòng repository giữ được kết quả cũ ở ngoài."""
    from datetime import UTC, datetime

    from sqlalchemy import select, update

    from aegisflow.db import tables as t
    from aegisflow.library import scan

    project = member_project("changed")
    repo = bind_repository(project, remote_sha="a" * 40)
    with engine.connect() as conn:
        target = scan.next_scan(conn, "b" * 64)
    value = {
        "epoch": 1,
        "archived_at": datetime.now(UTC),
        "remote_sha": "c" * 40,
        "status": "registered",
    }[change]
    with engine.begin() as conn:
        conn.execute(
            update(t.repository_binding).where(t.repository_binding.c.id == repo).values({change: value})
        )
    assert not scan.store(engine, target, "b" * 64, {"entries": [], "omitted": 0}, None)
    with engine.connect() as conn:
        assert conn.execute(select(t.project_library_scan)).first() is None


def test_folder_name_with_a_secret_is_not_stored(
    engine, db, member_project, bind_repository, tmp_path, monkeypatch
):
    from sqlalchemy import select

    from aegisflow.db import tables as t
    from aegisflow.library import scan
    from aegisflow.library.scopes import ProposedScope, ScopeProposal

    secret = "sk-" + "live-" + "A" * 40
    project = member_project("secret folder")
    bind_repository(project, remote_sha="e" * 40, clone_path=str(tmp_path))
    entry = ProposedScope(path=f"apps/{secret}", stack_id=None, versions={}, unknown={})
    monkeypatch.setattr(scan, "propose_scopes", lambda *args: ScopeProposal(entries=(entry,), omitted=0))
    assert scan.scan(engine, "a" * 64, ())
    with engine.connect() as conn:
        row = conn.execute(select(t.project_library_scan)).one()
        assert row.proposal is None and row.error_code == "scan_failed"
