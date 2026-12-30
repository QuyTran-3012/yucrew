from datetime import UTC, datetime, timedelta

from aegisflow.admin.backup import prune_bundles


def test_keeps_seven_daily_and_four_weekly_bundles(tmp_path):
    now = datetime(2026, 12, 24, 12, tzinfo=UTC)
    bundles = []
    for day in range(60):
        if day == 3:
            continue
        for hour in (1, 2) if day % 4 == 0 else (1,):
            stamp = (now - timedelta(days=day)).replace(hour=hour)
            path = tmp_path / ("aegisflow-" + stamp.strftime("%Y%m%dT%H%M%SZ"))
            path.mkdir()
            (path / "database.dump").touch()
            (path / "manifest.json").touch()
            (path / "blobs").mkdir()
            bundles.append((stamp, path))
    days = sorted({stamp.date() for stamp, _ in bundles}, reverse=True)[:7]
    weeks = sorted({stamp.isocalendar()[:2] for stamp, _ in bundles}, reverse=True)[:4]
    expected = {max(x for x in bundles if x[0].date() == day)[1] for day in days}
    expected |= {max(x for x in bundles if x[0].isocalendar()[:2] == week)[1] for week in weeks}
    prune_bundles(tmp_path, now=now)
    assert {path for _, path in bundles if path.exists()} == expected
    prune_bundles(tmp_path, now=now)
    assert {path for _, path in bundles if path.exists()} == expected


def test_pruning_keeps_the_bundle_being_restored(tmp_path):
    now = datetime(2026, 12, 29, 9, tzinfo=UTC)
    names = [f"aegisflow-20261229T0{hour}0000Z" for hour in (1, 2, 3)]
    for name in names:
        (tmp_path / name / "blobs").mkdir(parents=True)
        (tmp_path / name / "database.dump").touch()
        (tmp_path / name / "manifest.json").touch()
    prune_bundles(tmp_path, now=now, keep=names[0])
    assert sorted(path.name for path in tmp_path.iterdir()) == [names[0], names[2]]


def test_pruning_does_not_follow_symlink_or_remove_foreign_directory(tmp_path):
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "important").touch()
    (outside / "database.dump").touch()
    (outside / "manifest.json").touch()
    (outside / "blobs").mkdir()
    target = tmp_path / "target"
    target.mkdir()
    (target / "aegisflow-20200101T010000Z").symlink_to(outside, target_is_directory=True)
    for day in range(8):
        stamp = datetime(2026, 12, 24, tzinfo=UTC) - timedelta(days=day)
        path = target / ("aegisflow-" + stamp.strftime("%Y%m%dT%H%M%SZ"))
        path.mkdir()
        (path / "database.dump").touch()
        (path / "manifest.json").touch()
        (path / "blobs").mkdir()
    foreign = target / "foreign"
    foreign.mkdir()
    prune_bundles(target, now=datetime(2026, 12, 24, tzinfo=UTC))
    assert (outside / "important").exists()
    assert foreign.exists()
    assert (target / "aegisflow-20200101T010000Z").is_symlink()


def test_retention_keeps_plan_open_recent_and_future(
    engine, db, settings, member_project, seed_gate, add_artifact
):
    from sqlalchemy import select, update

    from aegisflow.admin.retention import run_retention
    from aegisflow.db import tables

    now = datetime.now(UTC)
    project = member_project("Retention")
    old = seed_gate(project, tasks={})
    recent = seed_gate(project, tasks={})
    opened = seed_gate(project, tasks={})
    remove = add_artifact(old, "review", {})
    future = add_artifact(old, "review", {}, retain_until=now + timedelta(days=1))
    recent_id = add_artifact(recent, "review", {})
    open_id = add_artifact(opened, "review", {})
    with engine.begin() as conn:
        conn.execute(
            update(tables.request)
            .where(tables.request.c.id == old.request_id)
            .values(status="cancelled", updated_at=now - timedelta(days=91))
        )
        conn.execute(
            update(tables.request)
            .where(tables.request.c.id == recent.request_id)
            .values(status="cancelled", updated_at=now - timedelta(days=89))
        )
    result = run_retention(engine, settings, now=now)
    with engine.connect() as conn:
        remaining = set(conn.scalars(select(tables.artifact.c.id)))
    assert remove not in remaining
    assert {future, recent_id, open_id} <= remaining
    assert result["artifacts"] == 1
    assert run_retention(engine, settings, now=now) == {
        "events": 0,
        "artifacts": 0,
        "blobs": 0,
        "blobs_skipped": False,
    }


def test_failed_verification_prunes_nothing(monkeypatch, settings, tmp_path):
    from types import SimpleNamespace

    from aegisflow.admin import cli

    bundle = tmp_path / "new"
    calls = []
    monkeypatch.setattr(cli.Settings, "from_env", lambda env: settings)
    monkeypatch.setattr(cli, "make_engine", lambda url: SimpleNamespace(dispose=lambda: None))
    monkeypatch.setattr(cli, "create_backup", lambda *args, **kwargs: bundle)
    monkeypatch.setattr(cli, "verify_backup", lambda path: SimpleNamespace(ok=False))
    monkeypatch.setattr(cli, "prune_bundles", lambda *args, **kwargs: calls.append(True))
    assert cli.main(["backup", "--target", str(tmp_path)]) == 1
    assert calls == []


def test_retention_keeps_approvals_usage_audit_and_approved_artifacts(
    engine, db, settings, owner, member_project, seed_gate, add_artifact
):
    import uuid

    from sqlalchemy import func, insert, select, update

    from aegisflow.admin.retention import run_retention
    from aegisflow.db import tables

    now = datetime.now(UTC)
    project = member_project("Approved")
    gate = seed_gate(project, kind="pr", tasks={})
    refs = [
        add_artifact(gate, kind, None if kind == "diff" else {})
        for kind in ("verify", "security", "review", "browser_qa", "diff")
    ]
    head = "a" * 40
    digest = "b" * 64
    evidence = add_artifact(
        gate,
        "evidence",
        {
            "verify_id": refs[0],
            "security_id": refs[1],
            "review_id": refs[2],
            "browser_qa_id": refs[3],
            "criteria": [{"artifact_ids": [refs[4]]}],
        },
        sha256=digest,
    )
    pr = add_artifact(gate, "pr", {}, head_sha=head)
    design_artifact = add_artifact(gate, "review", {})
    unused = add_artifact(gate, "review", {})
    with engine.begin() as conn:
        conn.execute(
            insert(tables.design_revision).values(
                project_id=project,
                request_id=gate.request_id,
                revision=1,
                digest=digest,
                artifact_ids=[design_artifact],
            )
        )
        conn.execute(
            insert(tables.approval).values(
                project_id=project,
                id=uuid.uuid4().hex,
                request_id=gate.request_id,
                gate_run_id=gate.gate_run_id,
                gate="pr",
                target_id=gate.request_id,
                revision=1,
                digest=gate.digest,
                decision="approved",
                actor_id=owner,
                head_sha=head,
                evidence_digest=digest,
            )
        )
        conn.execute(
            update(tables.request)
            .where(tables.request.c.id == gate.request_id)
            .values(status="merged", updated_at=now - timedelta(days=91))
        )
        before = {
            table.name: conn.scalar(select(func.count()).select_from(table))
            for table in (tables.approval, tables.usage_record, tables.audit_log)
        }
    run_retention(engine, settings, now=now)
    with engine.connect() as conn:
        remaining = set(conn.scalars(select(tables.artifact.c.id)))
        after = {
            table.name: conn.scalar(select(func.count()).select_from(table))
            for table in (tables.approval, tables.usage_record, tables.audit_log)
        }
    assert set(refs + [evidence, pr, design_artifact]) <= remaining
    assert unused not in remaining
    assert before == after


def test_retention_waits_for_request_lock(engine, db, settings, member_project, seed_gate, add_artifact):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Event

    from sqlalchemy import select, update

    from aegisflow.admin.retention import run_retention
    from aegisflow.db import tables

    now = datetime.now(UTC)
    gate = seed_gate(member_project("Lock"), tasks={})
    artifact_id = add_artifact(gate, "review", {})
    with engine.begin() as conn:
        conn.execute(
            update(tables.request)
            .where(tables.request.c.id == gate.request_id)
            .values(status="cancelled", updated_at=now - timedelta(days=91))
        )
    started = Event()

    def run():
        started.set()
        return run_retention(engine, settings, now=now)

    with ThreadPoolExecutor() as pool:
        with engine.begin() as conn:
            conn.execute(
                select(tables.request).where(tables.request.c.id == gate.request_id).with_for_update()
            )
            future = pool.submit(run)
            assert started.wait(2)
            assert not future.done()
            # Đợi có giới hạn để chứng minh giao dịch kia còn bị khóa.
            from concurrent.futures import TimeoutError

            import pytest

            with pytest.raises(TimeoutError):
                future.result(timeout=0.3)
        assert future.result(timeout=5)["artifacts"] == 1
    with engine.connect() as conn:
        assert conn.scalar(select(tables.artifact.c.id).where(tables.artifact.c.id == artifact_id)) is None


def test_pruning_removes_only_partial_directories_older_than_a_day(tmp_path):
    import os

    now = datetime(2026, 12, 24, 12, tzinfo=UTC)
    old, fresh, foreign = (tmp_path / f".partial-{name}" for name in ("a" * 32, "b" * 32, "notes"))
    for path, hours in ((old, 25), (fresh, 1), (foreign, 25)):
        path.mkdir()
        stamp = (now - timedelta(hours=hours)).timestamp()
        os.utime(path, (stamp, stamp))
    prune_bundles(tmp_path, now=now)
    assert not old.exists()
    assert fresh.exists() and foreign.exists()


def test_cli_retention_keeps_the_plan_artifact_of_a_closed_request(
    engine, db, settings, member_project, seed_gate, add_artifact, monkeypatch, capsys
):
    import json

    from sqlalchemy import select, update

    from aegisflow.admin.cli import main
    from aegisflow.db import tables

    project = member_project("Closed plan")
    closed = seed_gate(project, tasks={})
    shared = add_artifact(closed, "plan", {})
    with engine.begin() as conn:
        updated = conn.execute(
            update(tables.plan)
            .where(tables.plan.c.request_id == closed.request_id)
            .values(artifact_id=shared)
        )
        assert updated.rowcount == 1
        conn.execute(
            update(tables.request)
            .where(tables.request.c.id == closed.request_id)
            .values(status="merged", updated_at=datetime.now(UTC) - timedelta(days=91))
        )
    monkeypatch.setenv("YUCREW_DATABASE_URL", settings.database_url)
    monkeypatch.setenv("YUCREW_DATA_DIR", str(settings.data_dir))
    assert main(["retention"]) == 0
    assert set(json.loads(capsys.readouterr().out)) == {"events", "artifacts", "blobs", "blobs_skipped"}
    with engine.connect() as conn:
        assert conn.scalar(select(tables.artifact.c.id).where(tables.artifact.c.id == shared)) == shared


def test_retention_reports_blob_collection_skipped(engine, settings, monkeypatch, capsys):
    import json

    from aegisflow.admin.cli import main
    from aegisflow.api.blobs import lock_blobs

    monkeypatch.setenv("YUCREW_DATABASE_URL", settings.database_url)
    monkeypatch.setenv("YUCREW_DATA_DIR", str(settings.data_dir))
    with engine.begin() as backup:
        lock_blobs(backup, shared=True)
        assert main(["retention"]) == 0
    result = json.loads(capsys.readouterr().out)
    assert result["blobs_skipped"] is True
    assert result["blobs"] == 0


def test_retention_removes_old_quarantine_files_without_following_symlinks(engine, settings, tmp_path):
    import os

    from aegisflow.admin.retention import run_retention

    now = datetime.now(UTC)
    quarantine = settings.data_dir / "quarantine"
    quarantine.mkdir()
    old = quarantine / "suspected-old"
    old.write_text("old")
    recent = quarantine / "suspected-recent"
    recent.write_text("recent")
    foreign = quarantine / "other"
    foreign.write_text("other")
    target = tmp_path / "outside"
    target.write_text("outside")
    link = quarantine / "suspected-link"
    link.symlink_to(target)
    past = (now - timedelta(days=31)).timestamp()
    for path in (old, foreign, target):
        os.utime(path, (past, past))
    run_retention(engine, settings, now=now)
    assert not old.exists()
    assert recent.exists() and foreign.exists() and link.is_symlink() and target.exists()
