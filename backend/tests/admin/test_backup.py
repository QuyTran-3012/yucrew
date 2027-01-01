import hashlib
import json
import os
import stat
from pathlib import Path

import pytest
from sqlalchemy import create_engine, func, insert, select, text, update
from sqlalchemy.exc import DBAPIError

from aegisflow.admin.backup import BackupError, create_backup, list_backups, product_version, verify_backup
from aegisflow.admin.restore import RestoreError, restore
from aegisflow.api.blobs import BlobStore
from aegisflow.db import tables
from aegisflow.testing.seed import seed
from tests.context.test_agent_versions import product as product


def _rewrite_manifest(bundle, **changes):
    path = bundle / "manifest.json"
    manifest = json.loads(path.read_text())
    manifest.update(changes)
    fields = {key: value for key, value in manifest.items() if key != "digest"}
    manifest["digest"] = hashlib.sha256(
        json.dumps(fields, sort_keys=True, separators=(",", ":"), ensure_ascii=True).encode()
    ).hexdigest()
    path.write_text(json.dumps(manifest))


def _blob(bundle, digest):
    return bundle / "blobs" / "sha256" / digest[:2] / digest


def test_restore_into_empty_database_matches_every_digest(
    engine, db, owner, signed_in, settings, restore_url, tmp_path
):
    snapshots = json.loads((Path(__file__).parents[1] / "fixtures" / "studio-seed.json").read_text())
    with engine.begin() as conn:
        seed(conn, BlobStore(settings.data_dir), snapshots, member_of=set(), actor_id=owner)
    bundle = create_backup(settings, tmp_path / "backups")
    data_dir = tmp_path / "restored"
    restore(bundle, restore_url, data_dir)
    restored = create_engine(restore_url)
    try:
        with restored.begin() as write_conn:
            write_conn.execute(insert(tables.audit_log).values(action="test.write", detail={}))
        with engine.connect() as source, restored.connect() as dest:
            names = set(source.scalars(text("SELECT tablename FROM pg_tables WHERE schemaname = 'public'")))
            queue_tables = {
                "procrastinate_jobs",
                "procrastinate_workers",
                "procrastinate_events",
                "procrastinate_periodic_defers",
            }
            assert names == set(tables.metadata.tables) | {"alembic_version"} | queue_tables
            for name in queue_tables:
                assert source.scalar(text(f'SELECT count(*) FROM "{name}"')) == dest.scalar(
                    text(f'SELECT count(*) FROM "{name}"')
                )
            assert (
                set(dest.scalars(text("SELECT tablename FROM pg_tables WHERE schemaname = 'public'")))
                == names
            )
            assert source.scalar(text("SELECT count(*) FROM alembic_version")) == dest.scalar(
                text("SELECT count(*) FROM alembic_version")
            )
            for table in tables.metadata.sorted_tables:
                before = source.scalar(select(func.count()).select_from(table))
                after = dest.scalar(select(func.count()).select_from(table))
                if table is tables.audit_log:
                    assert after == before + 2
                elif table is tables.service_state:
                    assert after == max(before, 1)
                else:
                    assert after == before, table.name
            assert (
                dest.scalar(
                    select(func.count())
                    .select_from(tables.audit_log)
                    .where(tables.audit_log.c.action == "backup.restore")
                )
                == 1
            )
            assert dest.scalar(select(tables.service_state.c.paused)) is True
            assert (
                dest.scalar(
                    select(func.count())
                    .select_from(tables.session)
                    .where(tables.session.c.revoked_at.is_(None))
                )
                == 0
            )
            assert dest.execute(select(func.count()).select_from(tables.session)).scalar_one() > 0
            for row in dest.execute(select(tables.artifact.c.blob_sha256)).all():
                digest = row.blob_sha256
                assert hashlib.sha256(_blob(bundle, digest).read_bytes()).hexdigest() == digest
                assert (data_dir / "sha256" / digest[:2] / digest).read_bytes() == _blob(
                    bundle, digest
                ).read_bytes()
    finally:
        restored.dispose()


def test_missing_and_modified_blobs_are_reported_by_artifact_id(
    engine, settings, make_project, seed_gate, add_artifact, tmp_path
):
    seeded = seed_gate(make_project("verify"))
    store = BlobStore(settings.data_dir)
    first, second = store.write(b"first"), store.write(b"second")
    with engine.begin() as conn:
        conn.execute(
            update(tables.artifact)
            .where(tables.artifact.c.request_id == seeded.request_id)
            .values(blob_sha256=first, sha256=first, size_bytes=5)
        )
    second_id = add_artifact(seeded, "diff", None, blob_sha256=second, sha256=second, size_bytes=6)
    bundle = create_backup(settings, tmp_path / "backups")
    manifest = json.loads((bundle / "manifest.json").read_text())
    first_ids = tuple(sorted(row["id"] for row in manifest["artifacts"] if row["blob_sha256"] == first))
    _blob(bundle, first).unlink()
    _blob(bundle, second).write_bytes(b"broken")
    report = verify_backup(bundle)
    assert not report.ok
    assert report.missing == first_ids
    assert report.corrupt == (second_id,)


def test_changed_dump_or_manifest_is_not_ok(settings, db, tmp_path):
    bundle = create_backup(settings, tmp_path / "backups")
    dump = bundle / "database.dump"
    original = dump.read_bytes()
    dump.write_bytes(original + b"x")
    assert not verify_backup(bundle).ok
    dump.write_bytes(original)
    assert verify_backup(bundle).ok
    path = bundle / "manifest.json"
    manifest = json.loads(path.read_text())
    manifest["created_at"] = "changed"
    path.write_text(json.dumps(manifest))
    assert not verify_backup(bundle).ok


def test_restore_refuses_a_non_empty_database_or_directory(settings, db, restore_url, tmp_path):
    bundle = create_backup(settings, tmp_path / "backups")
    dest = create_engine(restore_url)
    try:
        with dest.begin() as conn:
            conn.execute(text("CREATE TABLE sentinel (value integer)"))
            conn.execute(text("INSERT INTO sentinel VALUES (42)"))
        with pytest.raises(RestoreError) as error:
            restore(bundle, restore_url, tmp_path / "empty")
        assert error.value.code == "restore_failed"
        with dest.begin() as conn:
            assert conn.scalar(text("SELECT value FROM sentinel")) == 42
            conn.execute(text("DROP TABLE sentinel"))
        directory = tmp_path / "nonempty"
        directory.mkdir()
        (directory / "sentinel").write_text("keep")
        with pytest.raises(RestoreError) as error:
            restore(bundle, restore_url, directory)
        assert error.value.code == "restore_failed"
        assert (directory / "sentinel").read_text() == "keep"
        with dest.connect() as conn:
            assert conn.scalar(text("SELECT count(*) FROM pg_tables WHERE schemaname = 'public'")) == 0
    finally:
        dest.dispose()


def test_restore_refuses_an_unknown_schema_revision(settings, db, restore_url, tmp_path):
    bundle = create_backup(settings, tmp_path / "backups")
    _rewrite_manifest(bundle, schema_revision="unknown")
    assert verify_backup(bundle).ok
    with pytest.raises(RestoreError) as error:
        restore(bundle, restore_url, tmp_path / "restored")
    assert error.value.code == "schema_revision_mismatch"
    dest = create_engine(restore_url)
    try:
        with dest.connect() as conn:
            assert conn.scalar(text("SELECT count(*) FROM pg_tables WHERE schemaname = 'public'")) == 0
    finally:
        dest.dispose()


def test_failed_dump_leaves_no_partial_directory(settings, db, tmp_path, monkeypatch):
    fake = tmp_path / "bin"
    fake.mkdir()
    command = fake / "pg_dump"
    command.write_text("#!/bin/sh\nexit 1\n")
    command.chmod(0o755)
    monkeypatch.setenv("PATH", f"{fake}:{os.environ['PATH']}")
    target = tmp_path / "backups"
    with pytest.raises(BackupError):
        create_backup(settings, target)
    assert list(target.iterdir()) == []
    assert list_backups(target) == ()


def test_bundle_is_owner_only_and_excludes_the_key_file(settings, db, tmp_path):
    target = tmp_path / "backups"
    target.mkdir(mode=0o755)
    key = tmp_path / "key"
    key.write_bytes(b"private fixture")
    settings = settings.model_copy(update={"key_file": key})
    old = os.umask(0o022)
    try:
        bundle = create_backup(settings, target)
    finally:
        os.umask(old)
    assert stat.S_IMODE(target.stat().st_mode) == 0o755
    assert stat.S_IMODE(bundle.stat().st_mode) == 0o700
    assert stat.S_IMODE((bundle / "database.dump").stat().st_mode) == 0o600
    assert stat.S_IMODE((bundle / "manifest.json").stat().st_mode) == 0o600
    assert key.name not in {path.name for path in bundle.rglob("*")}


def test_target_on_the_same_filesystem_warns(settings, db, tmp_path):
    messages = []
    create_backup(settings, tmp_path / "backups", warn=messages.append)
    assert messages and "filesystem" in messages[0]


def test_backup_without_artifacts_is_listed(settings, db, tmp_path):
    bundle = create_backup(settings, tmp_path / "backups")
    assert list_backups(bundle.parent) == (bundle,)
    assert verify_backup(bundle).ok
    assert json.loads((bundle / "manifest.json").read_text())["artifacts"] == []


def test_product_version_needs_no_installed_package(monkeypatch):
    import importlib.metadata

    expected = importlib.metadata.version("aegisflow")

    def missing(name):
        raise importlib.metadata.PackageNotFoundError(name)

    monkeypatch.setattr(importlib.metadata, "version", missing)
    monkeypatch.setattr(importlib.metadata.Distribution, "from_name", missing)
    assert product_version() == expected


def test_new_manifest_records_product_version_and_legacy_manifest_still_checks(
    settings, db, restore_url, tmp_path
):
    from importlib.metadata import version

    from aegisflow.admin.backup_jobs import read_backup_index

    bundle = create_backup(settings, tmp_path / "backups")
    manifest = json.loads((bundle / "manifest.json").read_text())
    assert manifest["product_version"] == version("aegisflow")
    assert verify_backup(bundle).ok
    assert read_backup_index(bundle.parent)[0]["productVersion"] == version("aegisflow")

    manifest.pop("product_version")
    fields = {key: value for key, value in manifest.items() if key != "digest"}
    manifest["digest"] = hashlib.sha256(
        json.dumps(fields, sort_keys=True, separators=(",", ":"), ensure_ascii=True).encode()
    ).hexdigest()
    (bundle / "manifest.json").write_text(json.dumps(manifest))
    assert verify_backup(bundle).ok
    assert read_backup_index(bundle.parent)[0]["productVersion"] is None
    restore(bundle, restore_url, tmp_path / "legacy-restored-data")


def test_restore_starts_paused_and_executor_takes_nothing(
    engine, settings, make_project, bind_repository, restore_url, tmp_path
):
    from aegisflow.admin.restore import resume_service
    from aegisflow.events import enqueue
    from aegisflow.execution.fake import drain

    project = make_project("queued")
    repo = bind_repository(project)
    with engine.begin() as conn:
        conn.execute(
            update(tables.repository_profile)
            .where(tables.repository_profile.c.project_id == project)
            .values(can_read=True)
        )
        conn.execute(
            insert(tables.repository_operation).values(
                project_id=project,
                id="queued",
                repository_id=repo,
                action="check-access",
                status="running",
                epoch=0,
                previous_status="ready",
            )
        )
        enqueue(
            conn,
            project,
            "repository.check_access",
            "queued",
            {"repositoryId": repo, "operationId": "queued", "epoch": 0},
        )
    bundle = create_backup(settings, tmp_path / "backups")
    data = tmp_path / "restored"
    restore(bundle, restore_url, data)
    restored = create_engine(restore_url)
    key = tmp_path / "key"
    key.write_text("fixture")
    try:
        with restored.connect() as conn:
            assert conn.scalar(select(tables.service_state.c.paused)) is True
        assert drain(restored, BlobStore(data)) == 0
        resume_service(restored, settings.model_copy(update={"key_file": key}), data)
        assert drain(restored, BlobStore(data)) == 1
    finally:
        restored.dispose()


def test_restore_without_key_file_or_with_failures_stays_paused(
    engine, settings, make_project, seed_gate, restore_url, tmp_path, monkeypatch
):
    from aegisflow.admin import restore as restore_module
    from aegisflow.admin.owner import OwnerError

    project = make_project("pr")
    seeded = seed_gate(project, kind="pr")
    digest = BlobStore(settings.data_dir).write(b"restore fixture")
    with engine.begin() as conn:
        conn.execute(
            update(tables.artifact)
            .where(tables.artifact.c.request_id == seeded.request_id)
            .values(blob_sha256=digest, sha256=digest, size_bytes=15)
        )
    bundle = create_backup(settings, tmp_path / "backups")
    data = tmp_path / "restored"
    restore(bundle, restore_url, data)
    restored = create_engine(restore_url)
    key = tmp_path / "key"
    key.write_text("fixture")
    try:
        with pytest.raises(OwnerError, match="key_file_unreadable"):
            restore_module.resume_service(restored, settings, data)
        blob = data / "sha256" / digest[:2] / digest
        content = blob.read_bytes()
        blob.unlink()
        with pytest.raises(OwnerError, match="missing_blob"):
            restore_module.resume_service(restored, settings.model_copy(update={"key_file": key}), data)
        with restored.connect() as conn:
            assert conn.scalar(select(tables.service_state.c.paused)) is True
        blob.write_bytes(content)
        with pytest.raises(OwnerError, match="reconciliation_required"):
            restore_module.resume_service(restored, settings.model_copy(update={"key_file": key}), data)
        with restored.connect() as conn:
            assert conn.scalar(select(tables.service_state.c.paused)) is True
        restore_module.resume_service(
            restored, settings.model_copy(update={"key_file": key}), data, github_checked=True
        )
        with restored.connect() as conn:
            assert conn.scalar(select(tables.service_state.c.paused)) is False
            detail = select(tables.audit_log.c.detail).where(tables.audit_log.c.action == "service.resume")
            assert conn.scalars(detail).all() == [{"githubChecked": True}]
    finally:
        restored.dispose()


@pytest.mark.parametrize("failure", ["pause", "copy"])
def test_interrupted_restore_keeps_database_read_only(
    engine, settings, make_project, seed_gate, restore_url, tmp_path, monkeypatch, failure
):
    from aegisflow.admin import restore as restore_module

    seeded = seed_gate(make_project("restore-interrupted"))
    digest = BlobStore(settings.data_dir).write(b"fixture")
    with engine.begin() as conn:
        conn.execute(
            update(tables.artifact)
            .where(tables.artifact.c.request_id == seeded.request_id)
            .values(blob_sha256=digest, sha256=digest, size_bytes=7)
        )
    bundle = create_backup(settings, tmp_path / "backups")

    def fail(*args, **kwargs):
        raise RuntimeError("injected failure")

    monkeypatch.setattr(restore_module, "utcnow" if failure == "pause" else "copy_blob_verified", fail)
    with pytest.raises(RestoreError):
        restore(bundle, restore_url, tmp_path / "restored")
    restored = create_engine(restore_url)
    try:
        with pytest.raises(DBAPIError, match="read-only"), restored.begin() as conn:
            conn.execute(insert(tables.audit_log).values(action="test.write", detail={}))
    finally:
        restored.dispose()


@pytest.mark.parametrize("case", ["running", "paused_pr", "blocked_check", "hook"])
def test_resume_reconciles_unfinished_requests(
    engine, settings, make_project, seed_gate, tmp_path, monkeypatch, case
):
    from aegisflow.admin import restore as restore_module
    from aegisflow.admin.owner import OwnerError

    project = make_project("resume")
    seeded = seed_gate(project)
    key = tmp_path / "key"
    key.write_text("fixture")
    digest = BlobStore(settings.data_dir).write(b"fixture")
    with engine.begin() as conn:
        conn.execute(
            update(tables.artifact)
            .where(tables.artifact.c.request_id == seeded.request_id)
            .values(blob_sha256=digest, sha256=digest, size_bytes=7)
        )
        conn.execute(
            update(tables.request)
            .where(tables.request.c.id == seeded.request_id)
            .values(
                status={
                    "running": "running",
                    "paused_pr": "paused",
                    "blocked_check": "blocked",
                    "hook": "running",
                }[case],
                previous_status="pr_open" if case == "paused_pr" else None,
            )
        )
        if case == "blocked_check":
            conn.execute(
                insert(tables.pr_check).values(
                    project_id=project,
                    id="check",
                    request_id=seeded.request_id,
                    head_sha="head",
                    code="check",
                    passed=True,
                )
            )
    with engine.begin() as conn:
        conn.execute(
            insert(tables.service_state).values(singleton=True, paused=True, pause_reason="restored")
        )
    calls = []
    if case == "hook":
        monkeypatch.setattr(restore_module, "reconciliation_hook", lambda conn: calls.append(True) or True)
    if case in ("paused_pr", "blocked_check"):
        with pytest.raises(OwnerError, match="reconciliation_required"):
            restore_module.resume_service(
                engine, settings.model_copy(update={"key_file": key}), settings.data_dir
            )
        # Tạm dừng để cập nhật thì dữ liệu không lùi lại, PR đang mở không được chặn dịch vụ mở lại.
        with engine.begin() as conn:
            conn.execute(update(tables.service_state).values(pause_reason="updating"))
        restore_module.resume_service(
            engine, settings.model_copy(update={"key_file": key}), settings.data_dir
        )
        with engine.connect() as conn:
            assert conn.scalar(select(tables.service_state.c.paused)) is False
    else:
        restore_module.resume_service(
            engine, settings.model_copy(update={"key_file": key}), settings.data_dir
        )
        if case == "hook":
            assert calls == [True]


def test_baseline_backup_restores_bytes(engine, make_project, make_request, settings, restore_url, tmp_path):
    from aegisflow.design.baselines import insert_baseline, load_baseline, read_image
    from tests.design.test_baselines import key, png, prepared

    project = make_project("baseline-backup")
    request = make_request(project)
    item = prepared(BlobStore(settings.data_dir))
    with engine.begin() as conn:
        insert_baseline(conn, item, project_id=project, request_id=request)
    bundle = create_backup(settings, tmp_path / "backups")
    assert verify_backup(bundle).ok
    manifest = json.loads((bundle / "manifest.json").read_text())
    assert any(row["blob_sha256"] == item.images[0].sha256 for row in manifest["artifacts"])
    data_dir = tmp_path / "restored"
    restore(bundle, restore_url, data_dir)
    restored = create_engine(restore_url)
    try:
        with restored.connect() as conn:
            baseline = load_baseline(conn, project_id=project, request_id=request, digest=item.digest)
        assert baseline is not None
        assert read_image(BlobStore(data_dir), baseline, key()) == png()
    finally:
        restored.dispose()


def test_pre_baseline_manifest_still_verifies(engine, make_project, seed_gate, settings, tmp_path):
    seeded = seed_gate(make_project("legacy-manifest"))
    content = b"legacy-artifact"
    digest = BlobStore(settings.data_dir).write(content)
    with engine.begin() as conn:
        conn.execute(
            tables.artifact.update()
            .where(tables.artifact.c.request_id == seeded.request_id)
            .values(blob_sha256=digest, sha256=digest, size_bytes=len(content))
        )
    bundle = create_backup(settings, tmp_path / "backups")
    _rewrite_manifest(bundle, schema_revision="0007_merge")
    report = verify_backup(bundle)
    assert report.ok
    assert report.schema_revision == "0007_merge"


@pytest.mark.parametrize("legacy", (False, True))
def test_temporary_credentials_excluded_and_restore_requires_signin(
    engine, db, settings, restore_url, tmp_path, legacy
):
    from datetime import UTC, datetime, timedelta
    from uuid import uuid4

    from aegisflow.admin import backup
    from aegisflow.orchestration import selector
    from aegisflow.orchestration.registry import load_registry
    from aegisflow.orchestration.route_rules import load_rules
    from aegisflow.runtime import accounts as a
    from aegisflow.runtime.sealed_box import WorkerBox
    from tests.runtime.test_accounts import intend, passed

    owner = uuid4().hex
    with engine.begin() as conn:
        conn.execute(insert(tables.actor).values(id=owner, kind="owner", name="Owner"))
    box = WorkerBox(engine, settings.data_dir)
    a.process_save(engine, settings.data_dir, box, intend(engine, owner, passed(engine, box, owner)))
    live = dict(db.execute(select(tables.runtime_account)).mappings().one())
    disabled, revoked = uuid4().hex, uuid4().hex
    with engine.begin() as conn:
        conn.execute(
            insert(tables.runtime_account),
            [
                {
                    "id": disabled,
                    "provider": "anthropic",
                    "kind": "api_key",
                    "label": "Disabled",
                    "status": "active",
                    "enabled": False,
                    "position": 8,
                    "revoked_at": None,
                },
                {
                    "id": revoked,
                    "provider": "anthropic",
                    "kind": "api_key",
                    "label": "Revoked",
                    "status": "revoked",
                    "enabled": False,
                    "position": 9,
                    "revoked_at": datetime.now(UTC),
                },
            ],
        )
    pending = passed(engine, box, owner)
    intent = intend(engine, owner, pending)
    from aegisflow.runtime.sealed_box import Binding, seal

    raw_code = b"made-" + uuid4().hex.encode()
    session_id = uuid4().hex
    code = seal(
        box.public_key,
        Binding(
            table="runtime_signin_session",
            row_id=session_id,
            owner_id=owner,
            credential_version="1",
            key_id=box.key_id,
        ),
        raw_code,
    )
    with engine.begin() as conn:
        conn.execute(
            insert(tables.runtime_signin_session).values(
                id=session_id,
                owner_id=owner,
                cli="claude",
                method="paste",
                label="Session",
                expires_at=func.now() + timedelta(minutes=9),
                pasted_code_ciphertext=code,
                encryption_key_id=box.key_id,
                draft_id=pending["id"],
                draft_revision=pending["revision"],
                draft_fingerprint=pending["fingerprint"],
            )
        )
        ciphertext = conn.scalar(
            select(tables.runtime_account_draft.c.credential_ciphertext).where(
                tables.runtime_account_draft.c.id == pending["id"]
            )
        )
    with engine.connect() as conn:
        pending_row = (
            conn.execute(
                select(tables.runtime_account_draft).where(tables.runtime_account_draft.c.id == pending["id"])
            )
            .mappings()
            .one()
        )
    raw_token = box.open(a.binding(pending_row), ciphertext)
    url, parsed = backup.safe_database_url(settings.database_url)
    plain = tmp_path / "plain.sql"
    assert backup.run_tool(["pg_dump", "--format=plain", "--file", str(plain), "--dbname", url], parsed)
    secrets = (ciphertext, code, box.public_key)
    sql = plain.read_bytes()
    assert all(value.hex().encode() in sql for value in secrets)
    bundle = create_backup(settings, tmp_path / "backups")
    exported = tmp_path / "export.sql"
    assert backup.run_tool(["pg_restore", "--file", str(exported), str(bundle / "database.dump")], parsed)
    assert all(value.hex().encode() not in exported.read_bytes() for value in secrets)
    assert all(
        value not in path.read_bytes() and value.hex().encode() not in path.read_bytes()
        for value in (raw_token, raw_code)
        for path in bundle.rglob("*")
        if path.is_file()
    )
    assert all(
        value.hex().encode() not in path.read_bytes()
        for value in secrets
        for path in bundle.rglob("*")
        if path.is_file()
    )
    if legacy:
        dump = bundle / "database.dump"
        assert backup.run_tool(["pg_dump", "--format=custom", "--file", str(dump), "--dbname", url], parsed)
        size, digest = backup._file_digest(dump)
        _rewrite_manifest(bundle, dump_size=size, dump_sha256=digest)
    data = tmp_path / "restored"
    restore(bundle, restore_url, data)
    restored = create_engine(restore_url, hide_parameters=True)
    try:
        with restored.connect() as conn:
            for table in (
                tables.runtime_box_key,
                tables.runtime_account_draft,
                tables.runtime_signin_session,
                tables.runtime_account_save_intent,
            ):
                assert conn.scalar(select(func.count()).select_from(table)) == 0
            rows = {r["id"]: r for r in conn.execute(select(tables.runtime_account)).mappings()}
            assert rows[disabled]["enabled"] is False and rows[disabled]["position"] == 8
            assert rows[disabled]["needs_signin_code"] == "restored" and rows[disabled]["epoch"] == 2
            assert rows[revoked]["needs_signin_at"] is None and rows[revoked]["epoch"] == 1
            row = rows[live["id"]]
            assert row["needs_signin_code"] == "restored" and row["needs_signin_at"] is not None
            assert row["epoch"] == live["epoch"] + 1 and row["revision"] == live["revision"] + 1
            assert (row["enabled"], row["position"]) == (live["enabled"], live["position"])
            registry = load_registry(Path(__file__).resolve().parents[3])
            stage = next(s for s in registry.stages.values() if s.kind == "llm")
            now = datetime.now(UTC)
            route = selector.select_route(
                selector.load_facts(conn, now),
                selector.Step(),
                load_rules(Path(__file__).resolve().parents[3], registry.stages),
                stage,
                None,
                False,
                frozenset(("claude", "codex")),
                frozenset(("claude", "codex")),
                None,
                {},
                now,
            )
            assert isinstance(route, selector.Refused)
        fresh = WorkerBox(restored, data)
        assert fresh.public_key != box.public_key
        assert not a.process_save(restored, data, fresh, intent)
        new = passed(restored, fresh, owner)
        assert a.process_save(restored, data, fresh, intend(restored, owner, new))
        with restored.connect() as conn:
            saved = (
                conn.execute(
                    select(tables.runtime_account).where(
                        tables.runtime_account.c.status == "active",
                        tables.runtime_account.c.needs_signin_at.is_(None),
                    )
                )
                .mappings()
                .one()
            )
        assert a.read_credential(
            restored, data, {"account_id": saved["id"], "credential_version": saved["credential_version"]}
        )
        with pytest.raises(DBAPIError), restored.begin() as conn:
            conn.execute(tables.runtime_account_save_intent.delete())
    finally:
        restored.dispose()


def test_added_skill_snapshot_and_open_draft_are_in_backup(engine, owner, settings, product, tmp_path):
    import subprocess

    from aegisflow.admin.backup import copy_blob_verified
    from aegisflow.context import agent_versions as av
    from aegisflow.context.agent_changes import AddedSkill
    from aegisflow.skills_import.unpack import SourceFile, _canonical
    from tests.context.test_agent_versions import row

    base = av.installed_bundle(*product)
    stage = av.load(row(base)).config.skills[0].stages[0]
    files = (SourceFile(path="SKILL.md", data=b"Safe imported instructions.\n"),)
    blobs = BlobStore(settings.data_dir)
    digest = blobs.write(_canonical(files))
    item = AddedSkill(
        function="backup-skill",
        summary="Imported skill",
        stages=(stage,),
        source_url="https://github.com/example/repo",
        commit="a" * 40,
        archive_digest=digest,
    )
    changes = av.Changes(added_skills={"backup-skill": item})
    added = av.apply_changes(base, changes, added={"backup-skill": files})
    with engine.begin() as conn:
        av.save(conn, base, "installed", base.version)
        av.save(conn, added, "edited", base.version)
        conn.execute(
            insert(tables.agent_draft).values(
                id="backup-draft",
                base_version=base.version,
                changes={"stageId": stage, "data": changes.model_dump(mode="json")},
                state="open",
                author_id=owner,
            )
        )
    backup = create_backup(settings, tmp_path / "backups")
    assert verify_backup(backup).ok
    assert _blob(backup, digest).read_bytes() == _canonical(files)
    restored_file = tmp_path / "restored" / "sha256" / digest[:2] / digest
    copy_blob_verified(BlobStore(backup / "blobs"), digest, restored_file, None)
    assert restored_file.read_bytes() == _canonical(files)
    dump = subprocess.run(
        ["pg_restore", "--data-only", "--table=agent_snapshot", "--file=-", str(backup / "database.dump")],
        check=True,
        capture_output=True,
    ).stdout
    marker = b"COPY public.agent_snapshot "
    start = dump.index(marker)
    end_header = dump.index(b"\n", start)
    header = dump[start:end_header].decode().replace("public.agent_snapshot", "restored_snapshot")
    end_data = dump.index(b"\\.\n", end_header + 1)
    with engine.begin() as conn:
        conn.exec_driver_sql("CREATE TEMP TABLE restored_snapshot (LIKE agent_snapshot) ON COMMIT DROP")
        cursor = conn.connection.driver_connection.cursor()
        with cursor.copy(header) as copy:
            copy.write(dump[end_header + 1 : end_data])
        snapshot = conn.execute(
            text(
                "SELECT version, subject, content, content_digest "
                "FROM restored_snapshot WHERE version = :version"
            ),
            {"version": added.version},
        ).one()
        loaded = av.load(snapshot)
    assert (loaded.skill_roots["added"] / "backup-skill" / "SKILL.md").read_bytes() == files[0].data
