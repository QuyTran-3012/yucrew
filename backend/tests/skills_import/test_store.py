# ruff: noqa: F811
from datetime import UTC, datetime, timedelta

from alembic import command
from sqlalchemy import inspect, text

from aegisflow.api.blobs import BlobStore
from aegisflow.db.migrate import alembic_config
from aegisflow.skills_import import store
from aegisflow.skills_import.unpack import SourceFile
from tests.api.conftest import database_url, db, engine  # noqa: F401

NOW = datetime(2026, 12, 30, tzinfo=UTC)


def test_claim_fencing_cancel_and_archive(engine, db, tmp_path):
    blobs = BlobStore(tmp_path)
    with engine.begin() as conn:
        store.create(conn, "one", {"kind": "need", "text": "test"}, "owner", NOW)
        store.create(conn, "two", {"kind": "need", "text": "test"}, "owner", NOW)
        first = store.claim(conn, "worker-a", NOW, timedelta(seconds=10))
        assert first and first["id"] == "one"
    with engine.begin() as conn:
        assert store.claim(conn, "worker-b", NOW, timedelta(seconds=10)) is None
        second = store.claim(conn, "worker-b", NOW + timedelta(seconds=11), timedelta(seconds=10))
        assert second and second["id"] == "one"
        assert not store.renew(
            conn, "one", "worker-a", NOW + timedelta(seconds=11), timedelta(seconds=10), first["claim_count"]
        )
        assert store.set_candidates(
            conn,
            blobs,
            "one",
            "worker-b",
            NOW + timedelta(seconds=11),
            [({"id": "candidate", "commit": "a" * 40}, (SourceFile(path="SKILL.md", data=b"archive"),))],
            second["claim_count"],
        )
        row = store.get(conn, "one")
        assert row and blobs.verify(row["candidates"][0]["digest"])
        assert store.cancel(conn, "one", row["revision"], NOW + timedelta(seconds=12))
        assert not store.finish(conn, "one", "worker-b", NOW + timedelta(seconds=12), second["claim_count"])
        row = store.get(conn, "one")
        assert row and row["state"] == "cancelled"


def test_retention_and_revision(engine, db):
    with engine.begin() as conn:
        for n in range(52):
            store.create(conn, str(n), {"kind": "need", "text": "test"}, "owner", NOW + timedelta(seconds=n))
        assert len(store.list_searches(conn)) == 50
        row = store.get(conn, "51")
        assert row and row["etag"].endswith(':1"')
        assert not store.cancel(conn, "51", 99, NOW)
        store.retention(conn, NOW + timedelta(days=31))
        assert not store.list_searches(conn)


def test_migration_roundtrip(engine, db):
    with engine.begin() as conn:
        command.downgrade(alembic_config(conn), "0035_manager_case")
        assert "skill_search" not in inspect(conn).get_table_names()
        command.upgrade(alembic_config(conn), "head")
        assert "skill_search" in inspect(conn).get_table_names()
        assert conn.scalar(text("SELECT count(*) FROM skill_search")) == 0


def test_reclaimed_same_owner_cannot_write_with_old_fence(engine, db):
    with engine.begin() as conn:
        store.create(conn, "fence", {"kind": "need", "text": "test"}, "owner", NOW)
        old = store.claim(conn, "worker", NOW, timedelta(seconds=1))
        new = store.claim(conn, "worker", NOW + timedelta(seconds=2), timedelta(seconds=10))
        assert old and new
        assert not store.finish(conn, "fence", "worker", NOW + timedelta(seconds=2), old["claim_count"])
        assert store.finish(conn, "fence", "worker", NOW + timedelta(seconds=2), new["claim_count"])


def test_delivery_reclaim_invalidates_old_fence_and_retention(engine, db):
    from sqlalchemy import select, update

    from aegisflow.db.tables import skill_search

    with engine.begin() as conn:
        store.create(conn, "delivery", {"kind": "need", "text": "test"}, "owner", NOW)
        conn.execute(
            update(skill_search)
            .where(skill_search.c.id == "delivery")
            .values(
                state="ready",
                deliveries=[{"projectId": "project", "state": "queued", "url": None, "code": None}],
            )
        )
        old = store.claim_delivery(conn, "first", NOW, timedelta(seconds=1))
        assert old
        assert store.claim_delivery(conn, "second", NOW, timedelta(seconds=1)) is None
        new = store.claim_delivery(conn, "second", NOW + timedelta(seconds=2), timedelta(seconds=10))
        assert new
        assert (
            conn.scalar(
                select(skill_search.c.id).where(
                    store.owned_delivery("delivery", "first", NOW + timedelta(seconds=2), old["claim_count"])
                )
            )
            is None
        )
        assert (
            conn.scalar(
                select(skill_search.c.id).where(
                    store.owned_delivery("delivery", "second", NOW + timedelta(seconds=2), new["claim_count"])
                )
            )
            == "delivery"
        )
        store.retention(conn, NOW + timedelta(days=31))
        assert store.get(conn, "delivery") is not None


def test_queued_delivery_archives_are_in_backup_references(engine, db):
    from sqlalchemy import update

    from aegisflow.api.blobs import blob_references
    from aegisflow.db.tables import skill_search

    digest = "b" * 64
    with engine.begin() as conn:
        store.create(conn, "delivery-archive", {"kind": "need", "text": "test"}, "owner", NOW)
        conn.execute(
            update(skill_search)
            .where(skill_search.c.id == "delivery-archive")
            .values(
                state="ready", deliveries=[{"projectId": "project", "state": "queued", "digests": [digest]}]
            )
        )
        assert digest in {row["blob_sha256"] for row in blob_references(conn)}


def test_archive_survives_orphan_collection(engine, db, tmp_path):
    from aegisflow.api.blobs import collect_orphans

    blobs = BlobStore(tmp_path)
    with engine.begin() as conn:
        store.create(conn, "blob", {"kind": "need", "text": "test"}, "owner", NOW)
        claim = store.claim(conn, "worker", NOW, timedelta(minutes=1))
        assert claim
        assert store.set_candidates(
            conn,
            blobs,
            "blob",
            "worker",
            NOW,
            [({"id": "candidate", "commit": "a" * 40}, (SourceFile(path="SKILL.md", data=b"archive"),))],
            claim["claim_count"],
        )
        row = store.get(conn, "blob")
        assert row
        digest = row["candidates"][0]["digest"]
        assert digest not in collect_orphans(conn, blobs, older_than=timedelta(0))
        assert blobs.verify(digest)


def test_claimers_skip_locked_and_retry_limit(engine, db):
    with engine.begin() as conn:
        store.create(conn, "locked", {"kind": "need", "text": "test"}, "owner", NOW)
    with engine.connect() as a, engine.connect() as b:
        with a.begin():
            first = store.claim(a, "a", NOW, timedelta(seconds=1))
            assert first
            with b.begin():
                assert store.claim(b, "b", NOW, timedelta(seconds=1)) is None
        with b.begin():
            second = store.claim(b, "b", NOW + timedelta(seconds=2), timedelta(seconds=1))
            assert second
        with a.begin():
            assert store.claim(a, "a", NOW + timedelta(seconds=4), timedelta(seconds=1)) is None
            row = store.get(a, "locked")
            assert row and row["state"] == "failed"


def test_retention_keeps_active_and_never_exceeds_cap(engine, db):
    with engine.begin() as conn:
        store.create(conn, "old-active", {"kind": "need", "text": "test"}, "owner", NOW)
        assert store.claim(conn, "worker", NOW, timedelta(days=1))
        for n in range(50):
            store.create(
                conn, str(n), {"kind": "need", "text": "test"}, "owner", NOW + timedelta(seconds=n + 1)
            )
        assert len(store.list_searches(conn, 100)) == 50
        assert store.get(conn, "old-active")


def test_candidates_are_saved_as_canonical_archive(engine, db, tmp_path):
    import io
    import tarfile

    blobs = BlobStore(tmp_path)
    files = (SourceFile(path="z.txt", data=b"z"), SourceFile(path="SKILL.md", data=b"skill"))
    with engine.begin() as conn:
        store.create(conn, "canonical", {"kind": "need", "text": "test"}, "owner", NOW)
        claim = store.claim(conn, "worker", NOW, timedelta(minutes=1))
        assert claim
        assert store.set_candidates(
            conn,
            blobs,
            "canonical",
            "worker",
            NOW,
            [({"id": "c", "commit": "a" * 40}, files)],
            claim["claim_count"],
        )
        row = store.get(conn, "canonical")
        assert row
        with blobs.open(row["candidates"][0]["digest"]) as data:
            with tarfile.open(fileobj=io.BytesIO(data.read()), mode="r:gz") as tar:
                members = tar.getmembers()
                assert [m.name for m in members] == ["SKILL.md", "z.txt"]
                assert all(m.mtime == 0 and m.mode == 0 for m in members)


def test_request_read_restarts_claims_and_preserves_candidates(engine, db, tmp_path):
    with engine.begin() as conn:
        store.create(conn, "read", {"kind": "need", "text": "test"}, "owner", NOW)
        first = store.claim(conn, "worker", NOW, timedelta(seconds=1))
        assert first
        assert store.set_candidates(
            conn,
            BlobStore(tmp_path),
            "read",
            "worker",
            NOW,
            [({"id": "candidate"}, (SourceFile(path="SKILL.md", data=b"skill"),))],
            first["claim_count"],
        )
        assert store.finish(conn, "read", "worker", NOW, first["claim_count"])
        row = store.get(conn, "read")
        assert row
        assert store.request_read(conn, "read", "candidate", row["revision"], NOW)
        claimed = store.claim(conn, "worker", NOW, timedelta(seconds=1))
        assert claimed and claimed["state"] == "reading" and claimed["claim_count"] == 1
        assert claimed["reading_candidate"] == "candidate"
        assert claimed["candidates"][0]["id"] == "candidate"


def test_retention_preserves_running_community(engine, db):
    from sqlalchemy import update

    from aegisflow.db.tables import skill_search

    with engine.begin() as conn:
        store.create(conn, "community", {"kind": "need", "text": "test"}, "owner", NOW)
        conn.execute(
            update(skill_search)
            .where(skill_search.c.id == "community")
            .values(state="ready", community={"state": "running", "code": None, "items": []})
        )
        store.retention(conn, NOW + timedelta(days=31))
        assert store.get(conn, "community") is not None
