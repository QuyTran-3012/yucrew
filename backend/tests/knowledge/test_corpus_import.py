import threading
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest
import yaml
from sqlalchemy import func, insert, select

from aegisflow.admin import cli
from aegisflow.admin.knowledge_import import import_corpus
from aegisflow.admin.owner import OwnerError
from aegisflow.db import tables as t

CORPUS = Path(__file__).resolve().parents[3] / "evals/retrieval/1"


@pytest.fixture
def corpus(tmp_path):
    entries = tmp_path / "corpus/entries"
    entries.mkdir(parents=True)
    (entries.parent / "queries.yaml").write_text(
        yaml.safe_dump(
            [
                {
                    "query": dict(project_id="demo", stack="python", stack_version=None, text="x", limit=3),
                    "expected": ["one"],
                }
            ]
        )
    )

    def write(id_="one", **over):
        word = over.pop("word", id_)
        data = dict(
            id=id_,
            version=1,
            project_id=None,
            stacks=["python"],
            version_range=None,
            tags=["tag"],
            title="Title",
            state="approved",
            source="test",
        )
        body = " ".join(f"{word}{number}" for number in range(70))
        (entries / f"{id_}.md").write_text(f"---\n{yaml.safe_dump(data | over)}---\n{body}\n")
        return entries.parent

    write()
    return write


def versions(engine):
    with engine.connect() as conn:
        return conn.execute(
            select(t.knowledge_version, t.knowledge_source.c.key)
            .join(t.knowledge_source, t.knowledge_source.c.id == t.knowledge_version.c.source_id)
            .order_by(t.knowledge_source.c.key, t.knowledge_version.c.number)
        ).all()


def test_import_twice_adds_drafts_once(engine, db, owner, corpus):
    root = corpus("gone", state="revoked")
    assert import_corpus(engine, root).model_dump() == dict(added=1, unchanged=0, skipped=1)
    before = versions(engine)
    assert [(row.key, row.number, row.status) for row in before] == [("one", 1, "draft")]
    assert import_corpus(engine, root).model_dump() == dict(added=0, unchanged=1, skipped=1)
    assert versions(engine) == before
    with engine.connect() as conn:
        assert conn.scalar(select(t.knowledge_origin.c.path)) == "entries/one.md"
        assert conn.scalar(select(func.count()).select_from(t.audit_log)) == 1


@pytest.mark.parametrize(
    ("over", "code"),
    [
        ({"word": "changed"}, "content_changed"),
        ({"title": "Changed"}, "content_changed"),
        ({"stacks": ["java"]}, "source_changed"),
        ({"version_range": ["1", "2"]}, "source_changed"),
    ],
)
def test_changed_entry_under_the_same_version_is_refused(engine, db, owner, corpus, over, code):
    import_corpus(engine, corpus())
    before = versions(engine)
    corpus("another")
    with pytest.raises(OwnerError, match=f"^{code}$"):
        import_corpus(engine, corpus(**over))
    assert versions(engine) == before  # mục mới trong cùng lượt cũng không được ghi


def test_new_version_becomes_a_child_draft(engine, db, owner, corpus):
    import_corpus(engine, corpus())
    assert import_corpus(engine, corpus(version=2, word="next")).added == 1
    first, second = versions(engine)
    assert (second.number, second.parent_id, second.status) == (2, first.id, "draft")
    with pytest.raises(OwnerError, match="^content_changed$"):
        import_corpus(engine, corpus(version=1, word="other"))


def test_unknown_project_and_broken_corpus_are_refused(engine, db, owner, corpus, tmp_path):
    with pytest.raises(OwnerError, match="^missing$"):
        import_corpus(engine, corpus(project_id="nope"))
    with pytest.raises(OwnerError, match="^invalid_corpus$"):
        import_corpus(engine, tmp_path / "absent")
    assert versions(engine) == []


def test_two_imports_at_once_store_one_draft(engine, db, owner, corpus):
    root, barrier = corpus(), threading.Barrier(2, timeout=10)

    def run(_):
        barrier.wait()
        return import_corpus(engine, root).added

    with ThreadPoolExecutor(max_workers=2) as pool:
        assert sorted(pool.map(run, range(2), timeout=20)) == [0, 1]
    assert len(versions(engine)) == 1


def test_command_imports_the_product_corpus(engine, db, owner, database_url, tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("YUCREW_DATABASE_URL", database_url)
    monkeypatch.setenv("YUCREW_DATA_DIR", str(tmp_path))
    argv = ["knowledge-import", "--corpus", str(CORPUS)]
    assert cli.main(argv) == 2  # corpus nêu project chưa có
    assert capsys.readouterr().err == "error: missing\n"
    with engine.begin() as conn:
        for name in ("demo", "other"):
            conn.execute(insert(t.project).values(id=name, name=name))
    assert cli.main(argv) == 0
    first = capsys.readouterr().out
    assert first.startswith("added=") and " unchanged=0 " in first
    assert {row.status for row in versions(engine)} == {"draft"}
    assert cli.main(argv) == 0
    assert capsys.readouterr().out.startswith("added=0 ")
