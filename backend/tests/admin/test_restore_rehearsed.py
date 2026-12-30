import stat
from pathlib import Path

import pytest
from sqlalchemy import create_engine, select, text

from aegisflow.admin.backup import create_backup, schema_head
from aegisflow.admin.cli import main
from aegisflow.db import tables


def _url_file(tmp_path: Path, url: str, *, mode: int = 0o600) -> Path:
    path = tmp_path / "restore-url"
    path.write_text(url + "\n")
    path.chmod(mode)
    return path


def _restore_database(settings, restore_url, tmp_path):
    from aegisflow.admin.restore import restore

    bundle = create_backup(settings, tmp_path / "backups")
    restore(bundle, restore_url, tmp_path / "restored-data")
    return bundle.name


def test_restore_rehearsed_records_and_repeats_without_duplicate(
    settings, db, restore_url, tmp_path, monkeypatch, capsys
):
    bundle = _restore_database(settings, restore_url, tmp_path)
    monkeypatch.setenv("YUCREW_DATABASE_URL", settings.database_url)
    monkeypatch.setenv("YUCREW_DATA_DIR", str(settings.data_dir))
    url_file = _url_file(tmp_path, restore_url)

    assert main(["restore-rehearsed", "--database-url-file", str(url_file)]) == 0
    assert "rehearsed" in capsys.readouterr().out
    with db.begin():
        rows = db.execute(
            select(tables.audit_log).where(tables.audit_log.c.action == "backup.rehearsed")
        ).all()
    assert len(rows) == 1
    assert rows[0].detail == {
        "bundle": bundle,
        "restored_at": rows[0].detail["restored_at"],
        "revision": schema_head(),
    }

    assert main(["restore-rehearsed", "--database-url-file", str(url_file)]) == 0
    assert "already recorded" in capsys.readouterr().out
    assert (
        db.scalar(select(tables.audit_log.c.id).where(tables.audit_log.c.action == "backup.rehearsed"))
        is not None
    )
    assert (
        db.scalar(
            select(text("count(*)"))
            .select_from(tables.audit_log)
            .where(tables.audit_log.c.action == "backup.rehearsed")
        )
        == 1
    )


@pytest.mark.parametrize(
    ("case", "expected"),
    [("same", "same_database"), ("revision", "revision_mismatch"), ("missing", "restore_not_found")],
)
def test_restore_rehearsed_reports_validation_errors(
    settings, db, restore_url, tmp_path, monkeypatch, capsys, case, expected
):
    monkeypatch.setenv("YUCREW_DATABASE_URL", settings.database_url)
    monkeypatch.setenv("YUCREW_DATA_DIR", str(settings.data_dir))
    url = settings.database_url if case == "same" else restore_url
    if case == "revision":
        _restore_database(settings, restore_url, tmp_path)
        other = create_engine(restore_url)
        try:
            with other.begin() as connection:
                connection.execute(text("UPDATE alembic_version SET version_num = 'old'"))
        finally:
            other.dispose()
    elif case == "missing":
        _restore_database(settings, restore_url, tmp_path)
        other = create_engine(restore_url)
        try:
            with other.begin() as connection:
                connection.execute(
                    tables.audit_log.delete().where(tables.audit_log.c.action == "backup.restore")
                )
        finally:
            other.dispose()
    url_file = _url_file(tmp_path, url)

    assert main(["restore-rehearsed", "--database-url-file", str(url_file)]) == 1
    output = capsys.readouterr()
    assert expected in output.err
    assert url not in output.out + output.err


def test_restore_rehearsed_reports_unreachable_database(settings, tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("YUCREW_DATABASE_URL", settings.database_url)
    monkeypatch.setenv("YUCREW_DATA_DIR", str(settings.data_dir))
    password = "pw-" + "not-for-output"
    url = f"postgresql+psycopg://missing:{password}@127.0.0.1:1/nope"
    url_file = _url_file(tmp_path, url)

    assert main(["restore-rehearsed", "--database-url-file", str(url_file)]) == 1
    output = capsys.readouterr()
    assert "database_unreachable" in output.err
    assert password not in output.out + output.err


def test_restore_rehearsed_rejects_url_file_readable_by_others(settings, tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("YUCREW_DATABASE_URL", settings.database_url)
    monkeypatch.setenv("YUCREW_DATA_DIR", str(settings.data_dir))
    url_file = _url_file(tmp_path, settings.database_url, mode=0o640)

    assert main(["restore-rehearsed", "--database-url-file", str(url_file)]) == 1
    output = capsys.readouterr()
    assert "url_file_unsafe" in output.err
    assert stat.S_IMODE(url_file.stat().st_mode) == 0o640
