import hashlib
import os
import signal
import stat
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from pathlib import Path

import pytest
from sqlalchemy import insert, select, text

from aegisflow.api.artifacts import (
    ArtifactScope,
    insert_prepared,
    load_system_record,
    prepare,
    publish,
)
from aegisflow.api.blobs import BLOB_LIFECYCLE_LOCK_KEY, BlobStore, collect_orphans
from aegisflow.api.secret_filter import find_secrets
from aegisflow.contracts.artifacts import MAX_ARTIFACT_BYTES, ArtifactError, SystemRef, verify_system_ref
from aegisflow.db import tables


@pytest.fixture
def deadline():
    def expired(*_):
        raise AssertionError("Thao tác vượt quá thời hạn")

    previous = signal.signal(signal.SIGALRM, expired)
    signal.setitimer(signal.ITIMER_REAL, 4)
    yield
    signal.setitimer(signal.ITIMER_REAL, 0)
    signal.signal(signal.SIGALRM, previous)


@pytest.fixture
def store(tmp_path):
    return BlobStore(tmp_path / "data")


@pytest.fixture
def scope(engine, make_project, seed_gate, tmp_path):
    project = make_project("Blob")
    gate = seed_gate(project)
    with engine.connect() as conn:
        row = conn.execute(select(tables.artifact).where(tables.artifact.c.project_id == project)).one()
    output = tmp_path / "output"
    output.mkdir()
    return ArtifactScope(
        output_dir=output,
        project_id=project,
        request_id=gate.request_id,
        stage_run_id=row.stage_run_id,
        attempt_id=row.attempt_id,
        task_id=None,
        kind="diff",
        base_sha="a" * 40,
        head_sha=None,
        snapshot_id="snapshot",
    )


def source(scope, data=b"safe change"):
    path = scope.output_dir / "result"
    path.write_bytes(data)
    return Path("result")


def blob_path(store, digest):
    return store.root / "sha256" / digest[:2] / digest


def test_blob_store_immutable_and_verified(store, monkeypatch):
    data = b"immutable bytes"
    digest = store.write(data)
    path = blob_path(store, digest)
    assert digest == hashlib.sha256(data).hexdigest()
    assert stat.S_IMODE(path.stat().st_mode) == 0o440
    assert stat.S_IMODE(path.parent.stat().st_mode) == 0o2750
    assert stat.S_IMODE(path.parent.parent.stat().st_mode) == 0o2750
    before = path.stat()
    with store.open(digest) as handle:
        assert handle.read() == data
    assert store.verify(digest)
    assert store.write(data) == digest
    assert path.stat().st_mtime_ns > before.st_mtime_ns
    assert path.stat().st_ino == before.st_ino
    path.chmod(0o640)
    path.write_bytes(b"corrupt")
    assert not store.verify(digest)
    with pytest.raises(ArtifactError, match="artifact_corrupt"):
        store.write(data)


@pytest.mark.parametrize("digest", ["A" * 64, "a" * 63, "a" * 65, "../bad", "a" * 63 + "\n"])
def test_blob_digest_arguments_are_strict(store, digest):
    for method in (store.open, store.verify):
        with pytest.raises(ArtifactError, match="invalid_blob_digest"):
            method(digest)


def test_blob_write_fsyncs_before_and_after_rename(store, monkeypatch):
    calls = []
    fsync, replace = os.fsync, os.replace

    def sync(fd):
        calls.append("directory" if stat.S_ISDIR(os.fstat(fd).st_mode) else "file")
        fsync(fd)

    def rename(*args, **kwargs):
        calls.append("rename")
        return replace(*args, **kwargs)

    monkeypatch.setattr(os, "fsync", sync)
    monkeypatch.setattr(os, "replace", rename)
    store.write(b"durable")
    assert calls[-3:] == ["file", "rename", "directory"]


def test_crash_between_blob_and_commit_leaves_no_reference(engine, scope, store):
    path = source(scope)
    with engine.connect() as conn:
        ref = publish(conn, store, scope, path, "worker")
        assert conn.scalar(select(tables.artifact.c.id).where(tables.artifact.c.id == ref.id)) == ref.id
        conn.rollback()
    with engine.connect() as conn:
        assert conn.scalar(select(tables.artifact.c.id).where(tables.artifact.c.id == ref.id)) is None
    assert store.verify(ref.sha256)


@pytest.mark.parametrize(
    "kind",
    [
        "symlink",
        "symlinked_parent",
        "symlinked_output",
        "fifo",
        "directory",
        "hardlink_outside",
        "dotdot",
        "absolute",
    ],
)
def test_only_regular_files_inside_the_output_are_read(engine, scope, store, tmp_path, kind, deadline):
    outside = tmp_path / "outside"
    outside.write_bytes(b"safe")
    target = scope.output_dir / "result"
    path = Path("result")
    if kind == "symlink":
        target.symlink_to(outside)
    elif kind == "symlinked_parent":
        target.symlink_to(tmp_path, target_is_directory=True)
        path = Path("result/outside")
    elif kind == "symlinked_output":
        linked = tmp_path / "linked"
        linked.symlink_to(scope.output_dir, target_is_directory=True)
        scope = scope.model_copy(update={"output_dir": linked})
        target.write_bytes(b"safe")
    elif kind == "fifo":
        os.mkfifo(target)
    elif kind == "directory":
        target.mkdir()
    elif kind == "hardlink_outside":
        os.link(outside, target)
    elif kind == "dotdot":
        path = Path("../outside")
    else:
        path = outside
    with engine.begin() as conn, pytest.raises(ArtifactError, match="artifact_source_invalid"):
        publish(conn, store, scope, path, "worker")


def test_oversized_file_is_refused_without_reading_it_all(engine, scope, store, monkeypatch):
    path = source(scope, b"x" * (MAX_ARTIFACT_BYTES * 2))
    original = os.read
    total = 0

    def read(fd, size):
        nonlocal total
        data = original(fd, size)
        total += len(data)
        return data

    monkeypatch.setattr(os, "read", read)
    with engine.begin() as conn, pytest.raises(ArtifactError, match="artifact_too_large"):
        publish(conn, store, scope, path, "worker")
    assert total <= MAX_ARTIFACT_BYTES + 1


@pytest.mark.parametrize("replace", [True, False])
def test_file_replaced_during_read_is_refused(engine, scope, store, monkeypatch, replace):
    path = source(scope)
    original = os.read
    changed = False

    def read(fd, size):
        nonlocal changed
        data = original(fd, size)
        if not changed:
            changed = True
            replacement = scope.output_dir / "replacement"
            replacement.write_bytes(b"new bytes")
            if replace:
                replacement.replace(scope.output_dir / path)
            else:
                (scope.output_dir / path).write_bytes(b"changed size")
        return data

    monkeypatch.setattr(os, "read", read)
    with engine.begin() as conn, pytest.raises(ArtifactError, match="artifact_source_changed"):
        publish(conn, store, scope, path, "worker")


def test_suspected_secret_is_quarantined_and_reported_by_rule_only(engine, scope, store):
    data = b"password=" + b"v" * 20
    path = source(scope, data)
    with engine.begin() as conn:
        before = conn.scalar(select(text("count(*)")).select_from(tables.artifact))
        with pytest.raises(ArtifactError) as error:
            publish(conn, store, scope, path, "worker")
        assert error.value.code == "artifact_secret_suspected"
        safe_message = str(error.value) == "artifact_secret_suspected: assignment"
        assert safe_message
        assert conn.scalar(select(text("count(*)")).select_from(tables.artifact)) == before
    quarantine = store.root / "quarantine"
    assert stat.S_IMODE(quarantine.stat().st_mode) == 0o700
    files = tuple(quarantine.iterdir())
    assert len(files) == 1
    assert stat.S_IMODE(files[0].stat().st_mode) == 0o600
    same_bytes = files[0].read_bytes() == data
    assert same_bytes
    assert not tuple((store.root / "sha256").glob("*/*"))


@pytest.mark.parametrize(
    ("rule", "parts"),
    [
        ("pem_private_key", (b"-----BEGIN ", b"RSA PRIVATE KEY-----")),
        ("aws", (b"AK", b"IA", b"A" * 16)),
        ("github", (b"gh", b"p_", b"a" * 36)),
        ("anthropic", (b"sk-", b"ant-", b"a" * 40)),
        ("openai", (b"sk-", b"proj-", b"a" * 48)),
        ("slack", (b"xo", b"xb-", b"1234567890-" * 2, b"a" * 24)),
        ("jwt", (b"eyJ", b"h" * 20, b".eyJ", b"p" * 20, b".", b"s" * 30)),
        ("assignment", (b"api_key = '", b"a" * 16, b"'")),
    ],
)
def test_secret_rules_return_only_names(rule, parts):
    assert find_secrets(b"".join(parts)) == (rule,)


@pytest.mark.parametrize("unit", [b"token" + b" " * 2000, b"eyJ", b"password" + b" " * 100])
def test_secret_scanner_is_bounded_on_hostile_five_mib(unit, deadline):
    hostile = unit * (MAX_ARTIFACT_BYTES // len(unit) + 1)
    started = time.monotonic()
    assert find_secrets(hostile[:MAX_ARTIFACT_BYTES]) == ()
    assert time.monotonic() - started < 2
    assert find_secrets(b"token=short\nordinary documentation") == ()


@pytest.mark.parametrize("kind", ["approval", "merge_receipt", "unknown"])
def test_approval_and_merge_receipt_files_are_refused(engine, scope, store, kind):
    path = source(scope)
    with engine.begin() as conn, pytest.raises(ArtifactError, match="artifact_kind_forbidden"):
        publish(conn, store, scope.model_copy(update={"kind": kind}), path, "worker")


def test_schema_content_and_blob_content(engine, scope, store):
    for kind, data, expected in (
        ("lessons", b'{"lessons":[],"proposals":[]}', {"lessons": [], "proposals": []}),
        ("diff", b"plain", None),
    ):
        path = source(scope, data)
        with engine.begin() as conn:
            ref = publish(conn, store, scope.model_copy(update={"kind": kind}), path, "worker")
            row = conn.execute(select(tables.artifact).where(tables.artifact.c.id == ref.id)).one()
            assert row.content == expected
            assert row.blob_sha256 == hashlib.sha256(data).hexdigest() == ref.sha256
            assert row.size_bytes == len(data)
    with engine.begin() as conn, pytest.raises(ArtifactError, match="invalid_artifact"):
        publish(conn, store, scope.model_copy(update={"kind": "lessons"}), source(scope, b"{}"), "worker")


def test_orphans_younger_than_a_day_survive_collection(engine, store):
    young, old = store.write(b"young"), store.write(b"old")
    os.utime(blob_path(store, old), (1, 1))
    temporary = blob_path(store, old).parent / ".tmp-leftover"
    temporary.write_bytes(b"unfinished")
    os.utime(temporary, (1, 1))
    with engine.begin() as conn:
        assert collect_orphans(conn, store) == (old,)
    assert store.verify(young)
    assert not temporary.exists()


@pytest.mark.parametrize("commit", [True, False])
def test_collection_does_not_delete_a_blob_being_published(engine, scope, store, commit):
    path = source(scope)
    digest = store.write((scope.output_dir / path).read_bytes())
    os.utime(blob_path(store, digest), (1, 1))
    started = threading.Event()

    def collect():
        with engine.begin() as other:
            other.execute(text("SET LOCAL lock_timeout = '5s'"))
            pid = other.scalar(text("SELECT pg_backend_pid()"))
            started.set()
            return pid, collect_orphans(other, store)

    with ThreadPoolExecutor(max_workers=1) as pool, engine.connect() as conn:
        ref = publish(conn, store, scope, path, "worker")
        future = pool.submit(collect)
        assert started.wait(2)
        assert future.result(timeout=2)[1] is None
        conn.commit() if commit else conn.rollback()
    assert store.verify(ref.sha256)
    with engine.begin() as conn:
        assert collect_orphans(conn, store, older_than=timedelta(0)) == (() if commit else (digest,))


def test_system_record_requires_matching_producer_and_project(engine, scope):
    ref = SystemRef(
        kind="approval",
        record_id="record",
        project_id=scope.project_id,
        request_id=scope.request_id,
        stage_run_id=scope.stage_run_id,
        revision=1,
        digest="b" * 64,
    )
    payload = dict(
        ref.model_dump(mode="json"),
        producer="api",
        actor_id="owner",
        authorized_actor_id="owner",
        gate_run_id=scope.stage_run_id,
        active=True,
    )
    with engine.begin() as conn:
        conn.execute(
            insert(tables.system_record).values(
                project_id=scope.project_id,
                id="record",
                request_id=scope.request_id,
                kind="approval",
                producer="api",
                payload=payload,
            )
        )
        record = load_system_record(conn, ref)
        verify_system_ref(ref, record, producer="api")
        with pytest.raises(ArtifactError):
            verify_system_ref(ref, record, producer="worker")
        assert load_system_record(conn, ref.model_copy(update={"project_id": "other"})) is None


@pytest.mark.parametrize("value", [b'"' + b"word " * 4 + b'"', b'"' + b"a" * 16 + b'"'])
def test_secret_assignment_in_json_and_quoted_values(value):
    assert find_secrets(b'{"password": ' + value + b"}") == ("assignment",)


def test_invalid_producer_is_refused(engine, scope, store):
    with engine.begin() as conn, pytest.raises(ArtifactError, match="artifact_producer_forbidden"):
        publish(conn, store, scope, source(scope), "api")  # type: ignore[arg-type]


def test_invalid_database_reference_has_metadata_only_error(engine, scope, store):
    with engine.connect() as conn:
        with pytest.raises(ArtifactError, match="artifact_reference_invalid"):
            publish(conn, store, scope.model_copy(update={"project_id": "missing"}), source(scope), "worker")
        conn.rollback()


def test_publish_prepares_before_lock_and_inserts_row_afterward(engine, scope, store, monkeypatch):
    original = store.write
    with engine.begin() as conn:
        before = conn.scalar(select(text("count(*)")).select_from(tables.artifact))

        def write(data):
            with engine.begin() as observer:
                assert observer.scalar(
                    text("SELECT pg_try_advisory_xact_lock(:key)"), {"key": BLOB_LIFECYCLE_LOCK_KEY}
                )
            assert conn.scalar(select(text("count(*)")).select_from(tables.artifact)) == before
            return original(data)

        monkeypatch.setattr(store, "write", write)
        publish(conn, store, scope, source(scope), "worker")


@pytest.mark.parametrize("name", ["DB_PASSWORD", "GITHUB_TOKEN", "access_token", "client_secret"])
def test_secret_assignment_matches_prefixed_names(name):
    assert find_secrets(f"{name}={'v' * 20}".encode()) == ("assignment",)


@pytest.mark.parametrize(
    "words", ["task-implementation-details-for-review", "risk-assessment-and-mitigation-plan"]
)
def test_ordinary_hyphenated_words_are_not_keys(words):
    assert find_secrets(words.encode()) == ()


def test_publish_proceeds_during_backup_and_retention(engine, scope, store):
    from aegisflow.api.blobs import lock_blobs

    path = source(scope)
    collected, release = threading.Event(), threading.Event()
    with engine.begin() as backup, ThreadPoolExecutor(max_workers=2) as pool:
        lock_blobs(backup, shared=True)

        def retention():
            with engine.begin() as conn:
                result = collect_orphans(conn, store)
                collected.set()
                assert release.wait(5)
                return result

        def do_publish():
            with engine.begin() as conn:
                return publish(conn, store, scope, path, "worker")

        future = pool.submit(retention)
        try:
            assert collected.wait(2)
            ref = pool.submit(do_publish).result(timeout=2)
            assert store.verify(ref.sha256)
        finally:
            release.set()
        assert future.result(timeout=2) is None


def test_collect_orphans_between_prepare_and_insert(engine, scope, store):
    path = source(scope)
    digest = store.write((scope.output_dir / path).read_bytes())
    os.utime(blob_path(store, digest), (1, 1))
    prepared = prepare(store, scope, path, "worker")
    assert prepared.ref.sha256 == digest
    with engine.begin() as conn:
        assert collect_orphans(conn, store) == ()
    with engine.begin() as conn:
        ref = insert_prepared(conn, prepared)
        assert ref.id == prepared.ref.id
    with engine.begin() as conn:
        assert collect_orphans(conn, store, older_than=timedelta(0)) == ()
        assert conn.scalar(select(tables.artifact.c.id).where(tables.artifact.c.id == ref.id)) == ref.id
    assert store.verify(digest)


def test_collector_preserves_old_baseline(engine, make_project, make_request, tmp_path):
    from aegisflow.design.baselines import insert_baseline
    from tests.design.test_baselines import prepared

    project = make_project("baseline-gc")
    request = make_request(project)
    store = BlobStore(tmp_path)
    item = prepared(store)
    orphan = store.write(b"orphan-baseline-test")
    with engine.begin() as conn:
        insert_baseline(conn, item, project_id=project, request_id=request)
    for digest in (item.images[0].sha256, orphan):
        os.utime(store._path(digest), (1, 1))
    with engine.begin() as conn:
        assert collect_orphans(conn, store) == (orphan,)
    assert store.verify(item.images[0].sha256)
    assert not store._path(orphan).exists()
