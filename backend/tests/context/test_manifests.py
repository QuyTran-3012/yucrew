import hashlib
import json
import os
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier
from time import time

import pytest
from alembic import command
from psycopg import DatabaseError
from pydantic import ValidationError
from sqlalchemy import delete, func, insert, select, text, update
from sqlalchemy.exc import DBAPIError, IntegrityError

from aegisflow.api.blobs import BlobStore, collect_orphans
from aegisflow.context.manifests import (
    ManifestMetadata,
    ManifestPart,
    ManifestRecord,
    load_manifest,
    record_outputs,
    save_manifest,
)
from aegisflow.db import tables as t
from aegisflow.db.migrate import alembic_config, migrate
from aegisflow.orchestration.claim import Lease, claim
from aegisflow.orchestration.commit import LeaseLost
from aegisflow.orchestration.policy import EnginePolicy
from tests.orchestration.conftest import *  # noqa: F403


@pytest.fixture
def case(db, run_seed):
    p, _, run = run_seed()
    lease = claim(db, p, run, "manifest-test", policy=EnginePolicy(lease_ttl_s=300))
    assert isinstance(lease, Lease)
    stage = db.scalar(select(t.stage_run.c.stage_id).where(t.stage_run.c.id == run))
    record = ManifestRecord(
        stage_id=stage,
        policy_epoch=None,
        status="compiled",
        reason=None,
        base_sha="a" * 40,
        config_digest="b" * 64,
        manifest_digest="c" * 64,
        pack_sha256="d" * 64,
        prompt_digest="e" * 64,
        estimated_tokens=10,
        window_tokens=100,
        manifest=ManifestMetadata(stage_id=stage, digest="c" * 64),
        parts=(ManifestPart(name="frame", kind="frame", required=True, tokens=9, sha256="1" * 64),),
        dropped=("pack/listing",),
    )
    db.commit()
    return lease, record


def test_save_load_replay_conflict_and_project_scope(db, case):
    lease, record = case
    assert load_manifest(db, lease.project_id, lease.attempt_id) is None
    save_manifest(db, lease, record)
    save_manifest(db, lease, record)
    assert load_manifest(db, lease.project_id, lease.attempt_id) == record
    assert load_manifest(db, "missing", lease.attempt_id) is None
    with pytest.raises(ValueError, match="^manifest_conflict$"):
        save_manifest(db, lease, record.model_copy(update={"estimated_tokens": 11}))
    assert db.scalar(select(func.count()).select_from(t.context_manifest)) == 1


def test_stale_generation_cannot_save(db, case):
    lease, record = case
    with pytest.raises(LeaseLost):
        save_manifest(db, lease.model_copy(update={"generation": lease.generation + 1}), record)
    assert load_manifest(db, lease.project_id, lease.attempt_id) is None


def test_two_threads_save_same_attempt(engine, db, case):
    lease, record = case
    barrier = Barrier(2, timeout=10)

    def save():
        with engine.begin() as conn:
            conn.execute(text("SET LOCAL lock_timeout = '10s'"))
            barrier.wait()
            save_manifest(conn, lease, record)

    with ThreadPoolExecutor(max_workers=2) as pool:
        futures = [pool.submit(save) for _ in range(2)]
        for future in futures:
            future.result(timeout=20)
    assert load_manifest(db, lease.project_id, lease.attempt_id) == record
    assert db.scalar(select(func.count()).select_from(t.context_manifest)) == 1


@pytest.mark.parametrize("table", ["context_manifest", "tool_output"])
@pytest.mark.parametrize("operation", ["update", "delete"])
def test_rows_are_insert_only(db, case, table, operation):
    lease, record = case
    save_manifest(db, lease, record)
    record_outputs(db, lease.project_id, lease.attempt_id, [("f" * 64, 3)])
    target = getattr(t, table)
    statement = (
        delete(target) if operation == "delete" else update(target).values(project_id=lease.project_id)
    )
    with pytest.raises(DBAPIError) as caught:
        with db.begin_nested():
            db.execute(statement)
    assert isinstance(caught.value.orig, DatabaseError)
    assert caught.value.orig.sqlstate == "55000"


@pytest.mark.parametrize("table", ["context_manifest", "tool_output"])
def test_foreign_attempt_is_refused(db, case, make_project, table):
    lease, record = case
    other = make_project("other")
    if table == "tool_output":
        with pytest.raises(IntegrityError):
            with db.begin_nested():
                record_outputs(db, other, lease.attempt_id, [("f" * 64, 1)])
    else:
        values = record.model_dump(mode="json") | dict(
            project_id=other,
            attempt_id=lease.attempt_id,
            request_id=lease.request_id,
            stage_run_id=lease.run_id,
        )
        with pytest.raises(IntegrityError):
            with db.begin_nested():
                db.execute(insert(t.context_manifest).values(**values))


@pytest.mark.parametrize("column", ["manifest", "parts", "dropped"])
def test_json_size_limit(db, case, column):
    lease, record = case
    values = record.model_dump(mode="json") | dict(
        project_id=lease.project_id,
        attempt_id=lease.attempt_id,
        request_id=lease.request_id,
        stage_run_id=lease.run_id,
    )
    values[column] = ["x" * 1048576]
    with pytest.raises(IntegrityError) as caught:
        with db.begin_nested():
            db.execute(insert(t.context_manifest).values(**values))
    assert isinstance(caught.value.orig, DatabaseError)
    assert caught.value.orig.sqlstate == "23514"


@pytest.mark.parametrize(
    "changes", [dict(status="blocked"), dict(reason="blocked"), dict(prompt_digest=None)]
)
def test_status_invariants(db, case, changes):
    lease, record = case
    values = (
        record.model_dump(mode="json")
        | dict(
            project_id=lease.project_id,
            attempt_id=lease.attempt_id,
            request_id=lease.request_id,
            stage_run_id=lease.run_id,
        )
        | changes
    )
    with pytest.raises(IntegrityError):
        with db.begin_nested():
            db.execute(insert(t.context_manifest).values(**values))
    with pytest.raises(ValidationError):
        ManifestRecord.model_validate(record.model_dump() | changes)


def test_blocked_without_account(db, case):
    lease, record = case
    blocked = ManifestRecord.model_validate(
        record.model_dump()
        | dict(status="blocked", reason="rule_conflict", prompt_digest=None, policy_epoch=None)
        | dict(
            manifest=record.manifest.model_copy(update={"blocked_items": ("AGENTS.md:3", "src/AGENTS.md:9")})
        )
    )
    save_manifest(db, lease, blocked)
    assert load_manifest(db, lease.project_id, lease.attempt_id) == blocked


def test_outputs_idempotent_and_retention(engine, db, case, tmp_path):
    from datetime import UTC, datetime

    from aegisflow.admin.retention import run_retention
    from aegisflow.settings import Settings

    lease, _ = case
    store = BlobStore(tmp_path / "store")
    kept, orphan, young = (store.write(value) for value in (b"kept", b"orphan", b"young"))
    for digest in (kept, orphan):
        old = time() - 172800
        os.utime(store._path(digest), (old, old))
    record_outputs(db, lease.project_id, lease.attempt_id, [(kept, 4), (kept, 4)])
    record_outputs(db, lease.project_id, lease.attempt_id, [(kept, 4)])
    db.commit()
    settings = Settings(database_url=engine.url.render_as_string(hide_password=False), data_dir=store.root)
    result = run_retention(engine, settings, now=datetime.now(UTC))
    assert result["blobs"] == 1
    assert store.verify(kept) and store.verify(young)
    assert not store._path(orphan).exists()
    assert db.scalar(select(func.count()).select_from(t.tool_output)) == 1
    assert collect_orphans(db, store) == ()


def test_upgrade_with_data_and_downgrade(db, case):
    lease, record = case
    save_manifest(db, lease, record)
    with db.begin_nested():
        command.downgrade(alembic_config(db), "0004_runtime")
        assert db.scalar(select(t.attempt.c.id)) == lease.attempt_id
        migrate(db)
        assert load_manifest(db, lease.project_id, lease.attempt_id) is None
        save_manifest(db, lease, record)
        assert load_manifest(db, lease.project_id, lease.attempt_id) == record


def test_text_sources_do_not_enter_row(db, case):
    from aegisflow.context.config import Script
    from aegisflow.context.resolver import resolve
    from aegisflow.context.skills import RepoSkill, SelectedSkill
    from aegisflow.context.sources import SourceItem
    from tests.context.test_resolver import _config_and_registry, _pack, _sources

    lease, record = case
    marker = "private-source-" + os.urandom(8).hex()
    registry, config = _config_and_registry()
    config = config.model_copy(update={"prompts": {key: marker for key in config.prompts}})
    source = SourceItem(
        path="AGENTS.md",
        start=1,
        end=1,
        sha256=hashlib.sha256(marker.encode()).hexdigest(),
        text=marker,
        required=True,
        reason="root",
    )
    manifest = resolve(
        record.stage_id,
        registry,
        config,
        _pack(),
        _sources(source),
        None,
        request_tags=frozenset(),
        repo_skills=(RepoSkill(id="test", sha256="f" * 64, summary=marker),),
        certified=frozenset((cli, mode) for cli in ("claude", "codex") for mode in ("read", "edit")),
    )
    manifest = manifest.model_copy(
        update={
            "skills": (
                SelectedSkill(id="test", source="repo", sha256="f" * 64, summary=marker, reason="selected"),
            ),
            "scripts": (Script(id="test", argv=(marker,), sha256="f" * 64, args={}, profile="test"),),
        }
    )
    marked = source.text == marker and manifest.skills[0].summary == marker
    assert marked
    marked_prompts = all(value == marker for value in config.prompts.values())
    assert marked_prompts
    safe = ManifestMetadata.from_stage(manifest)
    assert safe.model_dump()["scripts"][0]["sha256"] == manifest.scripts[0].sha256
    assert safe.model_dump()["role"] == manifest.role
    assert all(
        safe.model_dump()[name] == getattr(manifest, name) for name in ("commands", "network", "write")
    )
    save_manifest(db, lease, record.model_copy(update={"manifest": safe, "manifest_digest": manifest.digest}))
    row = dict(db.execute(select(t.context_manifest)).mappings().one())
    clean = marker not in json.dumps(row, default=str)
    assert clean


def test_backup_restore_context_round_trip(engine, db, case, settings, tmp_path):
    from aegisflow.admin.backup import create_backup, verify_backup
    from aegisflow.admin.restore import restore

    lease, record = case
    store = BlobStore(settings.data_dir)
    digest = store.write(b"raw-output")
    save_manifest(db, lease, record)
    record_outputs(db, lease.project_id, lease.attempt_id, [(digest, 10)])
    db.commit()
    bundle = create_backup(settings, tmp_path / "backups")
    assert verify_backup(bundle).ok
    with engine.begin() as conn:
        conn.execute(text("DROP SCHEMA public CASCADE"))
        conn.execute(text("CREATE SCHEMA public"))
    restored_dir = tmp_path / "restored"
    restore(bundle, settings.database_url, restored_dir)
    assert load_manifest(db, lease.project_id, lease.attempt_id) == record
    assert db.execute(select(t.tool_output.c.sha256, t.tool_output.c.size_bytes)).one() == (digest, 10)
    assert BlobStore(restored_dir).verify(digest)


@pytest.mark.parametrize("damage", ["missing", "changed"])
def test_restore_refuses_damaged_tool_blob(engine, db, case, settings, tmp_path, damage):
    from aegisflow.admin.backup import create_backup, verify_backup
    from aegisflow.admin.restore import RestoreError, restore

    lease, record = case
    digest = BlobStore(settings.data_dir).write(b"raw-output")
    save_manifest(db, lease, record)
    record_outputs(db, lease.project_id, lease.attempt_id, [(digest, 10)])
    db.commit()
    bundle = create_backup(settings, tmp_path / "backups")
    path = BlobStore(bundle / "blobs")._path(digest)
    assert path.is_file()
    if damage == "missing":
        path.unlink()
    else:
        path.chmod(0o600)
        path.write_bytes(b"changed")
    report = verify_backup(bundle)
    assert not report.ok
    assert (report.missing if damage == "missing" else report.corrupt) == (lease.attempt_id,)
    with pytest.raises(RestoreError, match="restore verification failed"):
        restore(bundle, settings.database_url, tmp_path / "restored")


def test_outputs_two_attempts_use_sorted_inserts(engine, db, case, run_seed):
    from sqlalchemy import event

    first, _ = case
    p, _, run = run_seed()
    second = claim(db, p, run, "outputs-test", policy=EnginePolicy(lease_ttl_s=300))
    assert isinstance(second, Lease)
    db.commit()
    barrier = Barrier(2, timeout=10)
    observed = {first.attempt_id: [], second.attempt_id: []}

    def capture(conn, cursor, statement, parameters, context, executemany):
        if statement.startswith("INSERT INTO tool_output"):
            observed[parameters["attempt_id"]].append(parameters["sha256"])

    def write(lease, items):
        with engine.begin() as conn:
            conn.execute(text("SET LOCAL lock_timeout = '10s'"))
            barrier.wait()
            record_outputs(conn, lease.project_id, lease.attempt_id, items)

    event.listen(engine, "before_cursor_execute", capture)
    try:
        with ThreadPoolExecutor(max_workers=2) as pool:
            futures = [
                pool.submit(write, lease, items)
                for lease, items in (
                    (first, [("f" * 64, 2), ("a" * 64, 1)]),
                    (second, [("a" * 64, 1), ("f" * 64, 2)]),
                )
            ]
            for future in futures:
                future.result(timeout=20)
    finally:
        event.remove(engine, "before_cursor_execute", capture)
    assert all(items == ["a" * 64, "f" * 64] for items in observed.values())
    assert db.scalar(select(func.count()).select_from(t.tool_output)) == 4


def test_models_match_context_migration(db, case):
    from alembic.autogenerate import compare_metadata
    from alembic.runtime.migration import MigrationContext

    context = MigrationContext.configure(
        db,
        opts={
            "compare_type": True,
            "compare_server_default": True,
            "include_name": lambda name, type_, parent: (
                type_ != "table" or not name.startswith("procrastinate_")
            ),
        },
    )
    assert compare_metadata(context, t.metadata) == []


def test_manifest_records_selected_repository_folder():
    from aegisflow.context.resolver import StageManifest
    from aegisflow.context.skills import SelectedSkill

    skill = SelectedSkill(
        id="example",
        source="repository",
        sha256="a" * 64,
        summary="Example",
        reason="applies",
        folder="apps/web",
    )
    manifest = StageManifest.model_construct(
        stage_id="x",
        digest="a" * 64,
        kind="llm",
        role="x",
        model_tier=None,
        profile=None,
        cli=None,
        tools=(),
        commands=None,
        network=None,
        write=None,
        rules=(),
        skills=(skill,),
        skipped=(),
        scripts=(),
        missing_skills=(),
    )
    safe = ManifestMetadata.from_stage(manifest)
    assert safe.skills[0].source == "repository:apps/web/.claude/skills/example/"
