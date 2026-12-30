from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime
from pathlib import Path
from threading import Barrier

from sqlalchemy import select, text

from aegisflow.ask_manager.access import resolve
from aegisflow.ask_manager.library import find
from aegisflow.ask_manager.library_sources import documents, sync
from aegisflow.db import tables as t

NOW = datetime(2026, 12, 27, tzinfo=UTC)


def test_document_lifecycle(db, engine, owner, tmp_path):
    folder = tmp_path / "docs" / "operations"
    folder.mkdir(parents=True)
    page = folder / "agents.md"
    original = "# Agents\n\n## Restore\n\nRestore installed version.\n"
    page.write_text(original)
    (folder / "other.md").write_text("# Other\n\n## Topic\n\nOther content.\n")
    (folder / "k21-report.md").write_text("# excluded")
    (folder / "link.md").symlink_to(page)
    drafts = documents(tmp_path)
    assert {d.source_id for d in drafts} == {"docs/operations/agents.md", "docs/operations/other.md"}
    with engine.begin() as conn:
        assert sync(conn, "document", drafts, NOW) == (len(drafts), 0)
    with engine.connect() as conn:
        before = conn.execute(text("select *, xmin::text from ask_library order by id")).all()
    with engine.begin() as conn:
        assert sync(conn, "document", drafts, NOW) == (0, 0)
    with engine.connect() as conn:
        assert conn.execute(text("select *, xmin::text from ask_library order by id")).all() == before
    page.write_text(original.replace("Restore installed", "Change installed"))
    with engine.begin() as conn:
        added, withdrawn = sync(conn, "document", documents(tmp_path), NOW) or (0, 0)
        assert added and withdrawn
        assert conn.execute(
            select(t.ask_library).where(
                t.ask_library.c.source_id.like("%other.md"), t.ask_library.c.withdrawn_at.is_(None)
            )
        ).first()
    page.unlink()
    with engine.begin() as conn:
        sync(conn, "document", documents(tmp_path), NOW)
        assert not find(conn, resolve(conn, owner, None), "Restore").pieces
    page.write_text(original)
    with engine.begin() as conn:
        sync(conn, "document", documents(tmp_path), NOW)
        assert find(conn, resolve(conn, owner, None), "Restore").pieces


def test_masks_and_real_documents(db, engine, owner, tmp_path):
    folder = tmp_path / "docs" / "operations"
    folder.mkdir(parents=True)
    secret = "sk-" + "a" * 48
    (folder / "secret.md").write_text("# Secret\n\n## Section\n\n" + secret)
    with engine.begin() as conn:
        sync(conn, "document", documents(tmp_path), NOW)
        assert all(secret not in r.body for r in conn.execute(select(t.ask_library)))
        sync(conn, "document", documents(Path(__file__).resolve().parents[3]), NOW)
        result = find(
            conn, resolve(conn, owner, None), "how do I go back to the installed version of an agent"
        )
        assert any("Agent Registry" in p.title for p in result.pieces)


def test_concurrent_sync(db, engine, tmp_path):
    folder = tmp_path / "docs" / "operations"
    folder.mkdir(parents=True)
    (folder / "page.md").write_text("# Page\n\n## Section\n\nText")
    drafts = documents(tmp_path)
    barrier = Barrier(2, timeout=10)

    def run():
        with engine.begin() as conn:
            barrier.wait()
            return sync(conn, "document", drafts, NOW)

    with ThreadPoolExecutor(max_workers=2) as pool:
        futures = [pool.submit(run) for _ in range(2)]
        results = [f.result(timeout=20) for f in futures]
    # Lượt đến sau hoặc bỏ qua (None), hoặc thấy đã đủ.
    assert (len(drafts), 0) in results
    assert [r for r in results if r != (len(drafts), 0)] in ([None], [(0, 0)])
    with engine.connect() as conn:
        assert len(conn.execute(select(t.ask_library)).all()) == len(drafts)


def test_split_and_skip_large_files(tmp_path):
    folder = tmp_path / "docs" / "operations"
    folder.mkdir(parents=True)
    (folder / "page.md").write_text("# Page\n\n## Long\n\n" + ("alpha " * 800) + "\n\n" + ("beta " * 800))
    (folder / "large.md").write_text("x" * (1024 * 1024 + 1))
    drafts = documents(tmp_path)
    assert len(drafts) >= 3
    assert all(len(d.body) <= 6000 for d in drafts)
    assert all(d.source_id.endswith("page.md") for d in drafts)
    assert any("alpha" in d.body for d in drafts)
    assert any("beta" in d.body for d in drafts)


def test_secret_across_the_cut_is_masked(tmp_path):
    folder = tmp_path / "docs" / "operations"
    folder.mkdir(parents=True)
    secret = "sk-" + "a" * 48
    (folder / "page.md").write_text("# Page\n\n## Long\n\n" + "x " * 2990 + secret + " tail")
    text_of_all = "".join(draft.body for draft in documents(tmp_path))
    assert "aaaa" not in text_of_all and "sk-" not in text_of_all
