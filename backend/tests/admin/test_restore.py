import json
import os
from pathlib import Path

import pytest
from sqlalchemy import create_engine, select, update

from aegisflow.admin.backup import create_backup, list_backups, verify_backup
from aegisflow.api.blobs import BlobStore
from aegisflow.db import tables


def _blob(bundle, digest):
    return bundle / "blobs" / "sha256" / digest[:2] / digest


def _blocking_dump(tmp_path, monkeypatch):
    import shutil

    real = shutil.which("pg_dump")
    assert real is not None
    directory = tmp_path / "bin"
    directory.mkdir()
    started, release = tmp_path / "started", tmp_path / "release"
    script = directory / "pg_dump"
    script.write_text(
        f'#!/bin/sh\ntouch "{started}"\nwhile [ ! -e "{release}" ]; do sleep 0.05; done\nexec "{real}" "$@"\n'
    )
    script.chmod(0o755)
    monkeypatch.setenv("PATH", f"{directory}:{os.environ['PATH']}")
    return started, release


def _wait_for(path):
    import time

    deadline = time.monotonic() + 10
    while not path.exists() and time.monotonic() < deadline:
        time.sleep(0.02)
    assert path.exists()


def test_collection_skips_while_a_backup_runs(engine, settings, db, tmp_path, monkeypatch):
    from concurrent.futures import ThreadPoolExecutor
    from datetime import timedelta
    from threading import Event

    from aegisflow.api.blobs import collect_orphans

    store = BlobStore(settings.data_dir)
    digest = store.write(b"orphan")
    started, release = _blocking_dump(tmp_path, monkeypatch)
    entered = Event()

    def collect():
        with engine.begin() as conn:
            entered.set()
            return collect_orphans(conn, store, older_than=timedelta(0))

    with ThreadPoolExecutor(max_workers=2) as pool:
        backup = pool.submit(create_backup, settings, tmp_path / "backups")
        try:
            _wait_for(started)
            collection = pool.submit(collect)
            assert entered.wait(5)
            assert collection.result(timeout=2) is None
        finally:
            release.touch()
        assert verify_backup(backup.result(timeout=15)).ok
        assert store.verify(digest)


def test_artifact_published_after_the_dump_is_not_required(
    engine, settings, make_project, seed_gate, add_artifact, tmp_path, monkeypatch
):
    from concurrent.futures import ThreadPoolExecutor

    seeded = seed_gate(make_project("late"))
    store = BlobStore(settings.data_dir)
    digest = store.write(b"initial")
    with engine.begin() as conn:
        conn.execute(
            update(tables.artifact)
            .where(tables.artifact.c.request_id == seeded.request_id)
            .values(blob_sha256=digest, sha256=digest, size_bytes=7)
        )
    started, release = _blocking_dump(tmp_path, monkeypatch)
    with ThreadPoolExecutor(max_workers=1) as pool:
        future = pool.submit(create_backup, settings, tmp_path / "backups")
        try:
            _wait_for(started)
            late = store.write(b"published later")
            late_id = add_artifact(seeded, "diff", None, blob_sha256=late, sha256=late, size_bytes=15)
        finally:
            release.touch()
        bundle = future.result(timeout=15)
    manifest = json.loads((bundle / "manifest.json").read_text())
    assert late_id not in {row["id"] for row in manifest["artifacts"]}
    assert not _blob(bundle, late).exists()
    assert verify_backup(bundle).ok


def test_interrupted_backup_is_never_listed_as_complete(settings, db, tmp_path, monkeypatch):
    import signal
    import subprocess
    import sys

    started, release = _blocking_dump(tmp_path, monkeypatch)
    target = tmp_path / "backups"
    env = os.environ | {
        "YUCREW_DATABASE_URL": settings.database_url,
        "YUCREW_DATA_DIR": str(settings.data_dir),
    }
    process = subprocess.Popen(
        [sys.executable, "-m", "aegisflow.admin.cli", "backup", "--target", str(target)],
        env=env,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    try:
        _wait_for(started)
        process.send_signal(signal.SIGKILL)
        assert process.wait(timeout=5) == -signal.SIGKILL
        assert list_backups(target) == ()
    finally:
        release.touch()
        if process.poll() is None:
            process.kill()
            process.wait(timeout=5)
    bundle = create_backup(settings, target)
    assert list_backups(target) == (bundle,)
    assert any(target.glob(".partial-*"))
    assert verify_backup(bundle).ok


def test_cli_backup_verify_restore_and_resume(settings, db, restore_url, tmp_path, monkeypatch, capsys):
    from aegisflow.admin.cli import main

    key = tmp_path / "key"
    key.write_text("fixture")
    monkeypatch.setenv("YUCREW_DATABASE_URL", settings.database_url)
    monkeypatch.setenv("YUCREW_DATA_DIR", str(settings.data_dir))
    target = tmp_path / "backups"
    assert main(["backup", "--target", str(target)]) == 0
    output = capsys.readouterr()
    bundle = Path(output.out.strip())
    assert bundle in list_backups(target)
    assert main(["verify-backup", str(bundle)]) == 0
    assert json.loads(capsys.readouterr().out)["ok"] is True
    data = tmp_path / "restored"
    assert main(["restore", str(bundle), "--database-url", restore_url, "--data-dir", str(data)]) == 0
    assert "done" in capsys.readouterr().err
    monkeypatch.setenv("YUCREW_DATABASE_URL", restore_url)
    monkeypatch.setenv("YUCREW_DATA_DIR", str(data))
    assert main(["service-resume"]) == 1
    assert "key_file_unreadable" in capsys.readouterr().err
    monkeypatch.setenv("YUCREW_KEY_FILE", str(key))
    assert main(["service-resume"]) == 0
    assert "done" in capsys.readouterr().err
    dest = create_engine(restore_url)
    try:
        with dest.connect() as conn:
            assert conn.scalar(select(tables.service_state.c.paused)) is False
    finally:
        dest.dispose()


def test_connection_password_never_appears_in_argv_or_output(tmp_path, monkeypatch, capsys):
    import sys
    from urllib.parse import quote

    from aegisflow.admin.backup import _run_dump
    from aegisflow.admin.restore import _restore_dump

    directory = tmp_path / "bin"
    directory.mkdir()
    log = tmp_path / "record"
    script = f"""#!{sys.executable}
import json, os, pathlib, sys
record = {{"args": sys.argv[1:], "environment": dict(os.environ)}}
record["passfile"] = pathlib.Path(os.environ["PGPASSFILE"]).read_text()
pathlib.Path({str(log)!r}).write_text(json.dumps(record))
if "--file" in sys.argv:
    pathlib.Path(sys.argv[sys.argv.index("--file") + 1]).write_bytes(b"dump")
"""
    for name in ("pg_dump", "pg_restore"):
        path = directory / name
        path.write_text(script)
        path.chmod(0o755)
    monkeypatch.setenv("PATH", f"{directory}:{os.environ['PATH']}")
    secret = "fixture" + ":" + "back" + "\\" + "slash"
    monkeypatch.setenv("PGPASSWORD", secret)
    encoded = quote(secret, safe="")
    for url in (
        f"postgresql://tester:{encoded}@localhost/sample",
        f"postgresql://tester@localhost/sample?password={encoded}",
    ):
        _run_dump(url, "snapshot", tmp_path / "dump")
        for invoke in (lambda: None, lambda url=url: _restore_dump(tmp_path, url)):
            invoke()
            record = json.loads(log.read_text())
            assert secret not in json.dumps(record["args"])
            assert encoded not in json.dumps(record["args"])
            assert secret not in json.dumps(record["environment"])
            assert "PGPASSWORD" not in record["environment"]
            assert secret.replace("\\", "\\\\").replace(":", "\\:") in record["passfile"]
    captured = capsys.readouterr()
    assert secret not in captured.out + captured.err
    assert encoded not in captured.out + captured.err


def test_cli_reports_schema_revision_mismatch(settings, db, restore_url, tmp_path, capsys):
    import hashlib

    from aegisflow.admin.backup import schema_head
    from aegisflow.admin.cli import main

    bundle = create_backup(settings, tmp_path / "backups")
    path = bundle / "manifest.json"
    manifest = json.loads(path.read_text())
    manifest["schema_revision"] = "old"
    fields = {key: value for key, value in manifest.items() if key != "digest"}
    manifest["digest"] = hashlib.sha256(
        json.dumps(fields, sort_keys=True, separators=(",", ":"), ensure_ascii=True).encode()
    ).hexdigest()
    path.write_text(json.dumps(manifest))
    assert verify_backup(bundle).ok
    result = main(
        ["restore", str(bundle), "--database-url", restore_url, "--data-dir", str(tmp_path / "data")]
    )
    output = capsys.readouterr().err
    assert result == 1
    assert "schema_revision_mismatch" in output
    assert "old" in output and schema_head() in output


@pytest.mark.parametrize("status,expected", [("intended", False), ("unknown", False), ("confirmed", True)])
def test_reconciliation_external_operations(db, make_project, make_request, status, expected):
    from sqlalchemy import insert

    from aegisflow.admin.restore import reconciliation_hook
    from aegisflow.db import tables as t

    project = make_project("reconcile")
    req = make_request(project)
    db.execute(
        insert(t.external_operation).values(
            project_id=project, request_id=req, id="operation", kind="pr", status=status
        )
    )
    assert reconciliation_hook(db) is expected


def test_reconciliation_without_operations(db):
    from aegisflow.admin.restore import reconciliation_hook

    assert reconciliation_hook(db) is True


@pytest.mark.parametrize("kind", ["baseline", "tool_output"])
def test_resume_refuses_missing_referenced_blob(
    engine, make_project, make_request, seed_gate, settings, tmp_path, kind
):
    from sqlalchemy import insert, select

    from aegisflow.admin.owner import OwnerError
    from aegisflow.admin.restore import resume_service
    from aegisflow.api.blobs import BlobStore
    from aegisflow.db import tables as t
    from aegisflow.design.baselines import insert_baseline
    from tests.design.test_baselines import prepared

    project = make_project("missing-reference")
    store = BlobStore(tmp_path)
    if kind == "baseline":
        request = make_request(project)
        item = prepared(store)
        with engine.begin() as conn:
            insert_baseline(conn, item, project_id=project, request_id=request)
        digest = item.images[0].sha256
    else:
        gate = seed_gate(project)
        digest = store.write(b"tool-output-baseline-test")
        content = b"artifact-for-resume"
        artifact_digest = store.write(content)
        with engine.begin() as conn:
            attempt = conn.scalar(select(t.attempt.c.id).where(t.attempt.c.request_id == gate.request_id))
            conn.execute(
                insert(t.tool_output).values(
                    project_id=project, attempt_id=attempt, sha256=digest, size_bytes=25
                )
            )
            conn.execute(
                t.artifact.update()
                .where(t.artifact.c.request_id == gate.request_id)
                .values(blob_sha256=artifact_digest, size_bytes=len(content))
            )
    store._path(digest).unlink()
    with pytest.raises(OwnerError) as error:
        resume_service(engine, settings, tmp_path)
    assert str(error.value) == "missing_blob"
