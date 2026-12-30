import importlib.util
import json
import re
import shutil
from pathlib import Path

import pytest
from sqlalchemy import select

from aegisflow.admin.knowledge_import import import_corpus
from aegisflow.db.tables import knowledge_version
from aegisflow.knowledge.retrieval import load_corpus
from aegisflow.knowledge.search import Query, search
from tests.api.conftest import *  # noqa: F403

spec = importlib.util.spec_from_file_location(
    "export_corpus", Path(__file__).resolve().parents[3] / "tools/library/export_corpus.py"
)
assert spec and spec.loader
module = importlib.util.module_from_spec(spec)
spec.loader.exec_module(module)
export = module.export


def library(tmp_path):
    root = tmp_path / "library"
    root.mkdir()
    shutil.copy("library/format.json", root / "format.json")
    docs = Path("docs/operations/library-format.md").read_text()

    def example(kind):
        match = re.search(rf"Ví dụ hợp lệ \(`{kind}`\):\s*```json\s*\n([^\n]+)", docs)
        assert match
        return json.loads(match.group(1))

    def put(path, data):
        dest = root / path
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_text(data if isinstance(data, str) else json.dumps(data, ensure_ascii=False))

    case = example("case")
    for key in ("symptom", "cause", "fix", "prevention"):
        case[key] = " ".join(f"{key}{i}" for i in range(18)) + "."
    stack = example("stack")
    stack["detector_ids"] = ["next"]
    put("stacks/stack-one/stack.yaml", stack)
    put(
        "stacks/stack-one/rules.md",
        "### Rule\n```json library-rule\n"
        + json.dumps(example("rule"))
        + "\n```\nSai: a\nĐúng: b\nKiểm: c\nKhông áp dụng khi: d\n",
    )
    put("stacks/stack-one/checks.json", [example("check")])
    put("stacks/stack-one/cases/01.json", case)
    put("stacks/stack-one/review.md", "review\n")
    put("stacks/stack-one/test-template.test.mjs", "test\n")
    return root, case, put


def test_export_load_search_and_determinism(tmp_path):
    root, case, put = library(tmp_path)
    case["title"] = 'Special --- : "title"\nnext'
    case["sources"][0]["attribution"] = '--- : "source"\nnext'
    put("stacks/stack-one/cases/01.json", case)
    a, b = tmp_path / "a", tmp_path / "b"
    export(root, a, "demo", allow_draft=True)
    export(root, b, "demo", allow_draft=True)
    assert {p.relative_to(a): p.read_bytes() for p in a.rglob("*") if p.is_file()} == {
        p.relative_to(b): p.read_bytes() for p in b.rglob("*") if p.is_file()
    }
    entries, queries = load_corpus(a)
    assert entries[0].stacks == ("next",)
    assert len(queries) == 2
    q = Query(project_id="demo", stack="next", stack_version=None, text="symptom1", limit=3)
    assert search(entries, q, max_tokens=3000).hits
    assert not search(entries, q.model_copy(update={"stack": "other"}), max_tokens=3000).hits
    assert not search(entries, q.model_copy(update={"project_id": "other"}), max_tokens=3000).hits


def test_import_is_draft(tmp_path, engine, db, owner, make_project):
    root, _, _ = library(tmp_path)
    out = tmp_path / "out"
    export(root, out, make_project("demo"), allow_draft=True)
    assert import_corpus(engine, out).added == 1
    with engine.connect() as conn:
        assert conn.execute(select(knowledge_version.c.status)).scalars().all() == ["draft"]


@pytest.mark.parametrize("length", [1, 250])
def test_invalid_length_is_atomic(tmp_path, length):
    root, case, put = library(tmp_path)
    for key in ("symptom", "cause", "fix", "prevention"):
        case[key] = " ".join(["word"] * length)
    put("stacks/stack-one/cases/01.json", case)
    out = tmp_path / "out"
    with pytest.raises(ValueError, match="case-one"):
        export(root, out, "demo", allow_draft=True)
    assert not out.exists()


def test_filters_and_versions(tmp_path):
    root, case, put = library(tmp_path)
    out = tmp_path / "out"
    case["versions"] = {"first": "1.2.3", "second": "2.0"}
    case["version_independent"] = False
    put("stacks/stack-one/cases/01.json", case)
    export(root, out, "demo", allow_draft=True)
    entry = load_corpus(out)[0][0]
    sidecar = json.loads((out / "sidecar.json").read_text())
    assert entry.version_range is None
    assert sidecar["cases"]["case-one"]["versions"] == case["versions"]
    case["origin"], case["project_id"] = "real", "other"
    put("stacks/stack-one/cases/01.json", case)
    with pytest.raises(ValueError, match="no cases"):
        export(root, tmp_path / "other", "demo", allow_draft=True)
    case["origin"], case["project_id"], case["rights"] = "illustrated", None, None
    put("stacks/stack-one/cases/01.json", case)
    with pytest.raises(ValueError, match="no cases"):
        export(root, tmp_path / "missing", "demo", allow_draft=True)


def test_interrupted_write_cleans_output(tmp_path, monkeypatch):
    root, _, _ = library(tmp_path)

    def fail(*args):
        raise OSError("interrupted")

    monkeypatch.setattr(module.os, "rename", fail)
    with pytest.raises(OSError):
        export(root, tmp_path / "out", "demo", allow_draft=True)
    assert not (tmp_path / "out").exists()
    assert not list(tmp_path.glob(".library-export-*"))


def test_shared_sentence_reports_both_ids(tmp_path):
    root, case, put = library(tmp_path)
    stack = json.loads((root / "stacks/stack-one/stack.yaml").read_text())
    stack["cases"].append("case-two")
    put("stacks/stack-one/stack.yaml", stack)
    check = json.loads((root / "stacks/stack-one/checks.json").read_text())
    check[0]["case_ids"].append("case-two")
    put("stacks/stack-one/checks.json", check)
    case["id"] = "case-two"
    put("stacks/stack-one/cases/02.json", case)
    with pytest.raises(ValueError, match="case-one, case-two"):
        export(root, tmp_path / "out", "demo", allow_draft=True)


@pytest.mark.parametrize(("field", "value"), [("content_version", "1.0"), ("versions", {"next": "^1.0"})])
def test_invalid_versions_refused(tmp_path, field, value):
    root, case, put = library(tmp_path)
    case[field] = value
    if field == "versions":
        case["version_independent"] = False
    put("stacks/stack-one/cases/01.json", case)
    with pytest.raises(ValueError, match="case-one"):
        export(root, tmp_path / "out", "demo", allow_draft=True)
    assert not (tmp_path / "out").exists()


def test_invalid_library_and_existing_output(tmp_path):
    root, _, put = library(tmp_path)
    put("unrecognized.txt", "invalid")
    with pytest.raises(ValueError, match="invalid library"):
        export(root, tmp_path / "out", "demo", allow_draft=True)
    (root / "unrecognized.txt").unlink()
    out = tmp_path / "out"
    out.mkdir()
    (out / "keep").write_text("keep")
    with pytest.raises(ValueError, match="output not empty"):
        export(root, out, "demo", allow_draft=True)
    assert (out / "keep").read_text() == "keep"


def test_version_of_another_technology_stays_in_the_sidecar(tmp_path):
    root, case, put = library(tmp_path)
    case["version_independent"] = False
    for number, (versions, expected) in enumerate(
        [({"node": "22"}, None), ({"next": "16.4"}, ("16.4", "16.4"))]
    ):
        case["versions"] = versions
        put("stacks/stack-one/cases/01.json", case)
        out = tmp_path / f"out{number}"
        export(root, out, "demo", allow_draft=True)
        assert load_corpus(out)[0][0].version_range == expected
        sidecar = json.loads((out / "sidecar.json").read_text())
        assert sidecar["cases"]["case-one"]["versions"] == versions


def test_draft_needs_the_flag_and_a_chosen_case_must_exist(tmp_path):
    root, _, _ = library(tmp_path)
    with pytest.raises(ValueError, match="no cases"):
        export(root, tmp_path / "out", "demo")
    with pytest.raises(ValueError, match="case unavailable"):
        export(root, tmp_path / "out", "demo", cases=("absent",), allow_draft=True)
    export(root, tmp_path / "out", "demo", cases=("case-one",), allow_draft=True)
    assert json.loads((tmp_path / "out/sidecar.json").read_text())["cases"]["case-one"]["draft"] is True
