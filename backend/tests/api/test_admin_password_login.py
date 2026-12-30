from datetime import UTC, datetime, timedelta

from sqlalchemy import insert, select

from aegisflow.admin import cli
from aegisflow.db import tables


def test_admin_password_login_lifecycle(engine, db, monkeypatch, tmp_path, capsys):
    monkeypatch.setenv("YUCREW_DATABASE_URL", str(engine.url))
    monkeypatch.setenv("YUCREW_DATA_DIR", str(tmp_path))
    assert cli.main(["password-login", "status"]) == 0
    assert "on" in capsys.readouterr().out
    assert cli.main(["password-login", "off"]) == 3
    db.execute(insert(tables.actor).values(id="owner", kind="owner", name="owner"))
    db.execute(
        insert(tables.owner_credential).values(actor_id="owner", password_hash="hash", recovery_hash="hash")
    )
    db.commit()
    assert cli.main(["password-login", "off"]) == 0
    assert "computer" in capsys.readouterr().out
    db.rollback()
    assert db.scalar(
        select(tables.safe_setting.c.value).where(tables.safe_setting.c.key == "password_login")
    ) == {"required": False}
    db.execute(
        insert(tables.session),
        [
            {
                "token_sha256": "local",
                "actor_id": "owner",
                "expires_at": datetime.now(UTC) + timedelta(days=1),
                "passwordless": True,
            },
            {
                "token_sha256": "password",
                "actor_id": "owner",
                "expires_at": datetime.now(UTC) + timedelta(days=1),
                "passwordless": False,
            },
        ],
    )
    db.commit()
    assert cli.main(["password-login", "on"]) == 0
    db.rollback()
    rows = {row.token_sha256: row.revoked_at for row in db.execute(select(tables.session))}
    assert rows["local"] is not None
    assert rows["password"] is None
    db.rollback()
    assert db.scalar(
        select(tables.safe_setting.c.value).where(tables.safe_setting.c.key == "password_login")
    ) == {"required": True}
    assert (
        len(
            db.execute(
                select(tables.audit_log).where(tables.audit_log.c.action == "owner.password_login")
            ).all()
        )
        == 2
    )
